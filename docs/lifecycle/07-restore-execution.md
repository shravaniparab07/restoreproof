# RestoreProof lifecycle 07: Isolated clean-room restore execution

**Task:** P7-T1 — Isolated Clean-Room Restore Execution

## Implemented behavior

`POST /api/restore-runs` accepts only a server-recorded backup run UUID. The service loads the P6 manifest below its fixed backup evidence root and validates the UUID, manifest version/checksum, completed status, plan/inventory digests, exact source/artifact mapping, relative artifact paths, artifact size and SHA-256, and Restic snapshot identity before calling any restore backend.

PostgreSQL dumps are mounted read-only into a fresh disposable PostgreSQL container with no network and no production volume mounts. The service waits for PostgreSQL readiness, creates a fresh database, invokes `pg_restore` with fixed argv, and requires a successful `SELECT 1` before reporting `verified`. Containers are removed on success and failure.

Restic repositories are mounted read-only into a disposable network-disabled worker. It checks repository data, confirms the manifest snapshot ID exists, lists snapshot contents, restores the snapshot into a new run-owned directory, and checks that restored regular-file count matches the snapshot listing. Helper containers are removed. Successfully restored files and the restore manifest remain under `evidence/restore-runs/` for the next deterministic verification stage; failed partial output is deleted.

Restore manifests include attempt and backup run IDs, backup manifest digest, timestamps, per-source method/status/evidence, sanitized error codes, and a restore-manifest digest. Status is `verified`, `unverified`, or `failed`. Restore status is not a deterministic recovery verdict. Hashes detect accidental modification but do not authenticate manifests cryptographically.

## Safety and limitations

The API accepts no artifact path, host path, container name, or Docker endpoint. Docker access is local only. The registered project must be enabled. Clean-room containers use fixed pinned images, no published ports, no Compose network, bounded memory/PIDs, dropped capabilities, read-only roots and narrowly scoped mounts. Restic credentials are written to worker tmpfs and never placed in output.

Successful file restore data is retained as untracked, run-owned evidence; it may contain sensitive application data and must not be committed. PostgreSQL clean-room data is removed with the disposable container, so the next verifier must rerun restore or consume the recorded command and availability evidence. The manifest self-hash is not a signature. Docker-dependent integration tests require the Docker SDK, local daemon, and preloaded pinned images.

## Verification

See `evidence/codex/RESTORE-01.md` and the P7-T1 DEVLOG entry for actual pytest/Ruff results and environment skips. No real restore is claimed when Docker is unavailable.
