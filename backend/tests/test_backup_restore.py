import json
import uuid
from pathlib import Path

import pytest

from app.backup.executor import ExecutionFailure, _artifact_info, _canonical_hash
from app.backup.restore import DockerRestoreBackend, run_restore
from app.plans.compose_inspector import ProjectContext

PROJECT = "restore-project"
PG_ID = "src_" + "a" * 24
RESTIC_ID = "src_" + "b" * 24


def make_backup(tmp_path: Path) -> tuple[Path, str]:
    run_id = str(uuid.uuid4())
    run_dir = tmp_path / "backups" / run_id
    (run_dir / "db").mkdir(parents=True)
    (run_dir / "files").mkdir()
    (run_dir / "db" / "db.dump").write_bytes(b"logical dump fixture")
    (run_dir / "files" / "config").write_bytes(b"restic index fixture")
    pg_size, pg_digest = _artifact_info(run_dir / "db" / "db.dump")
    restic_size, restic_digest = _artifact_info(run_dir / "files")
    manifest = {
        "manifest_version": 1,
        "run_id": run_id,
        "project_id": PROJECT,
        "status": "complete",
        "started_at_utc": "2026-12-20T00:00:00+00:00",
        "finished_at_utc": "2026-12-20T00:00:10+00:00",
        "plan_version": 1,
        "plan_sha256": "c" * 64,
        "inventory_hash": "d" * 64,
        "sources": [
            {"source_id": PG_ID, "method": "pg_dump", "required": True},
            {"source_id": RESTIC_ID, "method": "restic", "required": True},
        ],
        "artifacts": [
            {"source_id": PG_ID, "method": "pg_dump", "status": "complete", "artifact": "db/db.dump",
             "size_bytes": pg_size, "sha256": pg_digest, "integrity_verified": True, "metadata": {}},
            {"source_id": RESTIC_ID, "method": "restic", "status": "complete", "artifact": "files",
             "size_bytes": restic_size, "sha256": restic_digest, "integrity_verified": True,
             "metadata": {"snapshot_id": "0123456789abcdef"}},
        ],
        "errors": [],
    }
    manifest["manifest_sha256"] = _canonical_hash(manifest)
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return tmp_path / "backups", run_id


class FakeRestore:
    def __init__(self, verified=True):
        self.verified = verified
        self.calls = []

    def restore_source(self, context, source, artifact, destination, metadata, run_id):
        self.calls.append((source["source_id"], artifact, metadata))
        if source["method"] == "restic":
            (destination / "restored.txt").write_text("isolated", encoding="utf-8")
        return {"verified": self.verified, "checks": ["fixture_check"]}


def contexts():
    return {PROJECT: ProjectContext(Path("."), Path("compose.yaml"), PROJECT, True)}


def test_valid_completed_manifest_restores_each_source_and_writes_evidence(tmp_path):
    backup_root, backup_id = make_backup(tmp_path)
    backend = FakeRestore()
    result = run_restore(backup_id, backend, contexts(), backup_root, tmp_path / "restores")
    assert result["status"] == "verified"
    assert {item["source_id"] for item in result["sources"]} == {PG_ID, RESTIC_ID}
    assert len(backend.calls) == 2
    assert (tmp_path / "restores" / result["evidence_path"]).is_file()
    restored_file = tmp_path / "restores" / result["evidence_path"].replace("restore-manifest.json", f"restored/{RESTIC_ID}/restored.txt")
    assert restored_file.read_text(encoding="utf-8") == "isolated"


def test_successful_commands_without_verification_are_reported_unverified(tmp_path):
    backup_root, backup_id = make_backup(tmp_path)
    result = run_restore(backup_id, FakeRestore(verified=False), contexts(), backup_root, tmp_path / "restores")
    assert result["status"] == "unverified"
    assert all(item["status"] == "unverified" for item in result["sources"])


def test_corrupted_artifact_is_rejected_before_backend_execution(tmp_path):
    backup_root, backup_id = make_backup(tmp_path)
    run_dir = backup_root / backup_id
    (run_dir / "db" / "db.dump").write_bytes(b"corrupted")
    backend = FakeRestore()
    result = run_restore(backup_id, backend, contexts(), backup_root, tmp_path / "restores")
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "artifact_corrupt"
    assert backend.calls == []


def test_missing_artifact_is_rejected_before_backend_execution(tmp_path):
    backup_root, backup_id = make_backup(tmp_path)
    (backup_root / backup_id / "db" / "db.dump").unlink()
    backend = FakeRestore()
    result = run_restore(backup_id, backend, contexts(), backup_root, tmp_path / "restores")
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "artifact_invalid"
    assert backend.calls == []


@pytest.mark.parametrize("mutation,expected", [
    (lambda manifest: manifest.update(status="failed"), "backup_not_complete"),
    (lambda manifest: manifest.update(run_id=str(uuid.uuid4())), "manifest_mismatch"),
    (lambda manifest: manifest["artifacts"].pop(), "manifest_incomplete"),
    (lambda manifest: manifest["artifacts"][0].update(artifact="../secret"), "artifact_path_unsafe"),
    (lambda manifest: manifest["artifacts"][0].update(source_id=RESTIC_ID), "manifest_incomplete"),
])
def test_manifest_gate_rejects_invalid_or_mismatched_manifests(tmp_path, mutation, expected):
    backup_root, backup_id = make_backup(tmp_path)
    path = backup_root / backup_id / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    mutation(manifest)
    if expected not in {"backup_not_complete", "manifest_mismatch"}:
        manifest.pop("manifest_sha256", None)
        manifest["manifest_sha256"] = _canonical_hash(manifest)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    backend = FakeRestore()
    result = run_restore(backup_id, backend, contexts(), backup_root, tmp_path / "restores")
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == expected
    assert backend.calls == []


def test_failed_restore_cleans_partial_targets_and_preserves_failure_manifest(tmp_path):
    backup_root, backup_id = make_backup(tmp_path)

    class Fails:
        def restore_source(self, context, source, artifact, destination, metadata, run_id):
            (destination / "partial").write_text("temporary", encoding="utf-8")
            raise ExecutionFailure("restore_command_failed", "restore failed")

    restore_root = tmp_path / "restores"
    result = run_restore(backup_id, Fails(), contexts(), backup_root, restore_root)
    assert result["status"] == "failed"
    assert not (restore_root / result["evidence_path"]).parent.joinpath("restored").exists()
    assert (restore_root / result["evidence_path"]).is_file()


def test_missing_manifest_is_recorded_as_failed_attempt(tmp_path):
    backup_root = tmp_path / "backups"
    missing_id = str(uuid.uuid4())
    result = run_restore(missing_id, FakeRestore(), contexts(), backup_root, tmp_path / "restores")
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "manifest_unavailable"


def test_restic_restore_worker_receives_mount_objects_not_volume_dicts(tmp_path, monkeypatch):
    docker_types = pytest.importorskip("docker.types")
    monkeypatch.setenv("RESTOREPROOF_RESTIC_PASSWORD", "test-only-password")
    artifact = tmp_path / "repository"
    artifact.mkdir()
    destination = tmp_path / "restored"
    captured = {}

    class Worker:
        removed = False

        def put_archive(self, path, data):
            raise RuntimeError("stop after worker creation")

        def remove(self, **kwargs):
            Worker.removed = True

    class Client:
        class images:
            @staticmethod
            def get(image):
                return object()

        class containers:
            @staticmethod
            def run(image, **kwargs):
                captured.update(kwargs)
                return Worker()

    with pytest.raises(RuntimeError, match="stop after worker creation"):
        DockerRestoreBackend()._restore_restic(
            Client(), artifact, destination, {"snapshot_id": "0123456789abcdef"}, "restore-1")

    assert "volumes" not in captured
    assert captured["mounts"] == [
        docker_types.Mount(target="/repository", source=str(artifact.resolve()), type="bind",
                           read_only=True),
        docker_types.Mount(target="/restore", source=str(destination.resolve()), type="bind"),
    ]
    assert captured["network_disabled"] is True and captured["read_only"] is True
    assert captured["cap_drop"] == ["ALL"]
    assert Worker.removed
