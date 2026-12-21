# RestoreProof — Final Challenge Submission Guide

## Problem and solution

Backup jobs can report success while restored data is incomplete or damaged. RestoreProof validates a typed backup plan, statically resolves Compose sources, executes guarded backups and isolated restores where Docker is available, then deterministically compares restored records/files with supplied ground truth. A deterministic, approval-gated rule proposes a narrow plan repair. An LLM does not decide verification status.

## Architecture

- **Plan and source inventory:** Pydantic schema, safe YAML parser, Compose inspector, immutable IDs and coverage hash (`backend/app/plans/`).
- **Backup and restore:** Docker SDK helpers and run manifests (`backend/app/backup/`). PostgreSQL uses `pg_dump`; named-volume data uses Restic. Restore targets are isolated and disposable.
- **Verification:** deterministic record and file comparisons (`backend/app/verifier/`). Reports are machine-readable and use `VERIFIED`, `FAILED`, or `UNVERIFIED`.
- **Repair workflow:** evidence-based deterministic diagnosis, validated proposal, explicit approval, and conditional backup/restore/reverification (`backend/app/agent/recovery_loop.py`).
- **API and synthetic demos:** FastAPI (`backend/app/main.py`, `backend/app/demo.py`).

## Key features

- Strict plan validation and Compose-aware static source inventory.
- Coverage and safety gates before execution; no raw PostgreSQL data-directory backup.
- Manifest/artifact integrity checks and isolated clean-room restore workers.
- Exact missing/unexpected/mismatched database and file discrepancies.
- Explicit approval before any repair proposal is applied.
- Synthetic recovery and repair-loop demos that run without Docker.

## Setup

Requires Python 3.12 or newer for the documented project setup, plus the backend development dependencies:

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
uvicorn app.main:app --reload --port 8000
```

Real backup/restore additionally requires the Docker Python SDK, a local Docker daemon, the pinned worker images preloaded, an explicitly enabled registered project, and server-side credentials. Plan validation and synthetic demos do not require Docker.

## Demo

With the backend running:

```powershell
Invoke-RestMethod http://localhost:8000/api/health
Invoke-RestMethod -Method Post http://localhost:8000/api/demo/recovery-verification
Invoke-RestMethod -Method Post http://localhost:8000/api/demo/recovery-loop
```

The recovery-loop response shows `health_check.status: ok`, a `before.status: FAILED` missing-record discrepancy, a diagnosis naming the source/cause, a pending `logical_dump` repair proposal, explicit synthetic approval, and `after.status: VERIFIED`. It also sets `real_backup_restore_executed: false`.

## Test results

Latest local full run (2026-12-21):

```text
python -m pytest -q -rs
SKIPPED [1] tests\test_backup_integration.py:29: Docker integration skipped: Docker SDK is unavailable
118 passed, 1 skipped in 3.13s

ruff check app tests
All checks passed!
```

The skip is Docker-dependent integration coverage; no real Docker recovery was executed. The backend health and synthetic repair-loop HTTP endpoints were smoke-tested successfully in the previous P9 audit (HTTP 200).

## Eight lifecycle stages

| Stage | Assessment | Evidence |
| --- | --- | --- |
| Understand | Completed as a repository assessment | `docs/lifecycle/01-understand.md`; `evidence/codex/UNDERSTAND-01.md` |
| Design | Completed for typed plans and execution design | `docs/lifecycle/02-design.md`, `docs/lifecycle/06-backup-execution-design.md`; `evidence/codex/DESIGN-01.md`, `INVENTORY-01.md` |
| Implement | Strong implementation evidence for validation, inventory, guarded backup/restore, verifier and approval-gated deterministic repair | `docs/lifecycle/03-implement.md` through `docs/lifecycle/07-restore-execution.md`; implementation evidence below |
| Test | Unit/API suite passes; Docker integration is skipped because SDK/daemon are unavailable | Current final pytest/Ruff run; `evidence/codex/IMPLEMENT-01.md`, `evidence/codex/COMPOSE-01.md`, `evidence/codex/INVENTORY-01.md`, `evidence/codex/BACKUP-01.md`, `evidence/codex/RESTORE-01.md`, `evidence/codex/VERIFY-01.md`, `evidence/codex/REPAIR-01.md` |
| Evaluate | Partially covered by documented safety review, limitations and synthetic discrepancy tests; no independent security review, performance benchmark, or real recovery evaluation | `docs/lifecycle/01-understand.md`, `06-backup-execution-design.md`, `07-restore-execution.md`; P6–P9 evidence |
| Deploy | Not implemented or performed; no deployment target/configuration or release evidence | No deployment evidence exists |
| Monitor | Not implemented; `/api/health` is a simple health response, not telemetry, alerting, or ongoing monitoring | No monitoring evidence exists |
| Automate | Partially covered by deterministic, explicit-approval repair flow and synthetic demo; real infrastructure chain is unverified | `evidence/codex/REPAIR-01.md`; P9 tests and demo |

## Known limitations

- Docker is unavailable in this environment: Docker SDK is missing and the Docker CLI is not installed. Real backup, restore and approved repair execution are not demonstrated.
- P7 proves PostgreSQL restore command/database readiness but does not retain application rows. P8 therefore returns `UNVERIFIED` for real PostgreSQL row comparison until an application-specific evidence adapter supplies `database-records.json`.
- Expected ground truth is supplied by the caller; its authenticity is not independently established here.
- Repair diagnosis is deterministic and narrow. It proposes `logical_dump` only for an unsupported database method; other cases escalate.
- No deployment, continuous monitoring, signed manifests, or LLM-based agent is implemented.

## Lifecycle evidence index

- Understand: `docs/lifecycle/01-understand.md`, `evidence/codex/UNDERSTAND-01.md`
- Design: `docs/lifecycle/02-design.md`, `evidence/codex/DESIGN-01.md`
- Implement and Compose resolution: `docs/lifecycle/03-implement.md`, `docs/lifecycle/04-compose-resolution.md`, `evidence/codex/IMPLEMENT-01.md`, `evidence/codex/COMPOSE-01.md`
- Inventory and backup design/implementation: `docs/lifecycle/05-source-inventory.md`, `docs/lifecycle/06-backup-execution-design.md`, `evidence/codex/INVENTORY-01.md`, `evidence/codex/BACKUP-01.md`
- Restore: `docs/lifecycle/07-restore-execution.md`, `evidence/codex/RESTORE-01.md`
- Verification: `evidence/codex/VERIFY-01.md`
- Deterministic repair loop: `evidence/codex/REPAIR-01.md`
- Task history and exact prior test/commit records: `DEVLOG.md`

## Publication status

The local `origin` is `https://github.com/shravaniparab07/restoreproof.git`, and `master` tracks `origin/master` at `93143a459ee0bc9d54055123e8b37355c7abf6b5a`. GitHub repository metadata reports the repository as public, and the same commit was fetched through the GitHub connector. Repository publication is confirmed. Challenge submission or acceptance is not confirmed by publication alone.
