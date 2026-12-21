"""Deterministic source-to-restore comparisons; no model or heuristic verdicts."""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
from typing import Any

from app.backup.executor import _canonical_hash


def _record_map(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("record_id"), (str, int)):
            raise ValueError("records_require_record_id")
        record_id = str(record["record_id"])
        if record_id in result:
            raise ValueError("duplicate_record_id")
        result[record_id] = record
    return result


def _different_fields(expected: Any, actual: Any, path: str = "$") -> list[str]:
    if isinstance(expected, dict) and isinstance(actual, dict):
        fields = sorted(set(expected) | set(actual))
        result = []
        for field in fields:
            child = f"{path}.{field}"
            if field not in expected or field not in actual:
                result.append(child)
            else:
                result.extend(_different_fields(expected[field], actual[field], child))
        return result
    if isinstance(expected, list) and isinstance(actual, list):
        result = []
        for index in range(max(len(expected), len(actual))):
            child = f"{path}[{index}]"
            if index >= len(expected) or index >= len(actual):
                result.append(child)
            else:
                result.extend(_different_fields(expected[index], actual[index], child))
        return result
    return [] if expected == actual else [path]


def verify_database_records(source_id: str, expected: list[dict[str, Any]],
                            actual: list[dict[str, Any]]) -> dict[str, Any]:
    expected_map, actual_map = _record_map(expected), _record_map(actual)
    expected_ids, actual_ids = set(expected_map), set(actual_map)
    missing = sorted(expected_ids - actual_ids)
    unexpected = sorted(actual_ids - expected_ids)
    mismatched = []
    for record_id in sorted(expected_ids & actual_ids):
        expected_payload = expected_map[record_id].get("payload")
        actual_payload = actual_map[record_id].get("payload")
        if expected_payload != actual_payload:
            expected_hash = _canonical_hash(expected_payload)
            actual_hash = _canonical_hash(actual_payload)
            mismatched.append({"record_id": record_id, "expected_sha256": expected_hash,
                               "actual_sha256": actual_hash,
                               "differing_fields": _different_fields(expected_payload, actual_payload)})
    discrepancies = ([{"type": "missing_record", "record_id": item} for item in missing]
                     + [{"type": "unexpected_record", "record_id": item} for item in unexpected]
                     + [{"type": "content_mismatch", **item} for item in mismatched])
    return {"source_id": source_id, "method": "pg_dump", "status": "VERIFIED" if not discrepancies else "FAILED",
            "expected_count": len(expected), "actual_count": len(actual), "discrepancies": discrepancies}


def _file_inventory(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if not root.is_dir():
        return result
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("restored_symlink_unsupported")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        result[relative] = digest.hexdigest()
    return result


def verify_files(source_id: str, expected: dict[str, str], restored_root: Path) -> dict[str, Any]:
    for relative, digest in expected.items():
        posix = PurePosixPath(relative)
        if (posix.is_absolute() or relative != posix.as_posix()
                or any(part in {"", ".", ".."} for part in relative.split("/")) or "\\" in relative
                or not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)):
            raise ValueError("expected_file_inventory_invalid")
    actual = _file_inventory(restored_root)
    expected_names, actual_names = set(expected), set(actual)
    discrepancies = ([{"type": "missing_file", "path": path} for path in sorted(expected_names - actual_names)]
                     + [{"type": "unexpected_file", "path": path} for path in sorted(actual_names - expected_names)]
                     + [{"type": "corrupted_file", "path": path, "expected_sha256": expected[path],
                         "actual_sha256": actual[path]} for path in sorted(expected_names & actual_names)
                        if expected[path] != actual[path]])
    return {"source_id": source_id, "method": "restic", "status": "VERIFIED" if not discrepancies else "FAILED",
            "expected_count": len(expected), "actual_count": len(actual), "discrepancies": discrepancies}


def verification_report(restore_run_id: str, sources: list[dict[str, Any]]) -> dict[str, Any]:
    statuses = {source.get("status") for source in sources}
    status = ("UNVERIFIED" if not sources else
              "FAILED" if "FAILED" in statuses else
              "UNVERIFIED" if "UNVERIFIED" in statuses else "VERIFIED")
    reasons = {reason for source in sources for reason in source.get("reasons", [])}
    reasons.update(discrepancy["type"] for source in sources
                   for discrepancy in source.get("discrepancies", []) if "type" in discrepancy)
    return {"verification_version": 1, "restore_run_id": restore_run_id,
            "status": status, "source_count": len(sources), "sources": sources,
            "reasons": sorted(reasons)}
