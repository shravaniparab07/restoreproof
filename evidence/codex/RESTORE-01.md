# Codex Evidence: P7-T1 Isolated Clean-Room Restore Execution

## Actual work performed

- Added `POST /api/restore-runs`, taking only a backup run UUID. Server resolves backup manifests under its fixed evidence root; request callers provide no filesystem path, volume or Docker endpoint.
- Added manifest safety gates for P6 manifest version/run identity/status/self-checksum, plan and inventory digests, one required artifact per source, exact source/method mapping, normalized relative paths, file/repository existence, size, SHA-256, and Restic snapshot identity.
- Added a PostgreSQL restore path that mounts the verified dump read-only into a new network-disabled disposable PostgreSQL container. It requires database readiness, successful `pg_restore`, and `SELECT 1`; container is removed on completion or failure.
- Added a Restic restore path with a read-only repository mount, network-disabled helper, private tmpfs credential, full repository check, snapshot-ID check, snapshot listing, restore into a fresh attempt directory, and restored regular-file count check. Helper is removed; failed partial targets are removed. Successful file restore output remains under the ignored evidence path for the next deterministic verification stage.
- Restore attempt evidence records source-level `verified`/`unverified`/`failed` outcomes, timestamps, backup manifest digest, sanitized error codes, and its own digest.
- Added unit tests for valid manifests, stale/corrupt artifacts, incomplete and mismatched manifests, unsafe paths, unavailable manifests, unverified results and cleanup on failure. Extended the real Docker integration test to restore both a real PostgreSQL dump and Restic snapshot when Docker infrastructure is available.

## Verification actually performed

In `backend`:

```text
python -m pytest -q -rs
.......s................................................................ [ 74%]
.........................                                                [100%]
=========================== short test summary info ============================
SKIPPED [1] tests\\test_backup_integration.py:29: Docker integration skipped: Docker SDK is unavailable
98 passed, 1 skipped in 2.73s

ruff check app tests
All checks passed!

git diff --check
(no output; exit code 0)
```

Environment probe: `importlib.util.find_spec('docker')` returned `False`; `docker --version` failed because the command is not installed. No real PostgreSQL restore or Restic restore was run in this environment.

## Security and reliability limits

The P6 manifest checksum is an unkeyed integrity digest, not an authenticated signature. Successful restored file data is retained under `evidence/restore-runs/` and may be sensitive; do not commit it. The PostgreSQL clean-room container is removed after checks, so a later verifier must restore again or rely on recorded restore evidence. Restic verifies its snapshot and restored file count; application-specific content assertions remain for the deterministic verifier. Integration tests require the Docker SDK, local daemon, and preloaded pinned images.

## Changed files

`backend/app/backup/restore.py`, `backend/app/main.py`, `backend/tests/test_backup_restore.py`, `backend/tests/test_backup_integration.py`, `README.md`, `docs/api/backup-plan-validation.md`, `docs/lifecycle/06-backup-execution-design.md`, `docs/lifecycle/07-restore-execution.md`, `DEVLOG.md`, and this evidence record.


Implementation commit: b3862dd88475059b2cb95d9fcccc86a74f7dc55 (Codex-Task: P7-T1).
