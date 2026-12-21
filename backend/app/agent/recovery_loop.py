"""Small deterministic, evidence-led repair policy with an explicit approval gate."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.backup.executor import DockerBackupBackend, _canonical_hash, run_backup
from app.backup.restore import DockerRestoreBackend, run_restore
from app.plans.compose_inspector import PROJECT_REGISTRY, resolve_plan_sources
from app.plans.inventory import build_source_inventory, compare_source_inventory
from app.plans.schema import BackupPlan
from app.plans.yaml_utils import safe_load_unique_yaml
from app.verifier.recovery_run import run_verification


def diagnose(report: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    status = report.get("status")
    if status not in {"FAILED", "UNVERIFIED"}:
        return {"status": "no_action", "reason": "verification_not_failed", "evidence": []}
    for source in report.get("sources", []):
        discrepancies = source.get("discrepancies", [])
        missing = [item for item in discrepancies if item.get("type") == "missing_record"]
        if missing:
            method = (plan.get("database") or {}).get("method")
            if method != "logical_dump":
                cause = "database_backup_method_not_logical"
                explanation = "The plan does not use the supported PostgreSQL logical dump method."
            else:
                cause = "record_missing_after_logical_restore"
                explanation = "The logical backup plan is already correct; investigate source snapshot timing or restore contents."
            return {"status": "diagnosed", "source_id": source.get("source_id"), "cause": cause,
                    "explanation": explanation,
                    "evidence": [{"type": "missing_record", "record_id": item.get("record_id"),
                                  "expected_count": source.get("expected_count"),
                                  "actual_count": source.get("actual_count")} for item in missing]}
        if source.get("status") == "UNVERIFIED":
            return {"status": "needs_human", "source_id": source.get("source_id"),
                    "cause": "verification_evidence_unavailable",
                    "explanation": "The verifier lacks actual restored source evidence; no repair can be inferred safely.",
                    "evidence": source.get("reasons", [])}
    return {"status": "needs_human", "cause": "unsupported_discrepancy",
            "explanation": "No allow-listed repair rule matches the deterministic discrepancy evidence.",
            "evidence": report.get("reasons", [])}


def propose_repair(report: dict[str, Any], current_plan: dict[str, Any]) -> dict[str, Any]:
    diagnosis = diagnose(report, current_plan)
    proposal: dict[str, Any] = {"proposal_version": 1, "diagnosis": diagnosis,
                                "approval_status": "not_required", "changes": [],
                                "proposed_plan": None}
    if diagnosis.get("cause") != "database_backup_method_not_logical":
        proposal["approval_status"] = "human_review_required"
        proposal["reason"] = "No safe backup-plan-only repair is justified by this evidence."
        return proposal
    candidate = json.loads(json.dumps(current_plan))
    candidate["database"]["method"] = "logical_dump"
    try:
        validated = BackupPlan.model_validate(candidate)
    except ValidationError as error:
        proposal["approval_status"] = "human_review_required"
        proposal["reason"] = "The proposed change does not produce a valid backup plan."
        proposal["validation_errors"] = [item["msg"] for item in error.errors(include_input=False)]
        return proposal
    proposal.update({"approval_status": "pending", "changes": [
        {"path": "database.method", "before": current_plan["database"].get("method"),
         "after": "logical_dump", "reason": "Use a supported logical database backup for record-level recovery."}],
        "proposed_plan": validated.model_dump(mode="json"),
        "proposed_plan_sha256": _canonical_hash(validated.model_dump(mode="json")),
    })
    return proposal


def approve_plan(proposal: dict[str, Any], decision: str, approved_by: str) -> tuple[bool, dict[str, Any] | None]:
    """Return an applicable plan only after an explicit, valid approval decision."""
    if proposal.get("approval_status") != "pending":
        return False, None
    if decision != "approve" or not isinstance(approved_by, str) or not approved_by.strip():
        return False, None
    try:
        plan = BackupPlan.model_validate(proposal.get("proposed_plan"))
    except (ValidationError, TypeError):
        return False, None
    if _canonical_hash(plan.model_dump(mode="json")) != proposal.get("proposed_plan_sha256"):
        return False, None
    return True, plan.model_dump(mode="json")


def run_synthetic_repair_demo() -> dict[str, Any]:
    """Demonstrate diagnosis, proposal, explicit approval, validated change and re-verification."""
    source_id = "src_" + "3" * 24
    expected = [{"record_id": "order-1", "payload": {"total": 100}},
                {"record_id": "order-2", "payload": {"total": 200}}]
    from app.verifier.recovery import verify_database_records, verification_report

    failed = verification_report("synthetic-restore-before", [
        verify_database_records(source_id, expected, expected[:1])])
    initial_plan = {"version": 1,
        "database": {"service": "postgres", "database": "restoreproof", "method": "filesystem_copy",
                     "credential_env": "POSTGRES_PASSWORD", "destination": "database/restoreproof.dump"},
        "file_volumes": [{"service": "sample-app", "mount_path": "/app/data",
                          "destination": "files/sample-app-data"}]}
    diagnosis = diagnose(failed, initial_plan)
    proposal = propose_repair(failed, initial_plan)
    approved, repaired_plan = approve_plan(proposal, "approve", "synthetic-demo-operator")
    if not approved or repaired_plan is None:
        after = verification_report("synthetic-restore-after", [])
    else:
        after = verification_report("synthetic-restore-after", [
            verify_database_records(source_id, expected, expected)])
    return {"workflow": "synthetic_evidence_driven_recovery", "health_check": {"status": "ok"},
            "before": failed, "diagnosis": diagnosis, "proposal": proposal,
            "approval": {"decision": "approve", "approved_by": "synthetic-demo-operator",
                         "required_before_apply": True, "accepted": approved},
            "after": after, "execution_scope": "synthetic_only",
            "real_backup_restore_executed": False}


def create_persisted_proposal(verification_report_id: str, plan_yaml: str,
                              evidence_root: Path | None = None,
                              project_id: str | None = None) -> dict[str, Any]:
    root = evidence_root or Path(__file__).resolve().parents[3] / "evidence"
    report_dir = (root / "verification-runs" / str(uuid.UUID(verification_report_id))).resolve(strict=True)
    if not report_dir.is_relative_to((root / "verification-runs").resolve(strict=True)):
        raise ValueError("verification_path_unsafe")
    report = json.loads((report_dir / "report.json").read_text(encoding="utf-8"))
    digest = report.get("report_sha256")
    payload = {key: value for key, value in report.items() if key != "report_sha256"}
    if not isinstance(digest, str) or _canonical_hash(payload) != digest:
        raise ValueError("verification_report_corrupt")
    if report.get("status") not in {"FAILED", "UNVERIFIED"}:
        raise ValueError("verification_report_not_actionable")
    raw_plan = safe_load_unique_yaml(plan_yaml)
    if not isinstance(raw_plan, dict):
        raise ValueError("plan_invalid")
    proposal = propose_repair(report, raw_plan)
    proposal_id = str(uuid.uuid4())
    proposal.update({"proposal_id": proposal_id, "verification_run_id": verification_report_id,
                     "project_id": project_id, "created_at_utc": datetime.now(UTC).isoformat()})
    if proposal.get("approval_status") == "pending" and project_id:
        plan = BackupPlan.model_validate(proposal["proposed_plan"])
        resolution = resolve_plan_sources(plan, project_id)
        if resolution.inventory is None or resolution.status != "declared":
            proposal["approval_status"] = "human_review_required"
            proposal["reason"] = "Registered Compose source resolution did not pass."
        else:
            inventory = build_source_inventory(plan, project_id, resolution.inventory)
            coverage = compare_source_inventory(inventory)
            if coverage.uncovered or coverage.unsupported or coverage.ambiguous:
                proposal["approval_status"] = "human_review_required"
                proposal["reason"] = "Proposed plan does not cover every required source."
            else:
                proposal["inventory_hash"] = inventory.inventory_hash
    elif proposal.get("approval_status") == "pending":
        proposal["approval_status"] = "human_review_required"
        proposal["reason"] = "A registered project is required to validate source coverage before approval."
    proposal["proposal_sha256"] = _canonical_hash({key: value for key, value in proposal.items()
                                                    if key != "proposal_sha256"})
    proposal_dir = root / "repair-runs" / proposal_id
    proposal_dir.mkdir(parents=True, exist_ok=False)
    (proposal_dir / "proposal.json").write_text(json.dumps(proposal, sort_keys=True, indent=2), encoding="utf-8")
    return proposal


def execute_approved_proposal(proposal_id: str, decision: str, approved_by: str,
                              expected_database_records: dict[str, list[dict[str, Any]]],
                              expected_file_sha256: dict[str, dict[str, str]],
                              evidence_root: Path | None = None) -> dict[str, Any]:
    root = evidence_root or Path(__file__).resolve().parents[3] / "evidence"
    run_id = str(uuid.uuid4())
    proposal_id = str(uuid.UUID(proposal_id))
    run_dir = (root / "repair-runs" / proposal_id).resolve(strict=True)
    if not run_dir.is_relative_to((root / "repair-runs").resolve(strict=True)):
        raise ValueError("repair_proposal_path_unsafe")
    if any(path.name != "proposal.json" and path.suffix == ".json" for path in run_dir.iterdir()):
        raise ValueError("repair_proposal_already_used")
    proposal_path = run_dir / "proposal.json"
    proposal = json.loads(proposal_path.read_text(encoding="utf-8"))
    proposal_hash = proposal.get("proposal_sha256")
    if not isinstance(proposal_hash, str) or _canonical_hash({key: value for key, value in proposal.items()
                                                               if key != "proposal_sha256"}) != proposal_hash:
        raise ValueError("repair_proposal_corrupt")
    approval = {"decision": decision, "approved_by": approved_by.strip() if isinstance(approved_by, str) else ""}
    applied, plan_data = approve_plan(proposal, decision, approval["approved_by"])
    outcome: dict[str, Any] = {"repair_run_id": run_id, "proposal_id": proposal_id,
                              "proposal_sha256": proposal_hash, "approval": approval,
                              "applied": applied, "recovery_status": "UNVERIFIED", "steps": []}
    if not applied or plan_data is None:
        outcome["recovery_status"] = "UNVERIFIED"
        outcome["reason"] = "repair_not_approved_or_plan_validation_failed"
    else:
        plan = BackupPlan.model_validate(plan_data)
        project_id = proposal.get("project_id")
        resolution = resolve_plan_sources(plan, project_id) if isinstance(project_id, str) else None
        context = PROJECT_REGISTRY.get(project_id) if isinstance(project_id, str) else None
        if resolution is None or resolution.inventory is None or resolution.status != "declared" or context is None:
            outcome["steps"].append({"step": "plan_validation", "status": "failed"})
            outcome["reason"] = "approved_plan_or_registered_context_unavailable"
        else:
            inventory = build_source_inventory(plan, project_id, resolution.inventory)
            comparison = compare_source_inventory(inventory)
            if comparison.uncovered or comparison.unsupported or comparison.ambiguous:
                outcome["steps"].append({"step": "plan_validation", "status": "failed"})
                outcome["reason"] = "approved_plan_coverage_incomplete"
            else:
                outcome["steps"].append({"step": "plan_validation", "status": "passed"})
                backup = run_backup(plan, project_id, inventory, inventory.inventory_hash,
                                    DockerBackupBackend(), PROJECT_REGISTRY)
                outcome["steps"].append({"step": "backup", "status": backup["status"],
                                         "backup_run_id": backup["run_id"]})
                if backup["status"] == "complete":
                    restored = run_restore(backup["run_id"], DockerRestoreBackend(), PROJECT_REGISTRY)
                    outcome["steps"].append({"step": "restore", "status": restored["status"],
                                             "restore_run_id": restored["restore_run_id"]})
                    if restored["status"] == "verified":
                        verified = run_verification(restored["restore_run_id"], expected_database_records,
                                                    expected_file_sha256)
                        outcome["steps"].append({"step": "verification", "status": verified["status"],
                                                 "verification_run_id": verified["verification_run_id"]})
                        outcome["recovery_status"] = verified["status"]
                    else:
                        outcome["reason"] = "restore_did_not_verify"
                else:
                    outcome["reason"] = "backup_did_not_complete"
                    error_codes = [item.get("code") for item in backup.get("errors", [])
                                   if isinstance(item, dict) and isinstance(item.get("code"), str)]
                    outcome["failure_codes"] = error_codes
                    outcome["human_intervention_required"] = any(
                        code in {"credential_unavailable", "execution_disabled", "docker_sdk_unavailable",
                                 "remote_docker_forbidden"} for code in error_codes
                    )
    outcome["outcome_sha256"] = _canonical_hash(outcome)
    temp = run_dir / f"{run_id}.json.tmp"
    final = run_dir / f"{run_id}.json"
    temp.write_text(json.dumps(outcome, sort_keys=True, indent=2), encoding="utf-8")
    temp.replace(final)
    outcome["evidence_path"] = str(final.relative_to(root))
    return outcome
