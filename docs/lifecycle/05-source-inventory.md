# RestoreProof lifecycle 05: Verified source inventory

**Task:** P5-T1 — Verified Source Inventory and Backup Execution Design
**Verification:** `backend` `python -m pytest -q` — 80 passed in 2.92s; `ruff check app tests` — All checks passed.

## Scope and evidence boundary

This implementation derives a canonical, immutable inventory from an already parsed Compose declaration and a Pydantic-valid backup plan. It does not access Docker, inspect runtime volume state, open source data, or execute backups. `evidence_scope: compose_declarations` is part of the inventory itself. A source marked `covered` means a unique supported method and plan destination are statically assigned; it is not a runtime availability or integrity claim.

`POST /api/backup-plans/validate` now returns `source_inventory`, `inventory_comparison`, and `inventory_coverage` when a registered Compose project parses into an inventory. If no project is selected, these are not performed. If Compose parsing fails before an inventory can be constructed, inventory fields are null.

## Typed immutable model

`backend/app/plans/inventory.py` defines frozen strict Pydantic models. A `SourceInventory` includes version, registered project ID, evidence scope, an immutable tuple of `InventorySource` records, and a deterministic SHA-256 hash. Each record contains a stable ID, kind, Compose service, database or container mount identity, optional named volume, method mapping, static coverage disposition, assigned destinations, and a stable reason code when it is not covered.

### Stable source identifiers

- PostgreSQL database ID identity: `{project_id, postgres_database, service, database}`.
- Named-volume mount ID identity: `{project_id, named_volume_mount, service, mount_path, volume_name}`.
- A source ID is `src_` followed by the first 24 lowercase hexadecimal characters of SHA-256 over canonical UTF-8 JSON for its identity. Host paths and secret values are excluded.
- A duplicate target declaration is represented as an ambiguous mount identity for that service and container destination.

### Backup method mappings

| Inventory source | Method | Static requirements |
| --- | --- | --- |
| PostgreSQL database | `pg_dump` | Static PostgreSQL image and literal matching `POSTGRES_DB` declaration |
| Compose-managed local named-volume mount | `restic` | Source volume declared locally, no custom name or driver options, unique service/container target |

PostgreSQL data-directory mounts are recorded as unsupported for Restic. A logical `pg_dump` assignment does not assert that raw PGDATA is captured. Bind mounts, anonymous volumes, tmpfs, external volumes, custom names, and non-local/host-configured drivers do not receive a supported file backup method. `tmpfs` is ephemeral and is omitted from persistent-source coverage.

## Coverage comparison and conflict detection

`compare_source_inventory` produces sorted source ID groups:

- **covered:** a supported source has one matching assignment and destination.
- **uncovered:** a supported persistent source exists in Compose but has no plan assignment.
- **unsupported:** a persistent source cannot safely map to a current method, or a plan source is missing from Compose.
- **ambiguous:** the Compose target is declared more than once, a plan assigns the same source more than once, or multiple plan entries assign the same named volume through different mount destinations.

The API reports `inventory_coverage: complete` only when uncovered, unsupported, and ambiguous groups are empty. This remains a static plan-completeness result. `backup_execution` remains `not_started`.

## Deterministic inventory hash

The inventory hash is SHA-256 over canonical UTF-8 JSON with sorted keys and compact separators. Its payload contains inventory version, project ID, evidence scope, and all fully serialized source records sorted by source ID. Coverage dispositions, mappings, reasons, and destinations are included, so changes to Compose declarations or plan assignments change the hash. Compose mapping order and environment secret values do not change the hash.

This hash is a reproducible digest, not a signature and not proof that Compose content or a Docker volume is trusted. Later evidence must also record the digest of the registered Compose file and an authenticated run manifest.

## Current project inventory implications

For `restoreproof-demo`, static inspection finds a `postgres` database declaration and `postgres_data`, plus `minio_data` mounted by MinIO. The plan assigns PostgreSQL to `pg_dump`, but its sample app source `/app/data` does not exist. `minio_data` is uncovered; PostgreSQL's raw data mount is unsupported for Restic; the planned missing app mount is an unsupported plan source. Thus no complete inventory can currently be reported for the default Compose project. This is expected and does not imply runtime inspection.

## Tests

`backend/tests/test_source_inventory.py` verifies stable source IDs and method mappings, deterministic inventory/hash output despite Compose mapping order changes, immutability, all four comparison groups, duplicate assignments, and that generation makes no subprocess/Docker call or host filesystem access and does not expose bind paths or environment secrets. API tests assert inventory output is explicitly declaration-scoped and that declared sources can still leave other persistent Compose state uncovered.

## Known limitations

- Runtime Docker source/volume presence, contents, permissions, health, and mutability are not observed.
- Compose `extends`, `include`, profiles, interpolation, and env files remain unsupported or unresolved.
- The inventory does not yet model PostgreSQL cluster globals, roles, extensions, or cross-database consistency. The executor must not claim a complete PostgreSQL recovery until those requirements are explicitly handled.
- The registry is an in-code server-owned mapping and contains one demo project.

The next design document specifies a controlled executor boundary. No backup execution is part of this stage.

## P6-T1 implementation note

P6-T1 changed the inventory treatment of the conventional PostgreSQL PGDATA destination: it is omitted from file-volume source coverage because the matching database source is backed up logically with `pg_dump`. It is never mounted in a Restic worker. Other PostgreSQL persistent mounts remain unsupported. The default sample plan now assigns both sample uploads and MinIO `/data`; static coverage still does not establish runtime availability.
