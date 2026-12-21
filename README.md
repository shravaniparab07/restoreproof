# RestoreProof

**Your backup says it's successful. We prove whether it actually works.**

RestoreProof is a recovery-assurance prototype for self-hosted applications. Its core principle is that an LLM may diagnose a failed recovery, but a deterministic verifier owns the pass/fail verdict.

## Current implementation status

This repository contains a working deterministic local demonstration, a FastAPI API, a sample service, and a React dashboard. The local demo uses a SQLite commit ledger to exercise the verification logic without Docker. Docker/Restic/PostgreSQL backup execution and isolated restore orchestration are the next integration milestone; they are not yet represented as completed features.

## Architecture

- `backend/app/verifier/ledger.py`: append-only transaction ledger and high-water mark.
- `backend/app/verifier/engine.py`: deterministic transaction, checksum, attachment and secret-availability checks.
- `backend/app/agent/planner.py`: constrained rule-based fallback repair suggestions.
- `backend/app/demo.py`: reproducible local failure demonstration.
- `backend/app/main.py`: FastAPI endpoints.
- `frontend/`: React/TypeScript recovery overview UI.
- `plans/default.yaml`: example versioned backup plan.

## Run the backend

```bash
cd backend
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
uvicorn app.main:app --reload --port 8000
```

API endpoints:
- `GET /api/health`
- `POST /api/demo/run` with `{"fault":"missing_uploads"}`, `{"fault":"missing_record"}`, or `{"fault":"missing_secret"}`
- `POST /api/backup-plans/validate` with `{"yaml":"<backup plan YAML>","project_id":"restoreproof-demo"}`. `project_id` is optional and must match a server-registered context; without it, only schema validation runs. Compose resolution checks static declarations and returns a stable source inventory/coverage comparison; it never executes a backup. See [backup plan validation API](docs/api/backup-plan-validation.md).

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

Plan validation distinguishes Pydantic schema checks, read-only Compose declaration checks, source inventory coverage, and backup execution. A result with `source_resolution: "compose_declared"` confirms only that sources are declared in the selected Compose YAML; it does not prove runtime containers or volume contents exist. Backup execution remains unimplemented. The proposed executor contract is documented in [lifecycle stage 06](docs/lifecycle/06-backup-execution-design.md).

## Docker foundation

`compose.yaml` defines PostgreSQL, MinIO and the sample service. It is infrastructure scaffolding, not yet the completed recovery orchestrator. Use only disposable local data.

## Codex attribution

The initial scaffold was generated in the ChatGPT working environment. It is not represented as Codex-authored. Add Codex task records to `DEVLOG.md` only after actual Codex sessions make and verify changes.
