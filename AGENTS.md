# RestoreProof — Engineering Instructions

## Product invariant
The LLM may diagnose failures and propose plan changes. Only the deterministic verifier may issue a PASS/FAIL verdict.

Current implementation note: the repair policy is deterministic and requires explicit approval. No LLM integration, deployment automation, or operational monitoring is implemented. Docker backup/restore behavior has not been runtime-proven in this workspace.

## Safety
- Never modify a production stack or its volumes.
- Restore only into disposable, isolated environments.
- Never log secret values; log presence/absence only.
- No unrestricted shell access for an LLM. Use typed, allow-listed operations.
- Validate every backup-plan change before execution.
- Never report success without real verification evidence.

## Engineering
- Python 3.12+, type hints, pytest, Ruff.
- TypeScript strict mode, React, Vite.
- Small modules, deterministic tests, meaningful errors.
- Keep generated evidence under `evidence/`; do not commit secrets or real backup data.
- Document commands and limitations honestly.

## Codex tasks
For Codex-assisted work, record task ID, actual files changed, tests run, and commit hash in `DEVLOG.md`. Never attribute work to Codex unless it was actually performed by Codex.
Record a model identifier only when session metadata provides it; do not infer or backfill model usage from commit authorship.
