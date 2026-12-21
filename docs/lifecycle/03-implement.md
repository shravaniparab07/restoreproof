# RestoreProof lifecycle 03: Implement

**Task:** P3-T1 — Backup Plan Validation
**Date:** 2026-12-21

## Delivered

- Added comprehensive schema/parser tests for valid YAML, malformed/duplicate YAML keys, invalid versions and methods, missing/unknown fields, duplicate destinations, unsafe artifact and container paths, unsupported input size, and non-mapping documents.
- Added `POST /api/backup-plans/validate`, reusing `parse_backup_plan_yaml` and the existing Pydantic models. The endpoint returns sanitized structured field errors and always reports `execution_started: false`.
- Responses explicitly report `validation_scope: schema_only` and `source_resolution: not_performed`. A structurally valid service name is not evidence that a Compose service, database, or volume exists.
- Added endpoint tests for valid schema, non-existent but syntactically valid source identifiers, malformed and duplicate YAML, unsafe paths, duplicate destinations, and secret-value non-disclosure in plan and request-shape errors.
- Documented the endpoint in `docs/api/backup-plan-validation.md` and linked it from README.

## Safety and boundary

The endpoint does not import or call Docker, inspect Compose files, read credentials or source data, start services, create backup artifacts, or invoke shell commands. It performs only safe YAML parsing and Pydantic validation. Compose-aware source resolution is not implemented.

## Verification

Commands run from `backend/`:

- `python -m pytest -q` — **52 passed**.
- `ruff check app tests` — **All checks passed!**

Detailed output is recorded in `evidence/codex/IMPLEMENT-01.md`.

## Known limitations

- `valid: true` means schema-valid only; source existence and PostgreSQL compatibility remain unknown.
- The example plan's `/app/data` mount does not exist in the current Compose scaffold.
- Validation errors are sanitized, but request-body schema errors are FastAPI HTTP 422 responses and do not use the normal validation-result envelope.
- No backup execution, Compose source probing, secret resolution, or durable validation evidence is provided by this endpoint.

## Next task

Implement Compose-aware source resolution against a server-selected project context, with fixture-driven tests for missing services, PostgreSQL compatibility, mount matching, and safe bind-volume boundaries. Keep it separate from backup execution.
