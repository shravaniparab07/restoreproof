"""Server-side verification over completed P7 restore evidence."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from app.backup.executor import _canonical_hash
from app.verifier.recovery import verification_report, verify_database_records, verify_files


def run_verification(restore_run_id: str,
                     expected_database_records: dict[str, list[dict[str, Any]]],
                     expected_file_sha256: dict[str, dict[str, str]],
                     evidence_root: Path | None = None) -> dict[str, Any]:
    root = evidence_root or Path(__file__).resolve().parents[3] / "evidence"
    restore_root = root / "restore-runs"
    output_root = root / "verification-runs"
    run_id = str(uuid.uuid4())
    run_dir = output_root / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    source_results: list[dict[str, Any]] = []
    try:
        parsed = str(uuid.UUID(restore_run_id))
        restore_dir = (restore_root / parsed).resolve(strict=True)
        if not restore_dir.is_relative_to(restore_root.resolve(strict=True)):
            raise ValueError("restore_path_unsafe")
        path = restore_dir / "restore-manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest_digest = manifest.get("restore_manifest_sha256")
        payload = {key: value for key, value in manifest.items() if key != "restore_manifest_sha256"}
        if (manifest.get("restore_manifest_version") != 1 or manifest.get("restore_run_id") != parsed
                or not isinstance(manifest_digest, str) or _canonical_hash(payload) != manifest_digest):
            raise ValueError("restore_evidence_invalid")
        records = manifest.get("sources")
        if not isinstance(records, list) or not records:
            raise ValueError("restore_evidence_incomplete")
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("source_id"), str):
                raise TypeError("restore_evidence_invalid")
            source_id, method = record["source_id"], record.get("method")
            if record.get("status") != "verified":
                source_results.append({"source_id": source_id, "method": method, "status": "UNVERIFIED",
                                       "expected_count": None, "actual_count": None, "discrepancies": [],
                                       "reasons": ["restore_not_verified"]})
                continue
            restored_to = record.get("restored_to")
            if not isinstance(restored_to, str):
                raise TypeError("restore_evidence_invalid")
            relative = PurePosixPath(restored_to)
            if relative.is_absolute() or any(part in {"", ".", ".."} for part in restored_to.split("/")):
                raise ValueError("restore_path_unsafe")
            target = (restore_dir / Path(*relative.parts)).resolve(strict=True)
            if not target.is_relative_to(restore_dir):
                raise ValueError("restore_path_unsafe")
            if method == "pg_dump":
                expected = expected_database_records.get(source_id)
                if expected is None:
                    source_results.append({"source_id": source_id, "method": method, "status": "UNVERIFIED",
                                           "expected_count": None, "actual_count": None, "discrepancies": [],
                                           "reasons": ["database_ground_truth_not_supplied"]})
                    continue
                actual_path = target / "database-records.json"
                if not actual_path.is_file():
                    source_results.append({"source_id": source_id, "method": method, "status": "UNVERIFIED",
                                           "expected_count": len(expected), "actual_count": None, "discrepancies": [],
                                           "reasons": ["restored_database_records_unavailable"]})
                    continue
                actual = json.loads(actual_path.read_text(encoding="utf-8"))
                source_results.append(verify_database_records(source_id, expected, actual))
            elif method == "restic":
                expected_files = expected_file_sha256.get(source_id)
                if expected_files is None:
                    source_results.append({"source_id": source_id, "method": method, "status": "UNVERIFIED",
                                           "expected_count": None, "actual_count": None, "discrepancies": [],
                                           "reasons": ["file_ground_truth_not_supplied"]})
                    continue
                source_results.append(verify_files(source_id, expected_files, target))
            else:
                source_results.append({"source_id": source_id, "method": method, "status": "UNVERIFIED",
                                       "expected_count": None, "actual_count": None, "discrepancies": [],
                                       "reasons": ["verification_method_unsupported"]})
        report = verification_report(parsed, source_results)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as error:
        reason = str(error) if str(error) in {
            "restore_path_unsafe", "restore_evidence_invalid", "restore_evidence_incomplete",
        } else "restore_evidence_unavailable"
        report = verification_report(restore_run_id, [{"source_id": "", "method": "unknown",
            "status": "UNVERIFIED", "expected_count": None, "actual_count": None,
            "discrepancies": [], "reasons": [reason]}])
    except Exception:  # noqa: BLE001 -- fail closed as UNVERIFIED without exposing internals
        report = verification_report(restore_run_id, [{"source_id": "", "method": "unknown",
            "status": "UNVERIFIED", "expected_count": None, "actual_count": None,
            "discrepancies": [], "reasons": ["verification_internal_error"]}])
    report["verification_run_id"] = run_id
    report["created_at_utc"] = datetime.now(UTC).isoformat()
    report["evidence_path"] = str((run_dir / "report.json").relative_to(root))
    report["report_sha256"] = _canonical_hash(report)
    temp = run_dir / "report.json.tmp"
    final = run_dir / "report.json"
    temp.write_text(json.dumps(report, sort_keys=True, indent=2), encoding="utf-8")
    temp.replace(final)
    return report
