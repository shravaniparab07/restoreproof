# RestoreProof

**Your backup says it's successful. We prove whether it actually works.**

RestoreProof is a recovery-assurance prototype for self-hosted applications. Its core principle is that an LLM may diagnose a failed recovery, but a deterministic verifier owns the pass/fail verdict.

## Current implementation status

This repository contains a deterministic local demonstration, a FastAPI API, a sample service, and a React dashboard. Controlled backup, isolated restore, and deterministic source comparison are implemented. Real Docker integration remains infrastructure-dependent.

The lifecycle audit, stage evidence index, setup and demo, limitations, and publication status are summarized in the [final challenge submission guide](docs/submission/final-guide.md) and [Codex Evidence Pack index](evidence/codex/README.md). The public repository is `shravaniparab07/restoreproof`; model identifiers were not recorded in the task evidence.

## Architecture

- `backend/app/verifier/ledger.py`: append-only transaction ledger and high-water mark.
- `backend/app/verifier/engine.py`: deterministic transaction, checksum, attachment and secret-availability checks.
- `backend/app/agent/planner.py`: constrained rule-based fallback repair suggestions.
- `backend/app/demo.py`: reproducible local failure demonstration.
- `backend/app/main.py`: FastAPI endpoints.
- `frontend/`: React/TypeScript recovery overview UI.
- `plans/default.yaml`: example versioned backup plan.

## Run the backend (judge demo)

Use Python 3.12 or newer. The no-Docker synthetic demos do not need a `.env` file or any environment variables. In PowerShell from the repository root:

```powershell
cd backend
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Leave that terminal running. In a second PowerShell terminal, from any directory, call the health endpoint and both deterministic demos:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/demo/recovery-verification
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/demo/recovery-loop
```

Expected health response is `status: ok`. The recovery-verification response has `complete_recovery.status: VERIFIED` and `missing_record_recovery.status: FAILED` with a `missing_record` discrepancy. The recovery-loop response has `before.status: FAILED`, a diagnosis and repair proposal, explicit synthetic approval, `after.status: VERIFIED`, and `real_backup_restore_executed: false`. For a browser interface to the API, open `http://127.0.0.1:8000/docs`.

The `frontend/` directory contains an existing React/TypeScript/Vite UI, but it is not needed for this demo. Its dependencies use `latest`, there is no checked-in lockfile, and a Node/npm setup was not verified here.

Real backup or restore requires separate Docker infrastructure, credentials and explicit enablement. These demo commands do not exercise those paths.

API endpoints:
- `GET /api/health`
- `POST /api/demo/run` with `{"fault":"missing_uploads"}`, `{"fault":"missing_record"}`, or `{"fault":"missing_secret"}`
- `POST /api/backup-plans/validate` with `{"yaml":"<backup plan YAML>","project_id":"restoreproof-demo"}`. `project_id` is optional and must match a server-registered context; without it, only schema validation runs. Compose resolution checks static declarations and returns a stable source inventory/coverage comparison; it never executes a backup. See [backup plan validation API](docs/api/backup-plan-validation.md).
- `POST /api/backup-runs` with plan YAML, registered `project_id`, and the exact `expected_inventory_hash` returned by validation. Execution is disabled by default. The demo context requires `RESTOREPROOF_ENABLE_DEMO_BACKUPS=1`, `POSTGRES_PASSWORD`, and `RESTOREPROOF_RESTIC_PASSWORD`; each run writes a manifest under `evidence/backup-runs/`.
- `POST /api/restore-runs` with `{"backup_run_id":"<completed backup run UUID>"}`. The server loads its own backup manifest, verifies its checksum and every artifact, and restores into isolated clean rooms. Successful file restores are retained under `evidence/restore-runs/`; temporary database containers and restore workers are removed.
- `POST /api/verification-runs` with a restore run ID and expected database records/file SHA-256 inventories. The verifier compares only against actual retained evidence; missing PostgreSQL record evidence is `UNVERIFIED`, never a pass.
- `POST /api/demo/recovery-verification` runs a reproducible synthetic complete restore and missing-database-record scenario. It returns a passing synthetic health check, a `VERIFIED` complete case, and a `FAILED` case with the exact missing record discrepancy. The verdicts come from deterministic Python comparisons.
- `POST /api/repair-proposals` diagnoses a saved failed/unverified report and stores a schema-validated proposal. `POST /api/repair-runs` requires an explicit `{ "decision": "approve", "approved_by": "..." }` or rejection; only approved, revalidated proposals can start backup → restore → verification. Unsupported causes and unavailable credentials are escalated without guessing secrets.
- `POST /api/demo/recovery-loop` demonstrates a missing record, evidence-backed diagnosis, `logical_dump` repair proposal, explicit synthetic operator approval, and a passing deterministic re-verification. It is labelled synthetic and does not claim that real infrastructure ran.

### Synthetic verification demo

After starting the backend, check the API and run the scenario:

```powershell
Invoke-RestMethod http://localhost:8000/api/health
Invoke-RestMethod -Method Post http://localhost:8000/api/demo/recovery-verification
Invoke-RestMethod -Method Post http://localhost:8000/api/demo/recovery-loop
```

The demos use temporary synthetic records and receipt files; they need no Docker daemon or production data. The repair loop’s approval is explicitly represented in its response. Real repair-run API requests require a separate approval request and only re-run Docker backup/restore when infrastructure, credentials and enabled project context permit.

## Run the frontend

```bash
cd frontend
npm install
npm run dev
```

Configure a development proxy from `/api` to `http://localhost:8000` in `vite.config.ts` before using the UI. The backend endpoint can also be exercised directly at `http://localhost:8000/docs`.

## Tests

```bash
cd backend
pip install -e ".[dev]"
pytest
ruff check app tests
```

Plan validation distinguishes Pydantic schema checks, read-only Compose declaration checks, source inventory coverage, and backup execution. `compose_declared` does not prove runtime availability. Backup runs require live, correctly labelled disposable resources; file volumes with running attachments are refused so the executor never stops or changes a source service. PostgreSQL raw data is never mounted into Restic. Restore runs use network-isolated disposable PostgreSQL containers and network-disabled Restic workers, never production containers. The deterministic verifier compares expected record IDs/payloads and file paths/SHA-256 values; LLMs do not issue verdicts. The demo plan covers MinIO `/data` and sample uploads `/app/data` as named volumes.

## Docker foundation

`compose.yaml` defines PostgreSQL, MinIO and the sample service with demo ownership labels and an explicit sample upload mount. The executor will not create or start these services and refuses unlabeled resources. Use only disposable local data.

## Codex attribution

The initial scaffold was generated in the ChatGPT working environment. It is not represented as Codex-authored. Add Codex task records to `DEVLOG.md` only after actual Codex sessions make and verify changes.
