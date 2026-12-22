"""Controlled, fail-closed backup execution for registered Compose projects."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tarfile
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from app.plans.compose_inspector import PROJECT_REGISTRY, ProjectContext
from app.plans.inventory import SourceInventory, compare_source_inventory
from app.plans.schema import BackupPlan

POSTGRES_WORKER_IMAGE = "postgres@sha256:ecbbbb0453093dc78b6b392958709fe7a7c631c1e860f0123ef4938c2c5246ea"
RESTIC_WORKER_IMAGE = "restic/restic@sha256:8f5a62b422a2cb1277ea0dd6e826fe1acf649e5b9f02d60e5268d5fd1976255a"
EXECUTION_TIMEOUT_SECONDS = 300


class ExecutionFailure(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class BackupBackend(Protocol):
    def execute_source(self, project_id: str, context: ProjectContext, source: Any,
                       destination: Path, credential: str | None) -> dict[str, Any]: ...


def _canonical_hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def execution_gate(inventory: SourceInventory, expected_inventory_hash: str,
                   context: ProjectContext) -> None:
    comparison = compare_source_inventory(inventory)
    if not context.execution_enabled:
        raise ExecutionFailure("execution_disabled", "Backup execution is disabled for this project.")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_inventory_hash) or inventory.inventory_hash != expected_inventory_hash:
        raise ExecutionFailure("inventory_changed", "Inventory hash does not match the validated plan.")
    if comparison.uncovered or comparison.unsupported or comparison.ambiguous:
        raise ExecutionFailure("incomplete_coverage", "Required backup sources are not uniquely covered.")


def _artifact_info(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    if path.is_file() and not path.is_symlink():
        files = [path]
    elif path.is_dir() and not path.is_symlink():
        files = sorted(item for item in path.rglob("*") if item.is_file() and not item.is_symlink())
        if any(item.is_symlink() for item in path.rglob("*")):
            raise ExecutionFailure("artifact_unsafe", "Backup repository contains an unsupported filesystem entry.")
    else:
        raise ExecutionFailure("artifact_missing", "Backup artifact was not created as a regular file or repository.")
    for item in files:
        relative = item.name if path.is_file() else item.relative_to(path).as_posix()
        digest.update(relative.encode("utf-8") + b"\0")
        with item.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                size += len(chunk)
                digest.update(chunk)
    if size == 0:
        raise ExecutionFailure("artifact_empty", "Backup artifact is empty.")
    return size, digest.hexdigest()


def run_backup(plan: BackupPlan, project_id: str, inventory: SourceInventory,
               expected_inventory_hash: str, backend: BackupBackend,
               registry: dict[str, ProjectContext] | None = None,
               evidence_root: Path | None = None) -> dict[str, Any]:
    contexts = PROJECT_REGISTRY if registry is None else registry
    context = contexts.get(project_id)
    run_id = str(uuid.uuid4())
    started = datetime.now(UTC)
    root = evidence_root or Path(__file__).resolve().parents[3] / "evidence" / "backup-runs"
    run_dir = root / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    records: list[dict[str, Any]] = []
    status = "failed"
    errors: list[dict[str, str]] = []
    try:
        if context is None:
            raise ExecutionFailure("project_not_registered", "Project is not registered on this server.")
        execution_gate(inventory, expected_inventory_hash, context)
        plan_by_source: dict[str, tuple[str, str]] = {}
        for source in inventory.sources:
            if source.disposition != "covered":
                continue
            if source.source_kind == "postgres_database":
                plan_by_source[source.source_id] = (plan.database.destination, plan.database.credential_env)
            else:
                match = next((item for item in plan.file_volumes
                              if item.service == source.service and item.mount_path == source.mount_path), None)
                if match is None:
                    raise ExecutionFailure("inventory_plan_mismatch", "Inventory source has no matching plan entry.")
                plan_by_source[source.source_id] = (match.destination, "")
        for source in inventory.sources:
            artifact_rel, credential_ref = plan_by_source[source.source_id]
            artifact = run_dir / artifact_rel
            artifact.parent.mkdir(parents=True, exist_ok=True)
            credential = os.environ.get(credential_ref) if credential_ref else None
            if source.source_kind == "postgres_database" and not credential:
                raise ExecutionFailure("credential_unavailable", "A required credential is unavailable to the executor.")
            try:
                metadata = backend.execute_source(project_id, context, source, artifact, credential)
                size, digest = _artifact_info(artifact)
                records.append({"source_id": source.source_id, "method": source.backup_method,
                                "status": "complete", "artifact": artifact_rel,
                                "size_bytes": size, "sha256": digest,
                                "metadata": metadata, "integrity_verified": True})
            except ExecutionFailure as error:
                records.append({"source_id": source.source_id, "method": source.backup_method,
                                "status": "failed", "artifact": artifact_rel,
                                "integrity_verified": False, "error_code": error.code})
                raise
            except Exception:  # noqa: BLE001 -- withhold worker exception details from run evidence
                records.append({"source_id": source.source_id, "method": source.backup_method,
                                "status": "failed", "artifact": artifact_rel,
                                "integrity_verified": False, "error_code": "backup_command_failed"})
                raise ExecutionFailure("backup_command_failed", "Backup worker failed; detailed output was withheld.") from None
        status = "complete"
    except ExecutionFailure as error:
        errors.append({"code": error.code, "message": error.message})
    except Exception:  # noqa: BLE001 -- keep unexpected executor errors out of public manifests
        errors.append({"code": "backup_failed", "message": "Backup run failed; internal details were withheld."})
    finished = datetime.now(UTC)
    manifest: dict[str, Any] = {
        "manifest_version": 1, "run_id": run_id, "project_id": project_id,
        "status": status, "started_at_utc": started.isoformat(), "finished_at_utc": finished.isoformat(),
        "plan_version": plan.version, "plan_sha256": _canonical_hash(plan.model_dump(mode="json")),
        "inventory_hash": inventory.inventory_hash,
        "sources": [{"source_id": source.source_id, "method": source.backup_method,
                     "required": True} for source in inventory.sources],
        "artifacts": records, "errors": errors,
    }
    manifest["manifest_sha256"] = _canonical_hash(manifest)
    temporary = run_dir / "manifest.json.tmp"
    temporary.write_text(json.dumps(manifest, sort_keys=True, indent=2), encoding="utf-8")
    temporary.replace(run_dir / "manifest.json")
    return {**manifest, "evidence_path": str((run_dir / "manifest.json").relative_to(root))}


class DockerBackupBackend:
    """Uses only pre-existing local Docker resources and disposable helper containers."""

    def execute_source(self, project_id: str, context: ProjectContext, source: Any,
                       destination: Path, credential: str | None) -> dict[str, Any]:
        try:
            import docker
        except ImportError:
            raise ExecutionFailure("docker_sdk_unavailable", "Docker execution support is unavailable on this server.") from None
        host = os.environ.get("DOCKER_HOST", "")
        if host.startswith(("tcp://", "ssh://", "http://", "https://")):
            raise ExecutionFailure("remote_docker_forbidden", "Only a local Docker daemon is permitted.")
        client = docker.from_env(timeout=15)
        try:
            client.ping()
            if source.source_kind == "postgres_database":
                return self._pg_dump(client, context, source, destination, credential or "")
            return self._restic(client, context, source, destination)
        except ExecutionFailure:
            raise
        except Exception:  # noqa: BLE001 -- convert Docker SDK details to a safe failure code
            raise ExecutionFailure("docker_operation_failed", "Docker operation failed; internal details were withheld.") from None
        finally:
            client.close()

    @staticmethod
    def _owned_volume(client: Any, context: ProjectContext, source: Any) -> str:
        volumes = client.volumes.list(filters={"label": [
            f"com.docker.compose.project={context.compose_project_name}",
            f"com.docker.compose.volume={source.volume_name}", "restoreproof.disposable=true"]})
        if len(volumes) != 1:
            raise ExecutionFailure("runtime_volume_missing", "Expected project-owned named volume is unavailable or ambiguous.")
        return volumes[0].name

    @staticmethod
    def _worker(client: Any, image: str, network: str | None, mounts: list[Any], run_id: str) -> Any:
        try:
            client.images.get(image)
        except Exception:  # noqa: BLE001 -- report image lookup failures without SDK details
            raise ExecutionFailure("worker_image_missing", "Pinned backup worker image must already exist locally.") from None
        labels = {"restoreproof.disposable": "true", "restoreproof.run_id": run_id}
        return client.containers.run(image, command=["300"], entrypoint=["/bin/sleep"],
            network=network, mounts=mounts, detach=True, read_only=True, cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"], mem_limit="512m", pids_limit=64,
            network_disabled=network is None,
            tmpfs={"/run/restoreproof": "rw,noexec,nosuid,size=1m", "/tmp": "rw,noexec,nosuid,size=1g"},
            labels=labels)

    @staticmethod
    def _put_secret(container: Any, secret: str, filename: str) -> None:
        if any(char in secret for char in "\r\n\x00"):
            raise ExecutionFailure("credential_invalid", "Credential contains unsupported characters.")
        result = container.exec_run(["mkdir", "-p", "/run/restoreproof"])
        if result.exit_code != 0:
            raise ExecutionFailure("secret_upload_failed", "Temporary credential directory could not be prepared.")
        with tempfile.TemporaryDirectory() as temp_dir:
            archive_path = Path(temp_dir) / "secret.tar"
            with tarfile.open(archive_path, "w") as archive:
                import io
                info = tarfile.TarInfo(filename)
                encoded = secret.encode("utf-8")
                info.size = len(encoded)
                info.mode = 0o600
                archive.addfile(info, io.BytesIO(encoded))
            container.put_archive("/run/restoreproof", archive_path.read_bytes())

    @staticmethod
    def _exec(container: Any, argv: list[str], environment: dict[str, str] | None = None,
              timeout: int = EXECUTION_TIMEOUT_SECONDS) -> tuple[int, Any]:
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(container.exec_run, argv, environment=environment, demux=True)
        try:
            result = future.result(timeout=timeout)
            return result.exit_code, result.output
        except TimeoutError:
            container.kill()
            raise ExecutionFailure("backup_timeout", "Backup worker exceeded its execution deadline.") from None
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _pg_dump(self, client: Any, context: ProjectContext, source: Any,
                 destination: Path, credential: str) -> dict[str, Any]:
        containers = client.containers.list(filters={"label": [
            f"com.docker.compose.project={context.compose_project_name}",
            f"com.docker.compose.service={source.service}", "restoreproof.disposable=true"]})
        if len(containers) != 1 or containers[0].status != "running":
            raise ExecutionFailure("runtime_service_unavailable", "Registered PostgreSQL service is not running uniquely.")
        networks = containers[0].attrs.get("NetworkSettings", {}).get("Networks", {})
        network = next(iter(networks), None)
        if not network:
            raise ExecutionFailure("runtime_network_unavailable", "PostgreSQL service has no registered project network.")
        helper = self._worker(client, POSTGRES_WORKER_IMAGE, network, [], str(uuid.uuid4()))
        try:
            user = source.database_user or "postgres"
            escaped_password = credential.replace("\\", "\\\\").replace(":", "\\:")
            self._put_secret(helper, f"{source.service}:5432:{source.database}:{user}:{escaped_password}", "pgpass")
            code, _ = self._exec(helper, ["pg_dump", "--format=custom", "--no-owner", "--no-acl",
                "--host", source.service, "--username", user, "--dbname", source.database,
                "--file", "/tmp/restoreproof.dump"], environment={"PGPASSFILE": "/run/restoreproof/pgpass"})
            if code != 0:
                raise ExecutionFailure("pg_dump_failed", "PostgreSQL logical backup command failed.")
            stream, _ = helper.get_archive("/tmp/restoreproof.dump")
            import io
            with tarfile.open(fileobj=io.BytesIO(b"".join(stream)), mode="r:*") as archive:
                members = [member for member in archive.getmembers() if member.isfile()]
                if len(members) != 1 or members[0].size <= 0:
                    raise ExecutionFailure("pg_dump_integrity_failed", "PostgreSQL dump artifact is invalid.")
                extracted = archive.extractfile(members[0])
                if extracted is None:
                    raise ExecutionFailure("pg_dump_integrity_failed", "PostgreSQL dump artifact is invalid.")
                data = extracted.read()
            destination.write_bytes(data)
            code, _ = self._exec(helper, ["pg_restore", "--list", "/tmp/restoreproof.dump"], timeout=30)
            if code != 0:
                raise ExecutionFailure("pg_dump_integrity_failed", "PostgreSQL dump integrity check failed.")
            return {"format": "pg_dump_custom", "integrity_check": "pg_restore_list"}
        finally:
            helper.remove(force=True)

    def _restic(self, client: Any, context: ProjectContext, source: Any,
                destination: Path) -> dict[str, Any]:
        volume_name = self._owned_volume(client, context, source)
        attached = client.containers.list(all=False, filters={"volume": volume_name})
        if attached:
            raise ExecutionFailure("volume_in_use", "File volume must be quiescent; executor will not stop source containers.")
        repo = destination
        repo.mkdir()
        from docker.types import Mount
        helper = self._worker(client, RESTIC_WORKER_IMAGE, None,
            [Mount(target="/source", source=volume_name, type="volume", read_only=True),
             Mount(target="/repository", source=str(repo.resolve()), type="bind")], str(uuid.uuid4()))
        try:
            password = os.environ.get("RESTOREPROOF_RESTIC_PASSWORD")
            if not password:
                raise ExecutionFailure("credential_unavailable", "Restic repository credential is unavailable.")
            self._put_secret(helper, password, "restic-password")
            env = {"RESTIC_REPOSITORY": "/repository", "RESTIC_PASSWORD_FILE": "/run/restoreproof/restic-password",
                   "RESTIC_CACHE_DIR": "/tmp/cache"}
            code, output = self._exec(helper, ["restic", "init"], environment=env, timeout=60)
            if code != 0:
                raise ExecutionFailure("restic_init_failed", "Restic repository initialization failed.")
            code, output = self._exec(helper, ["restic", "backup", "/source", "--json", "--tag",
                                           f"project={context.compose_project_name}"],
                                           environment=env)
            if code != 0:
                raise ExecutionFailure("restic_backup_failed", "Restic snapshot creation failed.")
            # Restic check verifies repository structure and data; exact snapshot metadata is returned.
            code, _ = self._exec(helper, ["restic", "check", "--read-data"], environment=env)
            if code != 0:
                raise ExecutionFailure("restic_integrity_failed", "Restic repository integrity check failed.")
            raw_output = output[0] if isinstance(output, tuple) else output
            lines = (raw_output or b"").decode("utf-8", errors="replace").splitlines()
            snapshot_id = None
            for line in reversed(lines):
                try:
                    summary = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(summary, dict) and isinstance(summary.get("snapshot_id"), str):
                    snapshot_id = summary["snapshot_id"]
                    break
            if not snapshot_id:
                raise ExecutionFailure("restic_snapshot_unverified", "Restic did not return a snapshot identifier.")
            code, snapshots = self._exec(helper, ["restic", "snapshots", "--json"], environment=env)
            if code != 0:
                raise ExecutionFailure("restic_snapshot_unverified", "Restic snapshot metadata could not be verified.")
            snapshot_output = snapshots[0] if isinstance(snapshots, tuple) else snapshots
            try:
                listed = json.loads((snapshot_output or b"[]").decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError):
                listed = []
            if not isinstance(listed, list) or not any(item.get("id") == snapshot_id for item in listed if isinstance(item, dict)):
                raise ExecutionFailure("restic_snapshot_unverified", "Restic snapshot is absent from repository metadata.")
            size = sum(path.stat().st_size for path in repo.rglob("*") if path.is_file())
            if size <= 0:
                raise ExecutionFailure("artifact_missing", "Restic repository contains no data.")
            return {"repository": repo.name, "repository_bytes": size, "snapshot_id": snapshot_id,
                    "integrity_check": "restic_check_read_data"}
        finally:
            helper.remove(force=True)
