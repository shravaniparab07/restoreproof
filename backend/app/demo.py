"""Run a deterministic local demonstration without Docker."""
from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path

from app.agent.planner import propose_repairs
from app.verifier.engine import verify_restore
from app.verifier.ledger import CommitLedger


def run_demo(fault: str = "missing_uploads") -> dict:
    with tempfile.TemporaryDirectory(prefix="restoreproof-") as tmp:
        root = Path(tmp)
        uploads = root / "uploads"
        uploads.mkdir()
        ledger = CommitLedger(root / "ledger.sqlite")
        records = []
        for i in range(1, 6):
            payload = {"order_id": i, "amount_cents": i * 1250, "customer": f"customer-{i}"}
            name = f"receipt-{i}.txt"
            content = f"receipt for order {i}".encode()
            digest = hashlib.sha256(content).hexdigest()
            entry = ledger.append(payload, name, digest)
            records.append({"tx_id": entry.tx_id, "payload": payload})
            if not (fault == "missing_uploads" and i == 4):
                (uploads / name).write_bytes(content)
        high_water = ledger.high_water_mark()
        restored_records = records[:-1] if fault == "missing_record" else records
        report = verify_restore(ledger, restored_records, uploads, high_water,
                                secret_available=fault != "missing_secret")
        failed = [check.name for check in report.checks if not check.passed]
        plan = {"database_method": "filesystem_copy", "file_paths": ["./config"]}
        repairs = propose_repairs(failed, plan)
        return {"fault": fault, "initial_report": report.as_dict(),
                "proposed_repairs": [r.__dict__ for r in repairs],
                "note": "Local verifier demonstration; Docker backup/restore integration is not yet implemented."}


if __name__ == "__main__":
    print(json.dumps(run_demo(), indent=2))
