import hashlib

from app.verifier.engine import verify_restore
from app.verifier.ledger import CommitLedger


def test_verifier_detects_missing_attachment(tmp_path):
    ledger = CommitLedger(tmp_path / "ledger.sqlite")
    payload = {"order_id": 1, "amount_cents": 100}
    content = b"receipt"
    ledger.append(payload, "receipt.txt", hashlib.sha256(content).hexdigest())
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    report = verify_restore(ledger, [{"tx_id": 1, "payload": payload}], uploads, 1)
    assert not report.passed
    assert next(c for c in report.checks if c.name == "attachment_integrity").passed is False


def test_verifier_passes_complete_restore(tmp_path):
    ledger = CommitLedger(tmp_path / "ledger.sqlite")
    payload = {"order_id": 1, "amount_cents": 100}
    content = b"receipt"
    digest = hashlib.sha256(content).hexdigest()
    ledger.append(payload, "receipt.txt", digest)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "receipt.txt").write_bytes(content)
    report = verify_restore(ledger, [{"tx_id": 1, "payload": payload}], uploads, 1)
    assert report.passed


def test_verifier_detects_missing_secret(tmp_path):
    ledger = CommitLedger(tmp_path / "ledger.sqlite")
    payload = {"order_id": 1}
    ledger.append(payload)
    report = verify_restore(ledger, [{"tx_id": 1, "payload": payload}], tmp_path, 1,
                            secret_available=False)
    assert not report.passed
