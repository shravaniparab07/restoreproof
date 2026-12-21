import hashlib
import json
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from app.backup.executor import _canonical_hash
from app.demo import run_recovery_verification_demo
from app.main import app
from app.verifier.recovery import verify_database_records, verify_files
from app.verifier.recovery_run import run_verification


DB_ID = "src_" + "a" * 24
FILES_ID = "src_" + "b" * 24
EXPECTED_RECORDS = [
    {"record_id": "order-1", "payload": {"amount": 10}},
    {"record_id": "order-2", "payload": {"amount": 20}},
]


def test_complete_recovery_verifies_database_and_files(tmp_path):
    expected = [{"receipt.txt": hashlib.sha256(b"receipt").hexdigest()}]
    restored = tmp_path / "restored"
    restored.mkdir()
    (restored / "receipt.txt").write_bytes(b"receipt")
    db_result = verify_database_records(DB_ID, EXPECTED_RECORDS, EXPECTED_RECORDS)
    file_result = verify_files(FILES_ID, expected[0], restored)
    assert db_result["status"] == file_result["status"] == "VERIFIED"
    assert db_result["expected_count"] == db_result["actual_count"] == 2
    assert file_result["expected_count"] == file_result["actual_count"] == 1


def test_missing_database_record_has_exact_discrepancy():
    report = verify_database_records(DB_ID, EXPECTED_RECORDS, EXPECTED_RECORDS[:1])
    assert report["status"] == "FAILED"
    assert report["discrepancies"] == [{"type": "missing_record", "record_id": "order-2"}]
    assert report["expected_count"] == 2 and report["actual_count"] == 1


def test_modified_database_record_reports_content_hash_difference():
    actual = [EXPECTED_RECORDS[0], {"record_id": "order-2", "payload": {"amount": 21}}]
    report = verify_database_records(DB_ID, EXPECTED_RECORDS, actual)
    assert report["status"] == "FAILED"
    discrepancy = report["discrepancies"][0]
    assert discrepancy["type"] == "content_mismatch"
    assert discrepancy["record_id"] == "order-2"
    assert discrepancy["expected_sha256"] != discrepancy["actual_sha256"]
    assert discrepancy["differing_fields"] == ["$.amount"]
    assert '"amount": 21' not in json.dumps(discrepancy)


def test_missing_attachment_is_reported():
    report = verify_files(FILES_ID, {"receipt.txt": hashlib.sha256(b"receipt").hexdigest()}, Path("missing"))
    assert report["status"] == "FAILED"
    assert report["discrepancies"] == [{"type": "missing_file", "path": "receipt.txt"}]


def test_corrupted_file_is_reported_with_both_hashes(tmp_path):
    (tmp_path / "receipt.txt").write_bytes(b"corrupted")
    expected_hash = hashlib.sha256(b"receipt").hexdigest()
    report = verify_files(FILES_ID, {"receipt.txt": expected_hash}, tmp_path)
    assert report["status"] == "FAILED"
    assert report["discrepancies"][0]["type"] == "corrupted_file"
    assert report["discrepancies"][0]["actual_sha256"] == hashlib.sha256(b"corrupted").hexdigest()


def make_restore_evidence(root: Path, database_records=EXPECTED_RECORDS) -> str:
    restore_id = str(uuid.uuid4())
    restore_dir = root / "restore-runs" / restore_id
    database_dir = restore_dir / "restored" / DB_ID
    file_dir = restore_dir / "restored" / FILES_ID / "uploads"
    database_dir.mkdir(parents=True)
    file_dir.mkdir(parents=True)
    (database_dir / "database-records.json").write_text(json.dumps(database_records), encoding="utf-8")
    (file_dir / "receipt.txt").write_bytes(b"receipt")
    manifest = {"restore_manifest_version": 1, "restore_run_id": restore_id, "status": "verified",
                "sources": [
                    {"source_id": DB_ID, "method": "pg_dump", "status": "verified", "restored_to": f"restored/{DB_ID}"},
                    {"source_id": FILES_ID, "method": "restic", "status": "verified", "restored_to": f"restored/{FILES_ID}"},
                ]}
    manifest["restore_manifest_sha256"] = _canonical_hash(manifest)
    (restore_dir / "restore-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return restore_id


def test_verification_api_core_consumes_completed_restore_evidence(tmp_path):
    restore_id = make_restore_evidence(tmp_path)
    files = {FILES_ID: {"uploads/receipt.txt": hashlib.sha256(b"receipt").hexdigest()}}
    result = run_verification(restore_id, {DB_ID: EXPECTED_RECORDS}, files, tmp_path)
    assert result["status"] == "VERIFIED"
    assert result["source_count"] == 2
    assert (tmp_path / result["evidence_path"]).is_file()


def test_verification_api_detects_missing_record_from_restore_evidence(tmp_path):
    restore_id = make_restore_evidence(tmp_path, EXPECTED_RECORDS[:1])
    result = run_verification(restore_id, {DB_ID: EXPECTED_RECORDS}, {}, tmp_path)
    database = next(item for item in result["sources"] if item["source_id"] == DB_ID)
    assert database["status"] == "FAILED"
    assert database["discrepancies"] == [{"type": "missing_record", "record_id": "order-2"}]
    assert result["status"] == "FAILED"
    assert "missing_record" in result["reasons"]


def test_incomplete_restore_evidence_is_unverified(tmp_path):
    restore_id = str(uuid.uuid4())
    restore_dir = tmp_path / "restore-runs" / restore_id
    restore_dir.mkdir(parents=True)
    (restore_dir / "restore-manifest.json").write_text("{}", encoding="utf-8")
    result = run_verification(restore_id, {}, {}, tmp_path)
    assert result["status"] == "UNVERIFIED"
    assert result["reasons"] == ["restore_evidence_invalid"]


def test_reproducible_demo_shows_health_success_and_missing_record_detection():
    demo = run_recovery_verification_demo()
    assert demo["health_check"]["status"] == "ok"
    assert demo["complete_recovery"]["status"] == "VERIFIED"
    missing = demo["missing_record_recovery"]
    assert missing["status"] == "FAILED"
    database = next(item for item in missing["sources"] if item["method"] == "pg_dump")
    assert database["discrepancies"] == [{"type": "missing_record", "record_id": "3"}]


def test_demo_api_and_health_endpoint_are_reproducible():
    client = TestClient(app)
    assert client.get("/api/health").json() == {"status": "ok"}
    result = client.post("/api/demo/recovery-verification").json()
    assert result["complete_recovery"]["status"] == "VERIFIED"
    assert result["missing_record_recovery"]["status"] == "FAILED"


def test_verification_api_accepts_explicit_ground_truth_contract(monkeypatch):
    import app.main as main_module

    captured = {}

    def fake_run(restore_run_id, expected_records, expected_files):
        captured.update({"restore_run_id": restore_run_id,
                         "expected_records": expected_records, "expected_files": expected_files})
        return {"status": "UNVERIFIED", "reasons": ["database_ground_truth_not_supplied"]}

    monkeypatch.setattr(main_module, "run_verification", fake_run)
    response = TestClient(app).post("/api/verification-runs", json={
        "restore_run_id": "fixture-restore", "expected_database_records": {DB_ID: EXPECTED_RECORDS},
        "expected_file_sha256": {FILES_ID: {"receipt.txt": "a" * 64}},
    })
    assert response.status_code == 200
    assert response.json()["status"] == "UNVERIFIED"
    assert captured["expected_records"][DB_ID] == EXPECTED_RECORDS
