# Backup plan validation API

## `POST /api/backup-plans/validate`

This endpoint validates YAML structure using the same Pydantic schema as the plan parser. If `project_id` names a registered server-side project, it also reads that project's Compose YAML and resolves declarations. It never asks the caller for a Compose path. It does not interpolate environment variables, inspect Docker/runtime volumes, read volume data, start containers, create backups, or execute shell commands.

### Request

```json
{
  "yaml": "version: 1\ndatabase:\n  service: postgres\n  database: restoreproof\n  method: logical_dump\n  credential_env: POSTGRES_PASSWORD\n  destination: database/restoreproof.dump\nfile_volumes:\n  - service: sample-app\n    mount_path: /app/data\n    destination: files/sample-app-data\n",
  "project_id": "restoreproof-demo"
}
```

`project_id` is optional. Without it, only schema validation runs. The server currently registers `restoreproof-demo`; deployments add trusted project contexts to the server-side registry. Unknown request fields are rejected, so a caller cannot supply `compose_path` or a host source path. Plan and Compose YAML reject duplicate mapping keys. The plan schema rejects unknown plan fields, unsupported versions/methods, invalid identifiers, unsafe paths, and colliding artifact destinations. Plan YAML is limited to 65,536 UTF-8 bytes and Compose YAML to 1 MiB.

### Structurally valid response

```json
{
  "valid": true,
  "validation_scope": "schema_and_compose",
  "schema_validation": "valid",
  "source_resolution": "compose_declared",
  "compose_source_resolution": {
    "status": "declared",
    "inventory": {
      "declared_services": ["postgres", "sample-app"],
      "declared_named_volumes": ["sample-data"],
      "mount_destinations": [
        {"service": "sample-app", "mount_path": "/app/data", "source_type": "named_volume"}
      ]
    },
    "findings": []
  },
  "source_inventory": {
    "version": 1,
    "project_id": "fixture-project",
    "evidence_scope": "compose_declarations",
    "sources": [
      {"source_id": "src_111111111111111111111111", "source_kind": "postgres_database", "service": "postgres", "database": "restoreproof", "mount_path": null, "volume_name": null, "backup_method": "pg_dump", "disposition": "covered", "destinations": ["database/restoreproof.dump"], "reason_code": null},
      {"source_id": "src_222222222222222222222222", "source_kind": "named_volume_mount", "service": "sample-app", "database": null, "mount_path": "/app/data", "volume_name": "sample-data", "backup_method": "restic", "disposition": "covered", "destinations": ["files/sample-app-data"], "reason_code": null}
    ],
    "inventory_hash": "<64 lowercase hexadecimal characters>"
  },
  "inventory_comparison": {
    "inventory_hash": "<same inventory hash>",
    "covered": ["src_111111111111111111111111", "src_222222222222222222222222"],
    "uncovered": [],
    "unsupported": [],
    "ambiguous": []
  },
  "inventory_coverage": "complete",
  "backup_execution": "not_started",
  "execution_started": false,
  "plan": {
    "version": 1,
    "database": {
      "service": "postgres",
      "database": "restoreproof",
      "method": "logical_dump",
      "credential_env": "POSTGRES_PASSWORD",
      "destination": "database/restoreproof.dump"
    },
    "file_volumes": [
      {
        "service": "sample-app",
        "mount_path": "/app/data",
        "destination": "files/sample-app-data"
      }
    ]
  },
  "errors": []
}
```

Without `project_id`, `validation_scope` is `schema_only`, `schema_validation` is `valid`, `source_resolution` is `not_performed`, and inventory fields are `null`/`not_performed`. A schema-valid plan can still fail Compose resolution. With a registered project, status `declared` means its services, configured PostgreSQL database, and supported named-volume mount destinations are present in static Compose declarations. It does not mean the containers or Docker volumes exist at runtime, that a volume contains data, or that a backup can be made. `inventory_coverage` is `complete` only when every inventoried persistent source has one supported, non-conflicting plan assignment. Bind, anonymous, tmpfs, external, custom-name, and non-local-driver volume sources are rejected for file backup plans. The example success response is illustrative: the registered `restoreproof-demo` Compose project has no `/app/data` mount and returns `mount_missing` for the sample plan.

The source inventory is canonical and immutable for one validation result. PostgreSQL source IDs derive from project ID, service, and database. Named-volume mount IDs derive from project ID, service, mount destination, and declared named volume. IDs use a stable SHA-256 prefix. `inventory_hash` is SHA-256 over canonical UTF-8 JSON containing the inventory version, project ID, declaration-only evidence scope, and source records sorted by source ID. Coverage comparison groups source IDs into `covered`, `uncovered`, `unsupported`, and `ambiguous`. Current mappings are PostgreSQL database → `pg_dump` and supported local named-volume mount → `restic`.

### Invalid plan response

Malformed plan YAML and schema failures return HTTP 200 with `valid: false`, `schema_validation: "invalid"`, `plan: null`, and sanitized errors. Malformed or unsafe Compose input returns `schema_validation: "valid"`, `source_resolution: "failed"`, and stable Compose findings. Request-body shape errors return HTTP 422 with sanitized field errors and no submitted input values.

```json
{
  "valid": false,
  "validation_scope": "schema_and_compose",
  "schema_validation": "valid",
  "source_resolution": "failed",
  "compose_source_resolution": {
    "status": "failed",
    "inventory": {"declared_services": ["postgres", "sample-app"], "declared_named_volumes": [], "mount_destinations": []},
    "findings": [
      {"path": "file_volumes.0.mount_path", "code": "mount_missing", "message": "File source mount destination is not declared by this service."}
    ]
  },
  "source_inventory": {"version": 1, "project_id": "fixture-project", "evidence_scope": "compose_declarations", "sources": [], "inventory_hash": "<hash>"},
  "inventory_comparison": {"inventory_hash": "<hash>", "covered": [], "uncovered": [], "unsupported": [], "ambiguous": []},
  "inventory_coverage": "incomplete",
  "backup_execution": "not_started",
  "execution_started": false,
  "plan": null,
  "errors": [
    {
      "path": "file_volumes.0.mount_path",
      "code": "mount_missing",
      "message": "File source mount destination is not declared by this service."
    }
  ]
}
```

Stable finding codes include `project_not_registered`, `compose_duplicate_key`, `compose_malformed_yaml`, `service_missing`, `postgres_service_unverifiable`, `database_name_unverifiable`, `database_name_mismatch`, `mount_missing`, `mount_ambiguous`, `duplicate_volume_reference`, `volume_source_unsupported`, `volume_not_declared`, `external_volume_unsupported`, and `volume_driver_unsupported`. Inventory comparison may also report `source_mount_missing`, `database_source_missing`, or other source-specific `reason_code` values. Findings include a field location and sanitized explanation. The response may include service names, named-volume declarations, and container mount destinations, but never bind source paths or environment values. Compose source resolution remains a static declaration check. Backup execution is a separate endpoint described below.

## Controlled backup run

`POST /api/backup-runs` accepts `yaml`, a server-registered `project_id`, and the exact `expected_inventory_hash` returned by validation. The endpoint reparses the plan, resolves the registered Compose project, rebuilds the inventory, and records a terminal run manifest. Callers cannot supply filesystem paths.

Execution requires an enabled project context, complete unambiguous inventory, local Docker Engine, pre-existing pinned worker images, and correctly labelled project-owned resources. PostgreSQL is backed up with a disposable `pg_dump` worker; raw PGDATA is never mounted. File volumes are mounted read-only in a network-disabled Restic worker. A file volume with a running container attachment is refused because this implementation does not stop or pause services. Complete status requires a nonempty artifact, `pg_restore --list` or `restic check --read-data`, and verified Restic snapshot metadata. Manifests live below `evidence/backup-runs/<run-id>/manifest.json` and omit credential values.

The demo registry is disabled unless `RESTOREPROOF_ENABLE_DEMO_BACKUPS=1`. It also requires server-side `POSTGRES_PASSWORD` and `RESTOREPROOF_RESTIC_PASSWORD` values and a local daemon. Validation remains non-executing. Restore execution is not provided.

## P6-T1 controlled execution status

The executor and `POST /api/backup-runs` are implemented behind server-owned project registration and an opt-in execution flag. The demo Compose configuration now declares the `sample_uploads` volume and mounts it at `/app/data`; the plan also assigns MinIO `/data` to Restic. PostgreSQL's conventional PGDATA mount is excluded from file backup inventory because the logical database source maps to `pg_dump`; this does not cover cluster globals, roles, or tablespaces.

This environment has no Docker CLI, Docker Python SDK, or Restic CLI. Docker-backed integration tests are marked/skipped when the SDK or daemon is absent. Unit tests exercise the pure coverage gate, manifest persistence, secret redaction, artifact existence/integrity gate, and failure recording. No real backup is claimed from this environment.

Execution has additional runtime constraints: only a local daemon is accepted; worker images must already be present; running source file-volume attachments cause refusal; Docker resources require demo ownership labels. PostgreSQL artifacts are staged in a bounded 1 GiB worker tmpfs and may fail for larger databases. Restic repositories are per-source and per-run. The executor does not provide atomic cross-source snapshots, repository retention/pruning, or signed manifests. A failed run may leave run-owned partial artifacts and records them with failed status.

## Isolated restore run

`POST /api/restore-runs` accepts only `{"backup_run_id":"<UUID>"}`. The server resolves the run under its fixed backup evidence root; callers cannot provide an artifact path, Compose path, container name, or Docker endpoint. Restore requires an enabled server-registered project context and a P6 manifest whose checksum, run identity, completed status, source/artifact mapping, artifact paths, sizes, and SHA-256 digests validate.

PostgreSQL custom dumps are mounted read-only into a fresh network-disabled disposable PostgreSQL container. Restore command status and a `SELECT 1` availability check are required for `verified`. Restic repositories are mounted read-only into a network-disabled helper; the worker checks repository integrity, confirms the recorded snapshot ID, restores to an isolated run-owned destination, and compares restored file count with snapshot listing metadata. The PostgreSQL clean-room container and helper workers are removed on success and failure. Successfully restored file data and a machine-readable restore manifest are retained under `evidence/restore-runs/` for the next verification stage; failed partial targets are removed.

The response status is `verified`, `unverified`, or `failed`. A successful worker exit without the required content/availability checks is `unverified`; rejected manifests and failed commands are `failed`. Secret values and internal paths are omitted. Restore status is evidence of restore execution only, not the deterministic recovery PASS/FAIL verdict. Manifest hashes are integrity checks, not signatures or authentication. Docker SDK, local daemon, and pinned PostgreSQL/Restic images are required.

## Deterministic verification run

`POST /api/verification-runs` accepts a P7 `restore_run_id`, optional `expected_database_records` keyed by source ID (each record has `record_id` and `payload`), and optional `expected_file_sha256` maps keyed by source ID and restore-relative file path. Expected values are caller-provided ground truth; the verifier never returns record payload contents, only IDs and SHA-256 values for content mismatches.

The service validates the retained restore-manifest checksum, then compares expected database records with a `database-records.json` evidence file under the restored source directory. File sources are walked without following symlinks and checked for missing, unexpected, and SHA-256-mismatched files. The machine-readable report is retained under `evidence/verification-runs/` with per-source expected/actual counts and exact discrepancy types. Overall status is `VERIFIED`, `FAILED`, or `UNVERIFIED`; missing ground truth, missing database-record evidence, or incomplete restore evidence cannot produce `VERIFIED`.

The current P7 PostgreSQL adapter records database readiness but does not export application rows into `database-records.json`. Therefore real P7 PostgreSQL restores are `UNVERIFIED` for record comparison until an application-specific deterministic evidence adapter supplies that file. The generic record comparator and synthetic scenario are fully exercised without Docker. No LLM participates in the status decision.

## Reproducible synthetic scenario

`POST /api/demo/recovery-verification` returns a passing synthetic health check, a complete record/file comparison, and a second comparison with one database record removed. The latter reports `FAILED` with a `missing_record` discrepancy for the missing ID. This endpoint uses temporary synthetic data and does not access Docker or production sources.
