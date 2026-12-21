# Codex Evidence: P8-T1 Deterministic Recovery Verification

## Work performed

- Added deterministic database record comparison with exact missing/unexpected record IDs and content mismatch field paths plus expected/actual SHA-256. Raw record payloads are not included in discrepancy output.
- Added deterministic file inventory comparison by safe relative path and SHA-256, reporting missing, unexpected, and corrupted files.
- Added machine-readable `VERIFIED`, `FAILED`, and `UNVERIFIED` report outcomes with per-source expected/actual counts and discrepancy detail.
- Added `POST /api/verification-runs`. It consumes the P7 restore run manifest from the fixed server evidence directory, validates its checksum/identity, and compares caller-supplied ground truth with retained restored evidence. The API never uses an LLM for verdicts.
- Added `POST /api/demo/recovery-verification`: a passing synthetic health check, complete synthetic DB/file verification, and a second case with one DB record missing. The missing ID is deterministically reported.
- Added tests for complete recovery, missing and modified database records, missing attachment, corrupted file, incomplete evidence, API behavior, and reproducible demo.

## Actual verification

From `backend`:

```text
python -m pytest -q -rs
.......s................................................................ [ 65%]
......................................                                   [100%]
=========================== short test summary info ============================
SKIPPED [1] tests\\test_backup_integration.py:29: Docker integration skipped: Docker SDK is unavailable
109 passed, 1 skipped in 3.05s

ruff check app tests
All checks passed!

git diff --check
(no output; exit code 0)
```

Docker availability: Docker Python SDK is unavailable (`find_spec('docker')` returned `False`) and `docker --version` reported that the command is not installed. No real Docker restore or database-row verification was run.

## Limitations

P7 PostgreSQL restore evidence proves command success and database readiness only; it does not retain application rows. Therefore `/api/verification-runs` returns `UNVERIFIED` for those PostgreSQL sources until a deterministic application-specific adapter provides `database-records.json`. The verifier compares expected ground truth supplied by the caller, so authenticity of that baseline is outside this task. P7 Restic output is retained and can be file-compared when a file ground-truth hash inventory is supplied. The synthetic demo uses only temporary generated records and files.

## Files changed

`backend/app/verifier/recovery.py`, `backend/app/verifier/recovery_run.py`, `backend/app/demo.py`, `backend/app/main.py`, `backend/tests/test_recovery_verifier.py`, `README.md`, `docs/api/backup-plan-validation.md`, `DEVLOG.md`, and this evidence record.


Implementation commit: 1d4e18366d25ff85d067ff946033de1a9e25020c (Codex-Task: P8-T1).
