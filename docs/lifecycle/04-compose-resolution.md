# RestoreProof lifecycle 04: Compose-aware source resolution

**Task:** P4-T1 — Compose-Aware Source Resolution
**Verification:** `backend` `python -m pytest -q` — 73 passed in 5.58s; `ruff check app tests` — All checks passed.

## Scope

Extend P3-T1's backup-plan validation with a read-only check against a server-registered Compose project. This stage reads YAML only. It does not invoke Docker or Compose, interpolate environment variables, inspect runtime containers or volumes, read volume contents, start services, or perform backups.

## Project selection and filesystem boundary

The request may provide `project_id`, never a filesystem path. `backend/app/plans/compose_inspector.py` owns the server-side registry; its initial `restoreproof-demo` entry points to the repository Compose file. A deployment must add approved contexts on the server. Unknown IDs fail with `project_not_registered`.

Before reading the registered Compose file, the resolver canonicalizes the registered root and file path and requires the resolved file to remain under that root. It reads only that one registered YAML file. It never resolves or opens bind sources from the Compose document. Finding messages and public inventories omit host paths and environment values.

## Safe Compose inventory

The inspector shares the plan parser's SafeLoader-derived duplicate-key rejecting loader. It limits Compose input to 1 MiB and requires a mapping with a non-empty `services` mapping. It inventories service names, declared top-level named volumes, and service mount destinations. It does not perform Compose interpolation, merge `extends` services, load `.env`/`env_file`, or follow includes.

Short and long mount syntax are parsed into a source kind and normalized container destination. File backup sources currently accept only Compose-managed local named volumes. Bind mounts, anonymous volumes, tmpfs, external volumes, custom volume names, non-local drivers, and driver options are rejected. In particular, local driver options that can bind host paths cannot be marked as safe named-volume sources.

PostgreSQL resolution requires the named service to be present with a static `postgres` image reference and an explicit literal `POSTGRES_DB` matching the plan. Image/database interpolation and an absent database declaration are unresolved and fail closed. Other environment values, including passwords, are not read into results or returned.

## API response semantics

The endpoint retains schema-only behavior when `project_id` is omitted. It reports `schema_validation`, `compose_source_resolution`, and `backup_execution` separately. With a registered project, Compose status `declared` means the required sources match declarations in the static Compose YAML. It is not runtime source availability or evidence of data. `backup_execution` is always `not_started`.

Compose findings have stable codes and field locations, including missing services/mounts, duplicate plan source references, ambiguous mount destinations, unsupported mount source types, undeclared/external volumes, unsupported volume drivers, PostgreSQL image/database mismatch, invalid Compose shape, malformed YAML, and duplicate YAML keys.

## Test coverage

`backend/tests/test_compose_inspector.py` and `backend/tests/test_plan_api.py` use temporary registered projects and synthetic Compose text. They cover valid PostgreSQL and named-volume references, inventory output, missing service/mount, duplicate source references to one mount or named volume, duplicate mount destinations, malformed/duplicate Compose YAML, bind/tmpfs/external/driver-option rejection, unsupported PostgreSQL images, unresolved environment interpolation, project-root containment, secret non-disclosure, unknown project IDs, and the case where a schema-valid plan fails Compose resolution.

## Residual limitations and next milestone

- Only static Compose declarations are checked. Named Docker volumes may not exist at runtime, may be empty, or may have unexpected data; no runtime inspection is performed.
- Only direct service declarations and local named volumes are accepted. Compose `extends`, `include`, profiles, environment interpolation, env files, bind mounts, external volumes, and non-local drivers are not resolved.
- The project registry is an in-code server-controlled mapping with one demo project. There is no user-configurable registration API.
- The current sample Compose service has no `/app/data` mount, so the example plan's file source fails against `restoreproof-demo`, as intended.

P5-T1 adds the immutable declaration-scoped source inventory and coverage comparison described in `05-source-inventory.md`. Controlled backup execution remains a separate milestone.
