# RestoreProof lifecycle 02: Design

**Date:** 2026-12-21  
**Scope:** A typed declarative backup plan and its validation boundary. This stage does not implement or invoke backup execution.

## Goal and boundary

Make the sources and intended artifact locations for a backup explicit, typed, versioned, and rejectable before any future executor can act. The schema in `backend/app/plans/schema.py` parses YAML and applies structural and path rules. It does not connect to Docker, inspect a Compose file, access credentials, read source data, create artifacts, or execute a backup.

Validation has two separately reportable stages:

1. **Plan validation (implemented here):** safe YAML parsing, strict Pydantic model validation, supported plan version and database method, identifier syntax, non-empty file source list, safe paths, and unique destinations.
2. **Compose source resolution (future implementation):** read a Compose project selected from a server-controlled/registered project context; confirm named services exist, the database service is PostgreSQL, each file service has the declared mount, and the mount resolves to an eligible volume/source within that project. Do not take a host project path from the submitted plan or request.

Passing stage 1 is explicitly a structurally valid plan, not proof that sources exist and not a backup result. Execution must be a separate future operation with its own authorization, isolated target, observable job state, cleanup, and evidence.

## YAML format

`plans/default.yaml` is the canonical example. The top-level mapping has exactly:

- `version`: integer literal `1`.
- `database`: one PostgreSQL source with `service`, `database`, `method`, `credential_env`, and relative artifact `destination`. The only supported method is `logical_dump`.
- `file_volumes`: one or more file sources. Each has a Compose `service`, absolute in-container `mount_path`, and relative artifact `destination`.

Example:

```yaml
version: 1
database:
  service: postgres
  database: restoreproof
  method: logical_dump
  credential_env: POSTGRES_PASSWORD
  destination: database/restoreproof.dump
file_volumes:
  - service: sample-app
    mount_path: /app/data
    destination: files/sample-app-data
```

All objects reject unknown fields and use strict types. `credential_env` is an environment-variable name only; a secret value must never appear in plan YAML, validation errors, or evidence. The Compose runtime check must use secret presence without emitting values.

## Path and source validation rules

### Artifact destinations and host paths

- Destinations are slash-separated POSIX paths relative to a future executor-created artifact root.
- Reject absolute paths, leading slash/network paths, drive-qualified paths, backslashes, NUL/control characters, empty segments, `.` segments, and `..` segments. Do not normalize an unsafe input into acceptance.
- Reject duplicate destinations across the PostgreSQL dump and all file sources. A destination is a path, not a glob or shell expression.
- The schema contains no project-root or host-source-path field. A plan cannot request `/etc`, a drive path, a UNC share, or any other host location. If a future executor resolves Compose bind mounts, it must canonicalize the resolved source and prove it remains inside the registered project boundary before reading it. Named volumes must be resolved by Docker metadata and never treated as arbitrary host paths.
- File `mount_path` is an absolute, normalized, non-root POSIX path in the container namespace. Reject traversal, empty segments, backslashes, and control characters. It is not a host path.

### PostgreSQL

- The source must name a syntactically valid Compose service and PostgreSQL database identifier.
- `method` is allow-listed to `logical_dump`; unsupported physical/raw methods are rejected until their consistency and restore semantics are designed.
- `credential_env` must be a valid uppercase environment-variable identifier, never credential material.
- Compose-aware validation must confirm that the service exists and runs a supported PostgreSQL image, that the selected database is configured/reachable, and that the credential reference can be resolved without logging its value. The current schema cannot establish these facts by itself.

### File volumes

- At least one source is required; every source names a Compose service and a container mount path.
- Compose-aware validation must resolve that service and require an exact declared mount at the requested path (or a deliberately specified mount-parent rule, to be settled before executor work). It must reject missing services, missing mounts, ambiguous overlapping mounts, and host bind sources outside the registered project root. It must handle named volumes as Docker volume references rather than guessing host paths.
- Whether read-only mounts, tmpfs, sockets, and anonymous volumes are eligible must be decided explicitly by the future resolver. Until then they are unresolved, not implicitly safe.

## Non-executing API contract

Proposed endpoint: `POST /api/backup-plans/validate`.

Request JSON:

```json
{"yaml": "version: 1\ndatabase: ...\nfile_volumes: ..."}
```

Limit the YAML string to 65,536 UTF-8 bytes. Parse with `yaml.safe_load`; require one mapping and reject malformed YAML. The existing schema parser provides stage-1 validation only. When Compose resolution is added, request context must identify a pre-registered project (for example a server-owned `project_id`), never an arbitrary filesystem path.

Response shape:

```json
{
  "valid": true,
  "validation_scope": "schema_only",
  "source_resolution": "not_performed",
  "execution_started": false,
  "plan": {"version": 1, "database": {}, "file_volumes": []},
  "errors": []
}
```

For invalid input, return `valid: false`, `execution_started: false`, `plan: null`, and a deterministic `errors` array of `{path, code, message}` entries. Avoid echoing submitted values or Pydantic's raw `input` fields, particularly for secret-bearing mistakes. A malformed request may use HTTP 422; a well-formed request containing invalid YAML/schema can use HTTP 200 with `valid: false` for a stable validation-result contract. No endpoint in this design performs backup work.

## Unit-test specifications

Tests should call the parser/schema directly with isolated literals; source-resolution tests will use synthetic Compose mappings with no Docker daemon.

1. **Valid plans:** canonical YAML parses; strict scalar types and supported version work; multiple distinct file destinations work; round-trip normalized model output is stable.
2. **Invalid structure:** reject missing top-level fields, missing PostgreSQL fields, missing/empty `file_volumes`, unknown fields at every nesting level, wrong scalar types, unsupported plan versions, unsupported database methods, invalid service/database/env identifiers, malformed YAML, non-mapping YAML, and documents larger than 65,536 UTF-8 bytes.
3. **Missing sources:** in Compose resolver tests reject absent database service, non-PostgreSQL database service, unavailable configured database/credential reference, absent file service, and absent or ambiguous mount. Assert the error names the source field without exposing secret values.
4. **Duplicate destinations:** reject database/file collisions and file/file collisions, including exact normalized spelling. Do not silently overwrite or rename.
5. **Unsafe paths:** reject absolute POSIX destinations, Windows drive paths, UNC/network paths, backslash paths, `../` and embedded traversal, `.` and empty path segments, control/NUL characters, root container mount, and traversal in `mount_path`. Resolver tests reject bind mounts whose canonical host source escapes the registered project root, including symlink escapes.
6. **API non-execution:** valid and invalid requests return the documented scope and `execution_started: false`; use a fake executor that fails if called, or assert no executor dependency is wired. Verify errors do not include credential values.

## Security, reliability, and testability review

- **Security:** the plan has no arbitrary host path or command field; YAML uses safe loading with duplicate mapping-key rejection; unknown keys and methods fail closed; credentials are references. Later Compose resolution is a security boundary and must canonicalize paths, constrain Docker context/project identity, and avoid unsafe shell interpolation.
- **Reliability:** strict versioning allows future schema migrations; destinations are unique; supported methods are explicit. Source existence and compatibility cannot honestly be claimed before Compose-aware checks are implemented. The plan parser should produce stable, sanitized errors.
- **Testability:** schema parsing is pure with no Docker/network dependency. Compose resolution can be tested against fixtures. Backup execution stays outside validation so invalid inputs can be tested without side effects and validation cannot accidentally start work.
- **Current example limitation:** `plans/default.yaml` is structurally valid, but the current `sample-app` service in `compose.yaml` has no `/app/data` mount. A future Compose-aware validator must reject this source until the sample stack defines a real application file volume; schema validity must not be presented as source validity.
- **Residual design risks:** the Compose mount exactness/parent rule and eligibility of nonstandard mount types need a decision before source resolution. The credential reference currently names an environment variable and does not define a production secret provider. Parser edge cases still need executable tests.

## Next implementation task

Add focused parser/schema unit tests for the rules above. Then implement `POST /api/backup-plans/validate` as schema-only, sanitized, and demonstrably non-executing. Follow with a Compose-aware resolver in a separate task before any backup executor is introduced.
