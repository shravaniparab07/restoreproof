"""Constrained deterministic fallback planner for known recovery failures."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Repair:
    action: str
    reason: str
    requires_human: bool = False


def propose_repairs(failed_checks: list[str], plan: dict) -> list[Repair]:
    repairs: list[Repair] = []
    if "attachment_integrity" in failed_checks:
        volumes = set(plan.get("file_paths", []))
        if "./uploads" not in volumes:
            repairs.append(Repair("add_file_path:./uploads",
                                  "The verifier found missing or mismatched attachments; include the uploads directory."))
    if "encryption_dependency" in failed_checks:
        repairs.append(Repair("request_secret_from_operator",
                              "The encryption key is unavailable and cannot be safely reconstructed.", True))
    if (("ledger_completeness" in failed_checks or "record_checksums" in failed_checks)
            and plan.get("database_method") != "logical_dump"):
        repairs.append(Repair("set_database_method:logical_dump",
                              "Use a transactionally consistent logical database dump."))
    return repairs
