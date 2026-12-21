# Codex evidence: P6-T1 Controlled Backup Execution

## Work performed

- Added a fail-closed execution gate bound to the expected canonical inventory hash and complete, unambiguous static coverage.
- Added `POST /api/backup-runs`, separate from plan validation. Run records include plan/inventory hashes, source IDs, method, UTC times, artifact size/SHA-256, integrity status, sanitized error codes, and Restic metadata.
- Added a Docker SDK backend that accepts local Docker only, requires server opt-in and pre-existing pinned worker images, refuses unlabelled resources, uses disposable helper containers, and never mounts PostgreSQL PGDATA. PostgreSQL uses custom `pg_dump` plus `pg_restore --list`. File sources use Restic with a read-only volume mount, isolated per-run repository, `restic check --read-data`, and snapshot metadata verification.
- The executor refuses file volumes with running attachments instead of stopping or pausing source services. It writes failed manifests for blocked and failed runs.
- Repaired `compose.yaml` so `sample_uploads` is declared and mounted at `/app/data`; added ownership labels; included MinIO `/data` in `plans/default.yaml`.
- Adjusted inventory handling to exclude only the conventional PostgreSQL data mount from Restic coverage; database-only logical backup does not claim roles, globals, or tablespaces.
- Added unit coverage for execution gates, manifest/artifact success, secret non-disclosure, failed commands, empty artifacts, and incomplete coverage. Added a real isolated Docker integration test that runs PostgreSQL and Restic only when the Docker SDK/daemon and pinned images are available.

## Verification actually run

From `backend`:

```text
python -m pytest -q
.....s.................................................................. [ 83%]
..............                                                           [100%]
87 passed, 1 skipped in 2.11s

ruff check app tests
All checks passed!
```

The one skip is Docker integration: the Docker SDK is unavailable in this environment. No PostgreSQL dump or Restic snapshot was created here. There is no runtime success evidence from this environment.

## Limitations

Execution is disabled by default. The demo registry requires explicit opt-in and server-provided credentials. File-volume backup requires quiescence and will fail while a container is attached. PostgreSQL helper dump staging uses a bounded 1 GiB tmpfs, so larger databases can fail closed. Per-source Restic repositories are used; there is no cross-source atomic snapshot, retention/pruning, signed manifest, or restore execution. Docker integration tests need to be run in an environment with the Docker SDK, local daemon, and pinned worker images preloaded.

## Files

See the P6-T1 Git changeset and `DEVLOG.md` for the committed file list and verification. Implementation commit: `1444dba676ae666395655a0657b5fbcdcf097d6e` (`Codex-Task: P6-T1`).
