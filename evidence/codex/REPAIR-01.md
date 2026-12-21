# Codex Evidence: P9-T1 Evidence-Driven Recovery Loop

## Work performed

- Added deterministic diagnosis rules that identify the affected source, missing record IDs/counts, and a likely cause from saved verification discrepancies.
- Added one allow-listed plan repair: when a missing PostgreSQL record is reported and the current plan method is unsupported, propose changing only `database.method` to `logical_dump`. The resulting plan must pass the existing Pydantic schema and, for persisted proposals, registered Compose resolution and complete source coverage.
- Added persisted repair proposals with checksums and separate `/api/repair-runs` approval input. Missing approval, rejection, reused proposal, tampering, or revalidation failure does not apply changes. No missing secret is inferred.
- On explicit approval, the real path revalidates then invokes backup, restore, and deterministic verification in order when enabled infrastructure and credentials permit. It records step evidence and leaves the final verifier status authoritative. If backup cannot run, the response records the failure code and escalates credential/infra gates without claiming a repair succeeded.
- Added `/api/demo/recovery-loop`: healthy synthetic setup, initial missing record, diagnosis, pending plan change to `logical_dump`, explicit synthetic approval, and deterministic `VERIFIED` recheck. The response explicitly says no real backup/restore ran.
- Added tests for diagnosis/evidence, safe proposal, already-correct plan escalation, approval/rejection, proposal tampering, incomplete evidence, persisted rejection, and final synthetic verification.

## Actual verification

From `backend`:

```text
python -m pytest -q -rs
.......s................................................................ [ 60%]
...............................................                          [100%]
=========================== short test summary info ============================
SKIPPED [1] tests\\test_backup_integration.py:29: Docker integration skipped: Docker SDK is unavailable
118 passed, 1 skipped in 3.09s

ruff check app tests
All checks passed!

git diff --check
(no output; exit code 0)
```

Docker Python SDK is unavailable and the Docker CLI is not installed. The synthetic demo ran in tests; no real backup, restore, or repair loop ran.

## Remaining limitations

The diagnosis policy is deterministic and intentionally narrow. It only proposes a method change when the current PostgreSQL plan is not already using `logical_dump`; otherwise it escalates rather than guessing a repair. P7 does not retain PostgreSQL application rows, so a real successful backup/restore still cannot reach P8 `VERIFIED` without an application-specific row evidence adapter. This environment cannot exercise the real approved backup/restore/verify chain. No LLM dependency or agent repair loop was added.

## Changed files

`backend/app/agent/recovery_loop.py`, `backend/app/main.py`, `backend/tests/test_recovery_loop.py`, `README.md`, `DEVLOG.md`, and this evidence record.


Implementation commit: 2edad571efa5934f86821f7444abb805f00191bb (Codex-Task: P9-T1).
