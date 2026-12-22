import io
import tarfile
from pathlib import Path

import pytest

from app.backup.executor import DockerBackupBackend, ExecutionFailure, execution_gate, run_backup
from app.plans.compose_inspector import ProjectContext, inspect_compose_document
from app.plans.inventory import build_source_inventory
from app.plans.schema import BackupPlan

COMPOSE = """services:
  postgres:
    image: postgres:16
    environment: {POSTGRES_DB: app}
    volumes: [pg:/var/lib/postgresql/data]
  files:
    image: example/files
    volumes: [uploads:/data]
volumes: {pg: {}, uploads: {}}
"""
PLAN = BackupPlan.model_validate({
    "version": 1,
    "database": {"service": "postgres", "database": "app", "method": "logical_dump",
                 "credential_env": "TEST_DB_PASSWORD", "destination": "db/dump"},
    "file_volumes": [{"service": "files", "mount_path": "/data", "destination": "files/data"}],
})


def test_secret_upload_prepares_target_directory_and_writes_single_private_file():
    class Container:
        def __init__(self):
            self.commands = []
            self.archive_path = None
            self.archive = None

        def exec_run(self, command):
            self.commands.append(command)
            return type("ExecResult", (), {"exit_code": 0})()

        def put_archive(self, path, archive):
            self.archive_path = path
            self.archive = archive
            return True

    container = Container()
    DockerBackupBackend._put_secret(container, "test-secret", "pgpass")

    assert container.commands == [["mkdir", "-p", "/run/restoreproof"]]
    assert container.archive_path == "/run/restoreproof"
    with tarfile.open(fileobj=io.BytesIO(container.archive), mode="r:*") as archive:
        members = archive.getmembers()
        assert [member.name for member in members] == ["pgpass"]
        assert members[0].mode == 0o600
        assert archive.extractfile(members[0]).read() == b"test-secret"


def test_secret_upload_stops_if_target_directory_cannot_be_prepared():
    class Container:
        def exec_run(self, command):
            return type("ExecResult", (), {"exit_code": 1})()

        def put_archive(self, path, archive):
            pytest.fail("archive upload must not run when the target directory is unavailable")

    with pytest.raises(ExecutionFailure, match="Temporary credential directory"):
        DockerBackupBackend._put_secret(Container(), "test-secret", "pgpass")


class FakeBackend:
    def execute_source(self, project_id, context, source, destination: Path, credential):
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"integrity checked artifact")
        return {"snapshot_id": "abc123"} if source.backup_method == "restic" else {"format": "custom"}


def inventory():
    return build_source_inventory(PLAN, "fixture", inspect_compose_document(COMPOSE))


def test_execution_gate_requires_enabled_project_and_exact_complete_hash():
    result = inventory()
    with pytest.raises(ExecutionFailure, match="disabled"):
        execution_gate(result, result.inventory_hash, ProjectContext(Path("."), Path("compose.yaml")))
    with pytest.raises(ExecutionFailure, match="hash"):
        execution_gate(result, "0" * 64, ProjectContext(Path("."), Path("compose.yaml"), execution_enabled=True))
    execution_gate(result, result.inventory_hash,
                   ProjectContext(Path("."), Path("compose.yaml"), execution_enabled=True))


def test_success_manifest_records_all_real_artifacts_and_hashes(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_DB_PASSWORD", "secret-not-in-manifest")
    source_inventory = inventory()
    context = ProjectContext(Path("."), Path("compose.yaml"), "fixture", True)
    result = run_backup(PLAN, "fixture", source_inventory, source_inventory.inventory_hash,
                        FakeBackend(), {"fixture": context}, tmp_path)
    assert result["status"] == "complete"
    assert len(result["artifacts"]) == 2
    assert all(item["integrity_verified"] and item["size_bytes"] > 0 for item in result["artifacts"])
    assert "secret-not-in-manifest" not in (tmp_path / result["evidence_path"]).read_text()
    assert (tmp_path / result["evidence_path"]).is_file()


def test_failed_command_is_recorded_without_internal_details(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_DB_PASSWORD", "secret")

    class Broken:
        def execute_source(self, *args, **kwargs):
            raise RuntimeError("secret and host path C:/private leaked")

    source_inventory = inventory()
    context = ProjectContext(Path("."), Path("compose.yaml"), "fixture", True)
    result = run_backup(PLAN, "fixture", source_inventory, source_inventory.inventory_hash,
                        Broken(), {"fixture": context}, tmp_path)
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "backup_command_failed"
    assert "C:/private" not in str(result)
    assert (tmp_path / result["evidence_path"]).is_file()


def test_empty_or_corrupt_artifact_never_marks_success(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_DB_PASSWORD", "secret")

    class Empty:
        def execute_source(self, project_id, context, source, destination, credential):
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"")
            return {}

    source_inventory = inventory()
    context = ProjectContext(Path("."), Path("compose.yaml"), "fixture", True)
    result = run_backup(PLAN, "fixture", source_inventory, source_inventory.inventory_hash,
                        Empty(), {"fixture": context}, tmp_path)
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "artifact_empty"


def test_incomplete_coverage_refuses_backend_before_any_artifact(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_DB_PASSWORD", "secret")
    incomplete = build_source_inventory(PLAN, "fixture", inspect_compose_document(COMPOSE.replace("uploads:/data", "uploads:/other")))

    class MustNotRun:
        def execute_source(self, *args, **kwargs):
            raise AssertionError("safety gate failed to block backend")

    context = ProjectContext(Path("."), Path("compose.yaml"), "fixture", True)
    result = run_backup(PLAN, "fixture", incomplete, incomplete.inventory_hash,
                        MustNotRun(), {"fixture": context}, tmp_path)
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "incomplete_coverage"
    assert result["artifacts"] == []


def test_missing_runtime_volume_is_a_structured_failure():
    class MissingVolumes:
        class volumes:
            @staticmethod
            def list(filters):
                return []

    with pytest.raises(ExecutionFailure) as caught:
        DockerBackupBackend._owned_volume(
            MissingVolumes(),
            ProjectContext(Path("."), Path("compose.yaml"), "fixture", True),
            next(source for source in inventory().sources if source.source_kind == "named_volume_mount"),
        )
    assert caught.value.code == "runtime_volume_missing"


def test_tool_integrity_failure_cannot_become_success(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_DB_PASSWORD", "secret")

    class Corrupted:
        def execute_source(self, *args, **kwargs):
            raise ExecutionFailure("pg_dump_integrity_failed", "Integrity verification failed.")

    source_inventory = inventory()
    context = ProjectContext(Path("."), Path("compose.yaml"), "fixture", True)
    result = run_backup(PLAN, "fixture", source_inventory, source_inventory.inventory_hash,
                        Corrupted(), {"fixture": context}, tmp_path)
    assert result["status"] == "failed"
    assert result["artifacts"][0]["error_code"] == "pg_dump_integrity_failed"
    assert not result["artifacts"][0]["integrity_verified"]
