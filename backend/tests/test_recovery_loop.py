import json
from fastapi.testclient import TestClient
import yaml

from app.agent.recovery_loop import (
    approve_plan,
    create_persisted_proposal,
    diagnose,
    execute_approved_proposal,
    propose_repair,
    run_synthetic_repair_demo,
)
from app.main import app
from app.backup.executor import _canonical_hash


SOURCE = "src_" + "c" * 24
FAILED = {"status": "FAILED", "sources": [{"source_id": SOURCE, "method": "pg_dump", "status": "FAILED",
          "expected_count": 3, "actual_count": 2,
          "discrepancies": [{"type": "missing_record", "record_id": "order-3"}]}]}
PLAN = {"version": 1,
    "database": {"service": "postgres", "database": "restoreproof", "method": "filesystem_copy",
                 "credential_env": "POSTGRES_PASSWORD", "destination": "database/restoreproof.dump"},
    "file_volumes": [
        {"service": "sample-app", "mount_path": "/app/data", "destination": "files/sample-app-data"},
        {"service": "minio", "mount_path": "/data", "destination": "files/minio-data"},
    ]}


def test_diagnosis_uses_missing_record_evidence_and_source_id():
    result = diagnose(FAILED, PLAN)
    assert result["status"] == "diagnosed"
    assert result["source_id"] == SOURCE
    assert result["cause"] == "database_backup_method_not_logical"
    assert result["evidence"] == [{"type": "missing_record", "record_id": "order-3",
                                   "expected_count": 3, "actual_count": 2}]


def test_safe_repair_proposal_changes_only_database_method_and_validates():
    result = propose_repair(FAILED, PLAN)
    assert result["approval_status"] == "pending"
    assert result["changes"] == [{"path": "database.method", "before": "filesystem_copy",
                                   "after": "logical_dump",
                                   "reason": "Use a supported logical database backup for record-level recovery."}]
    assert result["proposed_plan"]["database"]["method"] == "logical_dump"
    accepted, applied = approve_plan(result, "approve", "operator-1")
    assert accepted and applied == result["proposed_plan"]


def test_no_method_repair_is_guessed_when_plan_already_uses_logical_dump():
    current = json.loads(json.dumps(PLAN))
    current["database"]["method"] = "logical_dump"
    result = propose_repair(FAILED, current)
    assert result["approval_status"] == "human_review_required"
    assert result["proposed_plan"] is None


def test_explicit_rejection_or_missing_approval_never_applies_change():
    proposal = propose_repair(FAILED, PLAN)
    assert approve_plan(proposal, "reject", "operator-1") == (False, None)
    assert approve_plan(proposal, "approve", "") == (False, None)


def test_tampered_proposal_is_rejected_after_approval():
    proposal = propose_repair(FAILED, PLAN)
    proposal["proposed_plan"]["database"]["destination"] = "../unsafe"
    assert approve_plan(proposal, "approve", "operator-1") == (False, None)


def test_unverified_evidence_escalates_without_proposing_a_plan_repair():
    report = {"status": "UNVERIFIED", "sources": [{"source_id": SOURCE, "status": "UNVERIFIED",
              "reasons": ["restored_database_records_unavailable"]}]}
    proposal = propose_repair(report, PLAN)
    assert proposal["diagnosis"]["status"] == "needs_human"
    assert proposal["approval_status"] == "human_review_required"


def test_synthetic_end_to_end_loop_has_explicit_approval_and_passes_after_repair():
    result = run_synthetic_repair_demo()
    assert result["health_check"]["status"] == "ok"
    assert result["before"]["status"] == "FAILED"
    assert result["diagnosis"]["cause"] == "database_backup_method_not_logical"
    assert result["proposal"]["approval_status"] == "pending"
    assert result["approval"]["required_before_apply"] is True
    assert result["approval"]["accepted"] is True
    assert result["after"]["status"] == "VERIFIED"
    assert result["real_backup_restore_executed"] is False


def test_repair_loop_demo_api_runs_without_docker():
    response = TestClient(app).post("/api/demo/recovery-loop")
    assert response.status_code == 200
    assert response.json()["after"]["status"] == "VERIFIED"


def test_persisted_proposal_requires_approval_and_rejection_does_not_apply(tmp_path):
    root = tmp_path / "evidence"
    verification_id = "d" * 8 + "-" + "e" * 4 + "-" + "f" * 4 + "-" + "a" * 4 + "-" + "b" * 12
    report_dir = root / "verification-runs" / verification_id
    report_dir.mkdir(parents=True)
    report = {**FAILED, "verification_run_id": verification_id, "report_sha256": ""}
    report["report_sha256"] = _canonical_hash({key: value for key, value in report.items()
                                                if key != "report_sha256"})
    (report_dir / "report.json").write_text(json.dumps(report), encoding="utf-8")
    proposal = create_persisted_proposal(verification_id, yaml.safe_dump(PLAN), root,
                                         project_id="restoreproof-demo")
    assert proposal["approval_status"] == "pending"
    outcome = execute_approved_proposal(proposal["proposal_id"], "reject", "operator-1", {}, {}, root)
    assert outcome["applied"] is False
    assert outcome["steps"] == []
    assert outcome["recovery_status"] == "UNVERIFIED"
    assert (root / outcome["evidence_path"]).is_file()

