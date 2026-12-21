# RestoreProof lifecycle 06: Backup execution design

**Task:** P5-T1 — design only. No executor is implemented or run.

## Design objective and hard gates

An executor may act only on a schema-valid plan, a registered server-side project, and a canonical source inventory whose `inventory_coverage` is complete. Unsupported, uncovered, or ambiguous sources block a complete backup run. The executor must bind a run to the exact plan and inventory hashes it validated and reject changes between validation and execution.

The current endpoint only reads Compose declarations. Runtime availability must be checked by the future executor through typed operations, with explicit evidence. It must never translate `source_resolution: compose_declared` into a claim that a source or backup is available.

## Typed orchestration and least privilege

The API/control plane should create an immutable job request containing registered project ID, plan version/digest, source inventory hash, run ID, idempotency key, bounded timeout, and requested source IDs. It passes typed source records to a dedicated executor service. No LLM or user-supplied shell string is accepted.

Use a dedicated backup worker image pinned by digest and a narrow Docker Engine API broker exposing only allow-listed worker lifecycle operations. Do not mount the Docker socket into backup workers. Do not execute a Compose file, invoke the Compose CLI, use `shell=True`, or mount arbitrary host paths. Source named volumes are referenced by registered Compose volume identity and mounted read-only into a disposable worker. The worker gets access only to its selected source and its run-scoped artifact destination. Apply resource limits, network egress allow-lists, non-root UID, read-only root filesystem, dropped capabilities, and short-lived credentials.

PostgreSQL access should be restricted to the selected service/database and a read-only backup role where PostgreSQL permits. Secret references resolve via a configured secret provider directly into a short-lived protected channel such as a private tmpfs file; never put credential values in argv, URLs, logs, exception messages, evidence, or the manifest. Restic repository credentials receive only the repository permissions required for create/read/check and must not be able to delete/prune unrelated snapshots.

Backups are read operations on source data. The design must not stop, pause, reconfigure, or mutate production services or volumes. If consistency requires application quiescence and no read-only snapshot protocol is available, fail the run rather than changing the source stack.

## PostgreSQL logical backup with `pg_dump`

1. Revalidate the registered source and inventory hash immediately before dispatch.
2. Start the pinned worker in the registered project network with no published ports and only the selected database connectivity.
3. Supply the database credential through the protected secret channel. Connect to the Compose service name on its internal network; do not resolve arbitrary host addresses from Compose.
4. Invoke `pg_dump` using a fixed argv template and an allow-listed database identifier. Prefer custom archive format (`--format=custom`) and disable owner/ACL restoration where the restore contract calls for it (`--no-owner`, `--no-acl`). Never shell-interpolate plan values.
5. Stream stdout to run-owned encrypted artifact staging while computing SHA-256 and byte count. Capture stderr only after scrubbing and bound it; never include secret values.
6. Record client/server versions, database source ID, UTC start/end, dump format, exit status, size, checksum, and consistency declaration. `pg_dump` provides a transactionally consistent snapshot for that one database, but separate database dumps are not one cross-database atomic snapshot.

`pg_dump` does not include cluster-wide roles and tablespaces. Until a separately typed and tested globals strategy is specified, the manifest must list those as not covered where they are required; a database-only artifact must not claim full cluster recovery. PostgreSQL raw data-directory volumes remain unsupported by the current inventory and must not be copied with Restic while active.

## Named-volume backup with Restic

1. Accept only a source inventory record whose method is `restic` and whose volume is a local Compose-managed named volume with no host driver options.
2. Require an application-defined read-only consistency/snapshot protocol or a source that is known quiescent. Never pause/stop or otherwise mutate a production stack to obtain consistency. If the requirement cannot be proven, fail or mark the artifact non-restorable and block a complete run.
3. Attach the named volume read-only to a disposable pinned Restic worker at a fixed in-container source mount. Do not derive host mount paths from Docker internals.
4. Write to a run-scoped encrypted Restic repository or isolated run namespace using the repository credentials from the secret provider. Pass only fixed argv operations and typed tags (`run_id`, source ID, inventory hash); do not interpolate YAML strings into commands.
5. Record Restic snapshot ID, repository identity (not credentials), source ID, selected tree, tool version, UTC times, consistency method/evidence, and the repository check result. Run an appropriate `restic check` before marking the artifact committed. A successful snapshot command alone is not an integrity check.

Restic content-addresses and checks encrypted repository data internally. The manifest should also record a digest of the canonical snapshot metadata and the returned snapshot ID. A restore-side `restic check` and sample restore/read are required later; they are not performed during backup-plan validation.

## Snapshot metadata and artifact manifest

Create a versioned machine-readable manifest, for example:

```json
{
  "manifest_version": 1,
  "run_id": "server-generated-id",
  "status": "complete",
  "created_at_utc": "timestamp",
  "project_id": "registered-id",
  "plan_digest_sha256": "...",
  "source_inventory_hash": "...",
  "sources": [
    {
      "source_id": "src_...",
      "method": "pg_dump",
      "status": "complete",
      "artifact_uri": "run-scoped opaque URI",
      "size_bytes": 123,
      "sha256": "...",
      "started_at_utc": "timestamp",
      "finished_at_utc": "timestamp",
      "consistency": {"kind": "postgresql_dump_snapshot", "verified": true},
      "tool": {"name": "pg_dump", "version": "pinned version"}
    }
  ]
}
```

The real schema should require one artifact record per required source and include errors, retry count, Compose file digest, source metadata, plan/inventory versions, destination metadata, Restic snapshot ID/repository identity, checks performed, and a non-secret credential reference ID. Each plain dump gets SHA-256 over exact artifact bytes. The manifest itself is canonicalized, SHA-256 hashed, and authenticated with a signing key held outside the worker. Store it atomically after artifacts pass checks; an unsigned digest alone does not establish who produced it.

Do not mark a run `complete` until all required artifacts, integrity checks, consistency requirements, and manifest authentication succeed. Partial artifacts receive explicit `failed`/`incomplete` status and cannot be consumed as a successful backup. Never publish success from container health or process exit alone.

## Failure handling, retries, and cleanup

- Use a state machine such as `validating → preparing → snapshotting → writing → checking → committing → complete`, with terminal `failed` and `cancelled` states.
- Apply per-stage deadlines, bounded retries, exponential backoff with jitter for transient network/service errors, and an overall job deadline. Do not retry invalid plans, unsupported sources, authentication failures, checksum mismatches, or consistency failures automatically.
- A retry creates a fresh database snapshot; it must not splice bytes from two `pg_dump` runs. Tag Restic snapshots with run/source IDs and inspect for an already committed idempotency key before retrying, so retries do not silently create duplicate “complete” backups.
- Write to isolated temporary staging and atomically publish only after checks. On failure, leave a failed run manifest/evidence with sanitized cause, and remove only scratch resources/artifacts owned by that run. Do not prune or delete shared repository snapshots as cleanup.
- Cancellation stops the worker through the typed broker, records its terminal state, revokes short-lived credentials, and removes only run-owned resources. Never issue broad `docker compose down`, volume deletion, or global Restic prune.
- Treat worker loss, partial upload, repository lock, non-zero exit, timeout, and checksum mismatch as distinct stable errors. A retry cannot upgrade a failed artifact to success without rerunning the applicable checks.

## Restore verification consumes artifacts

The restore verifier should accept a signed manifest and the exact source inventory hash. It first verifies manifest authentication, plan/inventory digests, artifact existence, sizes, and SHA-256/restic repository integrity. It then provisions only a disposable isolated restore environment from a server-owned allow-listed template.

For PostgreSQL, restore the custom dump into a clean test database using a pinned `pg_restore` worker, then compare application-level ground truth (including ledger high-water mark/checksums and any global-role requirements). For Restic sources, restore only the recorded snapshot and selected named-volume tree into a new disposable volume, then validate expected files and checksums. Run startup and representative application workflows, not just a container health check. Required secrets are retrieved by reference and exercised through decrypt/read behavior without logging values.

Only the deterministic verifier may issue the final recovery PASS/FAIL verdict. Missing manifest entries, invalid signatures, incomplete artifacts, unsupported coverage, inconsistent snapshots, or failed state checks prevent PASS. Backup execution success and recovery verification success are separate outcomes.

## Design risks to resolve before implementation

- A dedicated Docker API broker is still privileged; isolate it from the API and narrow it to run-scoped worker operations.
- Read-only access does not guarantee a consistent filesystem snapshot while applications write. Require and record a known consistency protocol.
- `pg_dump` does not capture cluster globals; decide whether a separate globals artifact is required for the target application contract.
- Restic encryption, repository retention, key rotation, locking, and object-store authentication need deployment-specific policies and tests.
- Artifact manifest signing, key custody, atomic publication, and cross-source snapshot semantics require a formal schema before coding.

No backup executor or real backup is implemented in this stage. The next implementation milestone is controlled backup execution behind these typed inventory and safety gates.

## P6-T1 implementation

Added fail-closed controlled backup execution with a server-side run manifest, plan/inventory binding, disposable Docker helpers, PostgreSQL custom dumps, Restic repositories and integrity checks, and `POST /api/backup-runs`. The demo plan and Compose file now declare/mount sample uploads and assign MinIO's `/data` volume. Existing P5 inventory behavior now excludes only conventional PostgreSQL PGDATA from file-volume coverage.

Safety boundary: execution is disabled by default and requires a local Docker daemon, complete inventory, pre-existing worker images, and labelled demo resources. File-volume services must already be quiescent; RestoreProof never stops them. No real runtime backup was run in this environment because Docker/Restic tooling is unavailable.


## P7-T1 implementation note

The P7 restore endpoint validates server-owned completed manifests and artifacts before dispatch. PostgreSQL restores run in network-isolated disposable PostgreSQL containers; Restic workers have no network and write to per-attempt isolated destinations. Worker exit status alone is insufficient: PostgreSQL gets a database availability query and Restic gets repository, snapshot identity, listing, restore, and restored-file-count checks. Failed partial file targets are removed. The actual implementation and verification are recorded in docs/lifecycle/07-restore-execution.md and the Codex Evidence Pack.
