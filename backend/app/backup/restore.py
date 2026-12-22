"""Restore completed backup runs into isolated, disposable clean rooms."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from app.backup.executor import (
    EXECUTION_TIMEOUT_SECONDS,
    POSTGRES_WORKER_IMAGE,
    RESTIC_WORKER_IMAGE,
    ExecutionFailure,
    _artifact_info,
    _canonical_hash,
)
from app.plans.compose_inspector import PROJECT_REGISTRY, ProjectContext


class RestoreBackend(Protocol):
    def restore_source(self, context: ProjectContext, source: dict[str, Any], artifact: Path,
                       destination: Path, metadata: dict[str, Any], run_id: str) -> dict[str, Any]: ...


def _validate_manifest(manifest: Any, backup_dir: Path, expected_run_id: str) -> list[dict[str, Any]]:
    if not isinstance(manifest, dict):
        raise ExecutionFailure("manifest_invalid", "Backup manifest is not a valid object.")
    if manifest.get("manifest_version") != 1 or manifest.get("run_id") != expected_run_id:
        raise ExecutionFailure("manifest_mismatch", "Backup manifest identity or version does not match.")
    if manifest.get("status") != "complete":
        raise ExecutionFailure("backup_not_complete", "Only completed backup runs can be restored.")
    if (not isinstance(manifest.get("inventory_hash"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", manifest["inventory_hash"])
            or not isinstance(manifest.get("plan_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", manifest["plan_sha256"])):
        raise ExecutionFailure("manifest_invalid", "Backup manifest plan or inventory digest is invalid.")
    recorded_hash = manifest.get("manifest_sha256")
    unhashed = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    if not isinstance(recorded_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", recorded_hash):
        raise ExecutionFailure("manifest_invalid", "Backup manifest checksum is missing or invalid.")
    if _canonical_hash(unhashed) != recorded_hash:
        raise ExecutionFailure("manifest_corrupt", "Backup manifest checksum verification failed.")
    sources = manifest.get("sources")
    artifacts = manifest.get("artifacts")
    if not isinstance(sources, list) or not isinstance(artifacts, list) or not sources:
        raise ExecutionFailure("manifest_invalid", "Backup manifest does not contain required sources and artifacts.")
    source_map: dict[str, str] = {}
    for item in sources:
        if (not isinstance(item, dict) or not isinstance(item.get("source_id"), str)
                or not re.fullmatch(r"src_[0-9a-f]{24}", item["source_id"])
                or item.get("method") not in {"pg_dump", "restic"} or item.get("required") is not True):
            raise ExecutionFailure("manifest_invalid", "Backup manifest contains an invalid source record.")
        if item["source_id"] in source_map:
            raise ExecutionFailure("manifest_invalid", "Backup manifest contains duplicate source identifiers.")
        source_map[item["source_id"]] = item["method"]
    if len(artifacts) != len(source_map):
        raise ExecutionFailure("manifest_incomplete", "Backup manifest does not have one artifact per required source.")
    validated: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in artifacts:
        if not isinstance(item, dict):
            raise ExecutionFailure("manifest_invalid", "Backup artifact record is invalid.")
        source_id, method, relative = item.get("source_id"), item.get("method"), item.get("artifact")
        if (not isinstance(source_id, str) or source_id in seen or source_map.get(source_id) != method
                or item.get("status") != "complete" or item.get("integrity_verified") is not True
                or not isinstance(item.get("size_bytes"), int) or item["size_bytes"] <= 0
                or not isinstance(item.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
                or not isinstance(item.get("metadata"), dict)):
            raise ExecutionFailure("manifest_incomplete", "Backup artifact is missing, failed, or mismatched.")
        if not isinstance(relative, str):
            raise ExecutionFailure("manifest_invalid", "Backup artifact location is invalid.")
        posix = PurePosixPath(relative)
        if (posix.is_absolute() or relative != posix.as_posix()
                or any(part in {"", ".", ".."} for part in relative.split("/")) or "\\" in relative):
            raise ExecutionFailure("artifact_path_unsafe", "Backup artifact location is unsafe.")
        root = backup_dir.resolve(strict=True)
        try:
            candidate = (root / Path(*posix.parts)).resolve(strict=True)
        except OSError:
            raise ExecutionFailure("artifact_invalid", "Backup artifact is missing or invalid.") from None
        if not candidate.is_relative_to(root):
            raise ExecutionFailure("artifact_path_unsafe", "Backup artifact is outside its run directory.")
        try:
            size, digest = _artifact_info(candidate)
        except ExecutionFailure as error:
            raise ExecutionFailure("artifact_invalid", "Backup artifact is missing or invalid.") from error
        if size != item.get("size_bytes") or digest != item.get("sha256"):
            raise ExecutionFailure("artifact_corrupt", "Backup artifact integrity verification failed.")
        if method == "restic" and not isinstance(item["metadata"].get("snapshot_id"), str):
            raise ExecutionFailure("snapshot_identity_missing", "Restic snapshot identity is missing.")
        seen.add(source_id)
        validated.append({**item, "_path": candidate})
    if seen != set(source_map):
        raise ExecutionFailure("manifest_incomplete", "Backup manifest is missing a required artifact.")
    return validated


def run_restore(backup_run_id: str, backend: RestoreBackend,
                registry: dict[str, ProjectContext] | None = None,
                backup_root: Path | None = None, restore_root: Path | None = None) -> dict[str, Any]:
    """Validate a server-owned P6 manifest, then restore into isolated targets."""
    contexts = PROJECT_REGISTRY if registry is None else registry
    backup_base = backup_root or Path(__file__).resolve().parents[3] / "evidence" / "backup-runs"
    restore_base = restore_root or Path(__file__).resolve().parents[3] / "evidence" / "restore-runs"
    attempt_id = str(uuid.uuid4())
    started = datetime.now(UTC)
    run_dir = restore_base / attempt_id
    run_dir.mkdir(parents=True, exist_ok=False)
    statuses: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    result_status = "failed"
    context: ProjectContext | None = None
    retained = False
    try:
        try:
            parsed_id = str(uuid.UUID(backup_run_id))
        except (ValueError, TypeError, AttributeError):
            raise ExecutionFailure("backup_run_id_invalid", "Backup run identifier is invalid.") from None
        backup_base_resolved = backup_base.resolve()
        try:
            backup_dir = (backup_base_resolved / parsed_id).resolve(strict=True)
        except OSError:
            raise ExecutionFailure("manifest_unavailable", "Backup manifest is unavailable or malformed.") from None
        if not backup_dir.is_relative_to(backup_base_resolved):
            raise ExecutionFailure("backup_path_unsafe", "Backup run is outside the server evidence directory.")
        manifest_path = backup_dir / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ExecutionFailure("manifest_unavailable", "Backup manifest is unavailable or malformed.") from None
        artifacts = _validate_manifest(manifest, backup_dir, parsed_id)
        project_id = manifest.get("project_id")
        context = contexts.get(project_id) if isinstance(project_id, str) else None
        if context is None or not context.execution_enabled:
            raise ExecutionFailure("restore_context_disabled", "A server-enabled disposable project context is required.")
        retained = True
        restored_root = run_dir / "restored"
        restored_root.mkdir()
        for item in artifacts:
            destination = restored_root / item["source_id"]
            destination.mkdir()
            try:
                outcome = backend.restore_source(context, item, item["_path"], destination,
                                                 item.get("metadata", {}), attempt_id)
                verified = outcome.get("verified") is True
                statuses.append({"source_id": item["source_id"], "method": item["method"],
                                 "status": "verified" if verified else "unverified",
                                 "restored_to": f"restored/{item['source_id']}", "evidence": outcome})
            except ExecutionFailure as error:
                statuses.append({"source_id": item["source_id"], "method": item["method"],
                                 "status": "failed", "error_code": error.code})
                raise
            except Exception:  # noqa: BLE001 -- withhold restore worker exception details
                statuses.append({"source_id": item["source_id"], "method": item["method"],
                                 "status": "failed", "error_code": "restore_worker_failed"})
                raise ExecutionFailure("restore_worker_failed", "Restore worker failed; internal details were withheld.") from None
        result_status = "verified" if all(item["status"] == "verified" for item in statuses) else "unverified"
    except ExecutionFailure as error:
        errors.append({"code": error.code, "message": error.message})
    except Exception:  # noqa: BLE001 -- keep unexpected restore errors out of public manifests
        errors.append({"code": "restore_failed", "message": "Restore attempt failed; internal details were withheld."})
    if result_status == "failed":
        shutil.rmtree(run_dir / "restored", ignore_errors=True)
        retained = False
    if not retained:
        shutil.rmtree(run_dir, ignore_errors=True)
        run_dir.mkdir(parents=True, exist_ok=True)
    finished = datetime.now(UTC)
    output = {
        "restore_manifest_version": 1, "restore_run_id": attempt_id,
        "backup_run_id": backup_run_id, "backup_manifest_sha256": None,
        "status": result_status, "started_at_utc": started.isoformat(),
        "finished_at_utc": finished.isoformat(), "sources": statuses, "errors": errors,
    }
    if context is not None:
        try:
            manifest = json.loads((backup_base / backup_run_id / "manifest.json").read_text(encoding="utf-8"))
            output["backup_manifest_sha256"] = manifest.get("manifest_sha256")
        except (OSError, ValueError):
            pass
    output["restore_manifest_sha256"] = _canonical_hash(output)
    manifest_path = run_dir / "restore-manifest.json"
    temp_path = run_dir / "restore-manifest.json.tmp"
    temp_path.write_text(json.dumps(output, sort_keys=True, indent=2), encoding="utf-8")
    temp_path.replace(manifest_path)
    output["evidence_path"] = str(manifest_path.relative_to(restore_base))
    return output


class DockerRestoreBackend:
    """Restore through local Docker only; no clean-room worker joins a project network."""

    @staticmethod
    def _exec(container: Any, argv: list[str], timeout: int = EXECUTION_TIMEOUT_SECONDS) -> tuple[int, Any]:
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(container.exec_run, argv, demux=True)
        try:
            result = future.result(timeout=timeout)
            return result.exit_code, result.output
        except TimeoutError:
            container.kill()
            raise ExecutionFailure("restore_timeout", "Restore worker exceeded its execution deadline.") from None
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def restore_source(self, context: ProjectContext, source: dict[str, Any], artifact: Path,
                       destination: Path, metadata: dict[str, Any], run_id: str) -> dict[str, Any]:
        del context
        try:
            import docker
        except ImportError:
            raise ExecutionFailure("docker_sdk_unavailable", "Docker restore support is unavailable on this server.") from None
        host = os.environ.get("DOCKER_HOST", "")
        if host.startswith(("tcp://", "ssh://", "http://", "https://")):
            raise ExecutionFailure("remote_docker_forbidden", "Only a local Docker daemon is permitted.")
        client = docker.from_env(timeout=15)
        try:
            client.ping()
            if source["method"] == "pg_dump":
                return self._restore_postgres(client, artifact, run_id)
            if source["method"] == "restic":
                return self._restore_restic(client, artifact, destination, metadata, run_id)
            raise ExecutionFailure("restore_method_unsupported", "Backup method is unsupported for restoration.")
        except ExecutionFailure:
            raise
        except Exception:  # noqa: BLE001 -- convert Docker SDK details to a safe failure code
            raise ExecutionFailure("restore_worker_failed", "Restore worker failed; internal details were withheld.") from None
        finally:
            client.close()

    def _restore_postgres(self, client: Any, artifact: Path, run_id: str) -> dict[str, Any]:
        try:
            client.images.get(POSTGRES_WORKER_IMAGE)
        except Exception:  # noqa: BLE001 -- report image lookup failures without SDK details
            raise ExecutionFailure("worker_image_missing", "Pinned PostgreSQL restore image must already exist locally.") from None
        container = client.containers.run(
            POSTGRES_WORKER_IMAGE, detach=True, network_disabled=True,
            environment={"POSTGRES_USER": "postgres", "POSTGRES_DB": "postgres",
                         "POSTGRES_HOST_AUTH_METHOD": "trust"},
            volumes={str(artifact.resolve(strict=True)): {"bind": "/restore/input.dump", "mode": "ro"}},
            read_only=True, cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
            mem_limit="768m", pids_limit=96, shm_size="256m",
            tmpfs={"/var/lib/postgresql/data": "rw,nosuid,size=1g", "/var/run/postgresql": "rw,nosuid,size=16m", "/tmp": "rw,noexec,nosuid,size=64m"},
            labels={"restoreproof.disposable": "true", "restoreproof.restore_run_id": run_id},
        )
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                container.reload()
                if container.status != "running":
                    raise ExecutionFailure("restore_database_unavailable", "Disposable PostgreSQL clean room exited during startup.")
                code, _ = self._exec(container, ["pg_isready", "-h", "127.0.0.1", "-U", "postgres", "-d", "postgres"], timeout=5)
                if code == 0:
                    break
                time.sleep(1)
            else:
                raise ExecutionFailure("restore_database_timeout", "Disposable PostgreSQL clean room did not become ready.")
            code, _ = self._exec(container, ["createdb", "-h", "127.0.0.1", "-U", "postgres", "restored"])
            if code != 0:
                raise ExecutionFailure("restore_database_create_failed", "Could not create the clean-room restore database.")
            code, _ = self._exec(container, ["pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
                                             "-h", "127.0.0.1", "-U", "postgres", "-d", "restored", "/restore/input.dump"])
            if code != 0:
                raise ExecutionFailure("postgres_restore_failed", "PostgreSQL logical restore command failed.")
            code, output = self._exec(container, ["psql", "-h", "127.0.0.1", "-U", "postgres", "-d", "restored",
                                                  "-At", "-c", "SELECT 1"])
            if code != 0 or (output[0] if isinstance(output, tuple) else output or b"").strip() != b"1":
                raise ExecutionFailure("postgres_restore_unverified", "Restored PostgreSQL database availability check failed.")
            return {"verified": True, "checks": ["pg_restore_exit_status", "database_ready", "select_1"]}
        finally:
            container.remove(force=True, v=True)

    def _restore_restic(self, client: Any, artifact: Path, destination: Path,
                        metadata: dict[str, Any], run_id: str) -> dict[str, Any]:
        try:
            client.images.get(RESTIC_WORKER_IMAGE)
        except Exception:  # noqa: BLE001 -- report image lookup failures without SDK details
            raise ExecutionFailure("worker_image_missing", "Pinned Restic restore image must already exist locally.") from None
        snapshot_id = metadata.get("snapshot_id")
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[0-9a-f]{8,64}", snapshot_id):
            raise ExecutionFailure("snapshot_identity_invalid", "Restic snapshot identity is invalid.")
        password = os.environ.get("RESTOREPROOF_RESTIC_PASSWORD")
        if not password or any(char in password for char in "\r\n\x00"):
            raise ExecutionFailure("credential_unavailable", "Restic clean-room credential is unavailable.")
        destination.mkdir(parents=True, exist_ok=False)
        worker = client.containers.run(
            RESTIC_WORKER_IMAGE, command=["300"], entrypoint=["/bin/sleep"], detach=True,
            network_disabled=True, read_only=True, cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"], mem_limit="512m", pids_limit=64,
            tmpfs={"/run/restoreproof": "rw,noexec,nosuid,size=1m", "/tmp": "rw,noexec,nosuid,size=64m"},
            volumes=[{"source": str(artifact.resolve(strict=True)), "target": "/repository", "type": "bind", "read_only": True},
                     {"source": str(destination.resolve(strict=True)), "target": "/restore", "type": "bind"}],
            labels={"restoreproof.disposable": "true", "restoreproof.restore_run_id": run_id},
        )
        try:
            import io
            import tarfile
            import tempfile
            with tempfile.TemporaryDirectory() as temp_dir:
                archive_path = Path(temp_dir) / "secret.tar"
                with tarfile.open(archive_path, "w") as archive:
                    payload = password.encode("utf-8")
                    info = tarfile.TarInfo("restic-password")
                    info.size, info.mode = len(payload), 0o600
                    archive.addfile(info, io.BytesIO(payload))
                worker.put_archive("/run/restoreproof", archive_path.read_bytes())
            env = {"RESTIC_REPOSITORY": "/repository", "RESTIC_PASSWORD_FILE": "/run/restoreproof/restic-password",
                   "RESTIC_CACHE_DIR": "/tmp/cache"}
            code, _ = self._exec_env(worker, ["restic", "check", "--read-data"], env)
            if code != 0:
                raise ExecutionFailure("restic_integrity_failed", "Restic repository integrity check failed before restore.")
            code, snapshots = self._exec_env(worker, ["restic", "snapshots", "--json"], env)
            raw = snapshots[0] if isinstance(snapshots, tuple) else snapshots
            try:
                listing = json.loads((raw or b"[]").decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError):
                listing = []
            if code != 0 or not isinstance(listing, list) or not any(
                isinstance(item, dict) and item.get("id", "").startswith(snapshot_id) for item in listing
            ):
                raise ExecutionFailure("snapshot_missing", "Expected Restic snapshot is missing from its repository.")
            code, entries = self._exec_env(worker, ["restic", "ls", "--json", snapshot_id], env)
            expected_files = self._restic_file_count(entries)
            if code != 0 or expected_files is None:
                raise ExecutionFailure("snapshot_listing_failed", "Restic snapshot contents could not be verified.")
            code, _ = self._exec_env(worker, ["restic", "restore", snapshot_id, "--target", "/restore"], env)
            if code != 0:
                raise ExecutionFailure("restic_restore_failed", "Restic clean-room restoration failed.")
            actual_files = [path for path in destination.rglob("*") if path.is_file() and not path.is_symlink()]
            if len(actual_files) != expected_files:
                raise ExecutionFailure("restic_restore_unverified", "Restored file count does not match snapshot metadata.")
            digest = hashlib.sha256()
            for path in sorted(actual_files):
                relative = path.relative_to(destination).as_posix()
                digest.update(relative.encode() + b"\0")
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
            return {"verified": True, "snapshot_id": snapshot_id,
                    "restored_file_count": len(actual_files), "restored_tree_sha256": digest.hexdigest(),
                    "checks": ["snapshot_identity", "restic_check_read_data", "restic_restore_exit_status", "restored_file_count"]}
        except Exception:  # noqa: BLE001 -- clean isolated output for any failed restore operation
            shutil.rmtree(destination, ignore_errors=True)
            raise
        finally:
            worker.remove(force=True, v=True)

    @staticmethod
    def _exec_env(container: Any, argv: list[str], environment: dict[str, str]) -> tuple[int, Any]:
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(container.exec_run, argv, environment=environment, demux=True)
        try:
            result = future.result(timeout=EXECUTION_TIMEOUT_SECONDS)
            return result.exit_code, result.output
        except TimeoutError:
            container.kill()
            raise ExecutionFailure("restore_timeout", "Restore worker exceeded its execution deadline.") from None
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _restic_file_count(output: Any) -> int | None:
        raw = output[0] if isinstance(output, tuple) else output
        if not isinstance(raw, bytes):
            return None
        count = 0
        try:
            for line in raw.decode("utf-8").splitlines():
                item = json.loads(line)
                if isinstance(item, dict) and item.get("type") == "file":
                    count += 1
        except (UnicodeError, json.JSONDecodeError):
            return None
        return count
