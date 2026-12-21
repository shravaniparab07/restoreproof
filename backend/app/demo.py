"""Run a deterministic local demonstration without Docker."""
from __future__ import annotations

import hashlib
import json
import tempfile
import uuid
from pathlib import Path

from app.agent.planner import propose_repairs
from app.verifier.engine import verify_restore
from app.verifier.ledger import CommitLedger
from app.verifier.recovery import verify_database_records, verify_files, verification_report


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


def run_recovery_verification_demo() -> dict:
    """Reproducible synthetic success and missing-record proof without Docker."""
    with tempfile.TemporaryDirectory(prefix="restoreproof-verify-") as temp_dir:
        root = Path(temp_dir)
        source_id = "src_" + "1" * 24
        file_source_id = "src_" + "2" * 24
        expected_records = [
            {"record_id": str(index), "payload": {"order_id": index, "amount_cents": index * 100}}
            for index in range(1, 4)
        ]
        expected_files: dict[str, str] = {}
        restored = root / "restored" / file_source_id / "uploads"
        restored.mkdir(parents=True)
        for name, content in (("receipt-1.txt", b"receipt one"), ("receipt-2.txt", b"receipt two")):
            (restored / name).write_bytes(content)
            expected_files[f"uploads/{name}"] = hashlib.sha256(content).hexdigest()
        complete_sources = [verify_database_records(source_id, expected_records, expected_records),
                            verify_files(file_source_id, expected_files, root / "restored" / file_source_id)]
        missing_records = expected_records[:-1]
        missing_sources = [verify_database_records(source_id, expected_records, missing_records),
                           verify_files(file_source_id, expected_files, root / "restored" / file_source_id)]
        return {
            "demo": "synthetic_deterministic_recovery_verification",
            "health_check": {"status": "ok"},
            "complete_recovery": verification_report(str(uuid.uuid4()), complete_sources),
            "missing_record_recovery": verification_report(str(uuid.uuid4()), missing_sources),
            "note": "Synthetic records and files; no Docker or production data was used.",
        }


if __name__ == "__main__":
    print(json.dumps(run_demo(), indent=2))
