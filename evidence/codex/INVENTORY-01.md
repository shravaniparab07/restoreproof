# Codex evidence record: INVENTORY-01

- **Task:** P5-T1 — Verified Source Inventory and Backup Execution Design.
- **Date:** 2026-12-21.
- **Agent:** Codex (this session).
- **Files changed:** `backend/app/plans/inventory.py`; `backend/app/plans/compose_inspector.py`; `backend/app/main.py`; `backend/tests/test_source_inventory.py`; `backend/tests/test_plan_api.py`; `docs/lifecycle/05-source-inventory.md`; `docs/lifecycle/06-backup-execution-design.md`; `docs/lifecycle/04-compose-resolution.md`; `docs/api/backup-plan-validation.md`; `README.md`; `DEVLOG.md`; `evidence/codex/INVENTORY-01.md`.
- **Tests:** From `backend/`, `python -m pytest -q` → `80 passed in 2.92s`.
- **Lint:** From `backend/`, `ruff check app tests` → `All checks passed!`.
- **Design:** Added immutable declaration-scoped inventory models, stable source IDs, `pg_dump`/Restic mappings, coverage comparison, deterministic SHA-256 hash, and a backup executor design.
- **Safety:** Inventory generation does not call Docker/subprocess or access host filesystem paths. Compose declaration inspection does not inspect runtime volume availability. No backup executor or real backup ran.
- **Git:** `fe3cf492c9ddc5d6dc520a94d8d8a2c1cb253ed7` (`feat(plans): add deterministic source inventory`; trailer `Codex-Task: P5-T1`).
