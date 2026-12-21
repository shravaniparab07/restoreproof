# RestoreProof lifecycle 01: Understand

**Assessment date:** 2026-12-21  
**Scope:** Source and repository inspection only. No tests or services were run for this assessment.

## 1. Problem the project solves

A successful backup job, a valid archive, or a running container does not show that an application can recover its committed state. RestoreProof aims to restore a Docker Compose application into a disposable isolated environment and compare the recovered state with independent ground truth. It should produce a deterministic pass/fail report and evidence, while allowing an agent to diagnose failures and propose bounded plan changes without letting that agent decide the verdict.

The current repository demonstrates only a local subset of that goal. It does not yet take a Compose application through backup, isolated restore, and verification.

## 2. Existing implementation and what works by inspection

- `backend/app/verifier/ledger.py` stores JSON payloads and checksums in SQLite, assigns transaction IDs, reports a maximum ID, and reads entries up to a requested ID. The schema and API do not enforce append-only behavior.
- `backend/app/verifier/engine.py` compares restored transaction IDs with ledger entries through a supplied high-water mark, checks canonical payload hashes, checks attachment presence and SHA-256, and checks a boolean indicating secret availability. The report verdict is computed from those checks, not from an LLM.
- `backend/app/demo.py` constructs five synthetic transactions and files in a temporary directory, injects one of three seeded faults, invokes the verifier, and passes failed check names to a constrained rule-based suggestion function.
- `backend/app/main.py` exposes health and demo endpoints and rejects unsupported demo fault names.
- `backend/tests/test_verifier.py` contains three unit tests for a complete fixture, a missing attachment, and an unavailable secret. Existing source and test files show intended behavior; they are not execution evidence for this assessment.
- `frontend/` contains a React dashboard that can call the demo endpoint through the Vite `/api` proxy, display its report and proposed repairs, and show a local-demo disclaimer. Sidebar destinations are visual only.
- `plans/default.yaml` is an example plan. No code loads, validates, versions, or executes it.
- `compose.yaml` declares PostgreSQL, MinIO, and a sample FastAPI service with named persistent volumes. `sample_app` has health and root endpoints. These files are scaffolding; there is no backup or restore integration in the application code.

## 3. Incomplete, mocked, or unimplemented functionality

- No Docker Compose discovery or application-state inventory exists.
- No backup creation, scheduling, retention, encryption, or backup artifact integrity check exists. Restic is not configured or invoked.
- PostgreSQL and MinIO in Compose are not used by the demo, ledger, sample service, or verifier. The sample service has no database or file-backed business state.
- No isolated restore environment is created or cleaned up. The demo uses temporary local SQLite and files, not a real backup artifact or container restore.
- No API endpoint accepts a plan or executes a recovery. There is no plan parser/schema validation, version history, execution record, or real agent/LLM integration. `propose_repairs` is a small deterministic rule table and does not apply changes.
- `secret_available` is a caller-provided boolean. There is no secret manager integration or proof that a recovered application can decrypt data.
- Evidence is returned as an API response only. There is no durable, signed, tamper-evident, or downloadable report/artifact bundle.
- The UI's engine-ready and local-environment labels are static; it presents only a seeded demo result. No browser tests are present in the repository listing.
- `Makefile`'s `lint` target compiles Python and runs TypeScript typechecking; it does not run Ruff despite Ruff being a declared development dependency.

## 4. Architecture and technical risks

- **Ground truth trust and independence:** the demo creates both ledger and restored state in the same process. A production verifier needs a clearly protected reference captured independently of the backup under test. Otherwise a common-mode error or tampering can make a bad restore appear correct.
- **Ledger semantics:** SQLite rows can be updated/deleted, high-water marks are supplied by the caller, and the verifier does not authenticate the ledger. The check's expected text says IDs `1..N`, although implementation compares against actual ledger rows up to N; gaps can be silently absent from both sides.
- **Input robustness:** malformed records can raise exceptions (`int`, indexing, or missing payload) instead of yielding a structured failed verification. Duplicate IDs are noted but the last duplicate overwrites the record used for checksum checking. Attachment names are joined directly to the restore directory, with no path containment validation.
- **Scope of checks:** transaction IDs and payload checksums do not validate application invariants, database constraints, relationships, or successful application startup/workflows. Secret presence does not establish decryptability. Only attachments listed by ledger rows are checked.
- **Operational isolation:** Compose exposes PostgreSQL and MinIO ports and persists named volumes. A future orchestrator must avoid production contexts, explicitly target disposable resources, isolate credentials/networks, and reliably clean up on failure.
- **Plan and repair safety:** the YAML example is not wired to schema validation or execution. A future autonomous path must validate typed allow-listed operations and constrain modifications to disposable recovery resources before any execution.
- **Evidence and reproducibility:** the repo has no report schema, run IDs, artifact provenance, durable evidence store, or demonstrated reproducible end-to-end recovery. The evidence directory currently has only `.gitkeep` and is ignored except for that placeholder.
- **Operational readiness:** Compose uses `minio/minio:latest` and local-development fallback passwords. These are not appropriate as production deployment guarantees. No dependency lockfiles or end-to-end container tests are present.
- **Workspace provenance:** the inspected project directory has no `.git` metadata, so a current commit hash or clean/dirty status cannot be established here.

## 5. Tests and evidence required

The next implementation and later integration work should supply evidence for each boundary rather than infer recovery from health checks.

1. **Verifier unit coverage:** passing state; missing, extra, duplicate and gapped transaction IDs; incorrect payload; missing/corrupted attachment; absent key; empty ledger; invalid inputs; path traversal names; and deterministic report serialization. Assert that failures produce a failed report or documented typed error, never an accidental pass.
2. **Ledger integrity tests:** concurrent appends, transaction consistency, high-water snapshot behavior, tamper/delete detection, and documented retention/backup of the ground-truth ledger.
3. **Plan tests:** valid/invalid YAML, unknown fields and services, path containment, secret references, and rejection of unsafe operations before execution.
4. **API tests:** health, each supported demo fault, unsupported fault, malformed request, and stable response schema. These should use an isolated test client and temporary state.
5. **Compose integration evidence:** start only a disposable sample stack; create known database rows and files; make a real backup; destroy/recreate the disposable targets; restore from that artifact; verify expected state; inject missing/corrupt state and show deterministic failure; record cleanup and ensure production resources are untouched.
6. **Application-level recovery evidence:** run database constraints and representative read/write workflows against restored services, and verify secret-dependent decrypt/read behavior when supported. Record service versions, plan version, artifact digests, snapshot/high-water metadata, check results, and logs scrubbed of secret values.
7. **Frontend evidence:** typecheck/build and an API-backed browser flow showing an actual report, loading/error behavior, and accurate local-vs-real integration status. The current project has no frontend test script target backed by an evident test file.
8. **Evidence integrity:** persist a machine-readable report plus provenance and hashes; test that evidence clearly distinguishes a demo from a real recovery run and cannot claim PASS when required checks or artifacts are absent.

These are required future proofs, not results obtained in this assessment. The repository includes three verifier tests, but they were not run during this task.

## 6. Recommended next implementation task

Implement and test a **typed, validated backup-plan loader with a dry-run validation endpoint** for `plans/default.yaml`. Define a strict schema for version, database service/method, file paths, and secret references; reject unknown fields, unsupported methods/services, and paths that escape the declared application workspace; return structured validation errors. Keep the endpoint non-executing. This closes the gap between the example plan and the safety invariant that every plan change is validated before execution, while establishing the input contract the later Compose backup/restore orchestrator will need.

Do not claim a real backup or restore until a disposable end-to-end Compose recovery produces durable verification evidence.
