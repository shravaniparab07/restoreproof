"""Deterministic restore verifier. It never asks an LLM for a verdict."""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .ledger import CommitLedger, canonical_checksum


@dataclass
class Check:
    name: str
    passed: bool
    expected: str
    actual: str
    detail: str


@dataclass
class VerificationReport:
    passed: bool
    high_water_mark: int
    checks: list[Check]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_restore(ledger: CommitLedger, restored_records: list[dict[str, Any]],
                   restored_uploads: Path, high_water_mark: int,
                   secret_available: bool = True) -> VerificationReport:
    expected = ledger.entries(high_water_mark)
    expected_by_id = {entry.tx_id: entry for entry in expected}
    actual_by_id: dict[int, dict[str, Any]] = {}
    duplicates: list[int] = []
    for record in restored_records:
        tx_id = int(record["tx_id"])
        if tx_id in actual_by_id:
            duplicates.append(tx_id)
        actual_by_id[tx_id] = record

    missing = sorted(set(expected_by_id) - set(actual_by_id))
    unexpected = sorted(set(actual_by_id) - set(expected_by_id))
    checks: list[Check] = [Check(
        "ledger_completeness", not missing and not unexpected and not duplicates,
        f"exact transaction IDs 1..{high_water_mark}",
        f"missing={missing}; unexpected={unexpected}; duplicates={sorted(duplicates)}",
        "Restored transaction IDs must exactly match the ledger through the snapshot high-water mark.",
    )]

    bad_checksums = []
    for tx_id, entry in expected_by_id.items():
        record = actual_by_id.get(tx_id)
        if record is not None and canonical_checksum(record["payload"]) != entry.checksum:
            bad_checksums.append(tx_id)
    checks.append(Check("record_checksums", not bad_checksums, "all checksums match",
                        f"mismatched={bad_checksums}", "Each restored payload is compared with the ledger checksum."))

    missing_files: list[str] = []
    bad_files: list[str] = []
    for entry in expected:
        if not entry.attachment_name:
            continue
        path = restored_uploads / entry.attachment_name
        if not path.is_file():
            missing_files.append(entry.attachment_name)
        elif entry.attachment_sha256 and sha256_file(path) != entry.attachment_sha256:
            bad_files.append(entry.attachment_name)
    checks.append(Check("attachment_integrity", not missing_files and not bad_files,
                        "all expected attachments present with matching hashes",
                        f"missing={missing_files}; mismatched={bad_files}",
                        "Attachment presence and SHA-256 are checked independently."))

    checks.append(Check("encryption_dependency", secret_available, "required key available",
                        "available" if secret_available else "missing",
                        "Only key availability is checked; secret values are never logged."))
    return VerificationReport(all(check.passed for check in checks), high_water_mark, checks)
