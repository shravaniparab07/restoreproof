"""Real Docker integration coverage; unavailable infrastructure is reported as skipped."""
import io
import tarfile
import time
import uuid
from pathlib import Path

import pytest

from app.backup.executor import (
    POSTGRES_WORKER_IMAGE,
    RESTIC_WORKER_IMAGE,
    DockerBackupBackend,
    run_backup,
)
from app.backup.restore import DockerRestoreBackend, run_restore
from app.plans.compose_inspector import ProjectContext, inspect_compose_document
from app.plans.inventory import build_source_inventory
from app.plans.schema import BackupPlan


def _safe_docker_archive_error_category(explanation: object, host_config: dict) -> str:
    if not isinstance(explanation, str):
        return "unclassified"
    text = explanation.casefold()
    if "permission denied" in text or "operation not permitted" in text:
        return "permission_denied"
    if any(phrase in text for phrase in ("not a directory", "no such file or directory",
                                         "path does not exist", "destination path")):
        return "destination_missing"
    if "read-only file system" in text or "readonly file system" in text:
        if host_config.get("ReadonlyRootfs") is True:
            return "read_only_root_filesystem"
        if host_config.get("target_mount_rw") is False:
            return "read_only_mount"
    if "read-only" in text or "readonly" in text:
        if host_config.get("ReadonlyRootfs") is True:
            return "read_only_root_filesystem"
        if host_config.get("target_mount_rw") is False:
            return "read_only_mount"
    if "tar" in text or "archive" in text:
        return "invalid_archive"
    return "unclassified"


def test_docker_archive_error_category_never_returns_daemon_text():
    explanation = "archive rejected: secret-value must not be emitted"
    assert _safe_docker_archive_error_category(explanation, {}) == "invalid_archive"
    assert explanation not in _safe_docker_archive_error_category(explanation, {})
    assert _safe_docker_archive_error_category("not a directory", {}) == "destination_missing"
    assert _safe_docker_archive_error_category("read-only file system", {"ReadonlyRootfs": True}) == "read_only_root_filesystem"
    assert _safe_docker_archive_error_category("read-only file system", {"target_mount_rw": False}) == "read_only_mount"
    assert _safe_docker_archive_error_category("unknown response", {}) == "unclassified"
    assert _safe_docker_archive_error_category(None, {}) == "unclassified"


@pytest.fixture(scope="module")
def docker_engine():
    docker = pytest.importorskip("docker", reason="Docker integration skipped: Docker SDK is unavailable")
    try:
        client = docker.from_env(timeout=5)
        client.ping()
    except docker.errors.DockerException as error:
        pytest.skip(f"Docker integration skipped: Docker daemon unavailable ({type(error).__name__})")
    yield client
    client.close()


def test_real_postgres_dump_and_restic_snapshot_in_isolated_resources(docker_engine, tmp_path, monkeypatch):
    import docker

    for image in (POSTGRES_WORKER_IMAGE, RESTIC_WORKER_IMAGE):
        try:
            docker_engine.images.get(image)
        except docker.errors.ImageNotFound:
            pytest.skip("Docker integration skipped: pinned PostgreSQL and Restic images must be preloaded")
    project = f"rp-it-{uuid.uuid4().hex[:10]}"
    network = docker_engine.networks.create(project, labels={"restoreproof.disposable": "true"})
    volume = docker_engine.volumes.create(name=f"{project}-files", labels={
        "com.docker.compose.project": project, "com.docker.compose.volume": "files",
        "restoreproof.disposable": "true"})
    database = None
    seed = None
    try:
        networking_config = docker_engine.api.create_networking_config({
            network.name: docker_engine.api.create_endpoint_config(aliases=["postgres"])
        })
        database = docker_engine.containers.create(POSTGRES_WORKER_IMAGE,
            environment={"POSTGRES_DB": "app", "POSTGRES_USER": "postgres", "POSTGRES_PASSWORD": "test-only-password"},
            network=network.name, networking_config=networking_config,
            labels={"com.docker.compose.project": project, "com.docker.compose.service": "postgres",
                    "restoreproof.disposable": "true"})
        database.start()
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            database.reload()
            code, _ = database.exec_run(["pg_isready", "-U", "postgres", "-d", "app"])
            if code == 0:
                break
            time.sleep(1)
        else:
            pytest.fail("isolated PostgreSQL fixture did not become ready")

        seed = docker_engine.containers.run(RESTIC_WORKER_IMAGE, command=["300"], entrypoint=["/bin/sleep"],
            volumes={volume.name: {"bind": "/source", "mode": "rw"}}, detach=True,
            network_disabled=True, labels={"restoreproof.disposable": "true"})
        payload = b"integration fixture upload"
        archive_bytes = io.BytesIO()
        with tarfile.open(fileobj=archive_bytes, mode="w") as archive:
            info = tarfile.TarInfo("upload.txt")
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        assert seed.put_archive("/source", archive_bytes.getvalue())
        seed.remove(force=True)
        seed = None

        document = """services:
  postgres:
    image: postgres:16
    environment: {POSTGRES_DB: app, POSTGRES_USER: postgres}
    volumes: [pgdata:/var/lib/postgresql/data]
  files:
    image: example/files
    volumes: [files:/data]
volumes:
  pgdata: {}
  files: {}
"""
        plan = BackupPlan.model_validate({"version": 1,
            "database": {"service": "postgres", "database": "app", "method": "logical_dump",
                         "credential_env": "RP_TEST_PASSWORD", "destination": "db/app.dump"},
            "file_volumes": [{"service": "files", "mount_path": "/data", "destination": "files/data"}]})
        inventory = build_source_inventory(plan, project, inspect_compose_document(document))
        context = ProjectContext(Path("."), Path("compose.yaml"), project, True)
        monkeypatch.setenv("RP_TEST_PASSWORD", "test-only-password")
        monkeypatch.setenv("RESTOREPROOF_RESTIC_PASSWORD", "restic-test-only-password")
        diagnostics = []


        def capture(operation_id, call, *args, **kwargs):
            try:
                return call(*args, **kwargs)
            except Exception as error:
                diagnostics.append({
                    "operation_id": operation_id,
                    "exception_type": type(error).__name__,
                    "status_code": getattr(error, "status_code", None),
                    "error_category": _safe_docker_archive_error_category(
                        getattr(error, "explanation", None), {}
                    ),
                })
                raise

        class DiagnosticContainer:
            def __init__(self, container, prefix):
                self._container = container
                self._prefix = prefix
                host_config = container.attrs.get("HostConfig", {})
                mount = next((item for item in container.attrs.get("Mounts", [])
                              if item.get("Destination") == "/run/restoreproof"), {})
                self.host_config = {
                    "ReadonlyRootfs": host_config.get("ReadonlyRootfs"),
                    "tmpfs_target_configured": "/run/restoreproof" in host_config.get("Tmpfs", {}),
                    "target_mount_type": mount.get("Type"),
                    "target_mount_rw": mount.get("RW"),
                }

            def put_archive(self, *args, **kwargs):
                try:
                    return self._container.put_archive(*args, **kwargs)
                except Exception as error:
                    diagnostics.append({
                        "operation_id": f"{self._prefix}.secret_upload",
                        "exception_type": type(error).__name__,
                        "status_code": getattr(error, "status_code", None),
                        "error_category": _safe_docker_archive_error_category(
                            getattr(error, "explanation", None), self.host_config),
                        "helper_host_config": self.host_config,
                    })
                    raise

            def exec_run(self, command, *args, **kwargs):
                if command and command[0] == "pg_dump":
                    operation_id = "postgres.pg_dump_exec"
                elif command and command[0] == "pg_restore":
                    operation_id = "postgres.dump_integrity_exec"
                elif command and command[0] == "mkdir":
                    operation_id = f"{self._prefix}.secret_directory_prepare"
                else:
                    operation_id = f"{self._prefix}.command_exec"
                return capture(operation_id, self._container.exec_run,
                               command, *args, **kwargs)

            def get_archive(self, *args, **kwargs):
                return capture("postgres.dump_archive_retrieval",
                               self._container.get_archive, *args, **kwargs)

            def remove(self, *args, **kwargs):
                return capture(f"{self._prefix}.helper_cleanup",
                               self._container.remove, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self._container, name)

        class DiagnosticContainers:
            def __init__(self, containers, prefix):
                self._containers = containers
                self._prefix = prefix

            def list(self, *args, **kwargs):
                return capture(f"{self._prefix}.container_list", self._containers.list,
                               *args, **kwargs)

            def run(self, *args, **kwargs):
                container = capture(f"{self._prefix}.helper_create", self._containers.run,
                                    *args, **kwargs)
                return DiagnosticContainer(container, self._prefix)

        class DiagnosticVolumes:
            def __init__(self, volumes):
                self._volumes = volumes

            def list(self, *args, **kwargs):
                return capture("restic.volume_lookup", self._volumes.list,
                               *args, **kwargs)

        class DiagnosticImages:
            def __init__(self, images):
                self._images = images

            def get(self, *args, **kwargs):
                return capture("restic.image_lookup", self._images.get,
                               *args, **kwargs)

        class DiagnosticClient:
            def __init__(self, client, prefix):
                self.containers = DiagnosticContainers(client.containers, prefix)
                self.volumes = DiagnosticVolumes(client.volumes)
                self.images = DiagnosticImages(client.images)

        class DiagnosticBackupBackend(DockerBackupBackend):
            def _pg_dump(self, client, context, source, destination, credential):
                return super()._pg_dump(DiagnosticClient(client, "postgres"), context, source,
                                        destination, credential)

            def _restic(self, client, context, source, destination):
                return super()._restic(DiagnosticClient(client, "restic"), context, source,
                                       destination)
        print("DOCKER_DIAGNOSTICS:", repr(diagnostics))
        result = run_backup(plan, project, inventory, inventory.inventory_hash, DiagnosticBackupBackend(),
                            {project: context}, tmp_path)
        print("DOCKER_DIAGNOSTICS:", repr(diagnostics))
        assert result["status"] == "complete", {
                 "errors": result["errors"],
                 "artifacts": result["artifacts"],
                 "diagnostics": diagnostics,
        }
        assert {item["method"] for item in result["artifacts"]} == {"pg_dump", "restic"}
        assert all(item["integrity_verified"] and item["size_bytes"] > 0 for item in result["artifacts"])
        restored = run_restore(result["run_id"], DockerRestoreBackend(), {project: context},
                               tmp_path, tmp_path / "restore-runs")
        assert restored["status"] == "verified", restored["errors"]
        restic_result = next(item for item in restored["sources"] if item["method"] == "restic")
        assert restic_result["evidence"]["restored_file_count"] == 1
    finally:
        if seed is not None:
            seed.remove(force=True)
        if database is not None:
            database.remove(force=True)
        volume.remove(force=True)
        network.remove()
