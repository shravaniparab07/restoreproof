"""Ground-truth commit ledger used by the deterministic recovery verifier."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def canonical_checksum(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class LedgerEntry:
    tx_id: int
    committed_at: float
    checksum: str
    payload: dict[str, Any]
    attachment_name: str | None
    attachment_sha256: str | None


class CommitLedger:
    def __init__(self, path: str | Path):
        self.path = str(path)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS commits (
                tx_id INTEGER PRIMARY KEY AUTOINCREMENT,
                committed_at REAL NOT NULL,
                checksum TEXT NOT NULL,
                payload TEXT NOT NULL,
                attachment_name TEXT,
                attachment_sha256 TEXT
            )""")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def append(self, payload: dict[str, Any], attachment_name: str | None = None,
               attachment_sha256: str | None = None) -> LedgerEntry:
        checksum = canonical_checksum(payload)
        now = time.time()
        with self._connect() as db:
            cur = db.execute(
                "INSERT INTO commits(committed_at,checksum,payload,attachment_name,attachment_sha256) VALUES(?,?,?,?,?)",
                (now, checksum, json.dumps(payload, sort_keys=True), attachment_name, attachment_sha256),
            )
            tx_id = int(cur.lastrowid)
        return LedgerEntry(tx_id, now, checksum, payload, attachment_name, attachment_sha256)

    def high_water_mark(self) -> int:
        with self._connect() as db:
            row = db.execute("SELECT COALESCE(MAX(tx_id),0) AS n FROM commits").fetchone()
        return int(row["n"])

    def entries(self, through: int | None = None) -> list[LedgerEntry]:
        query = "SELECT * FROM commits"
        args: tuple[Any, ...] = ()
        if through is not None:
            query += " WHERE tx_id <= ?"
            args = (through,)
        query += " ORDER BY tx_id"
        with self._connect() as db:
            rows = db.execute(query, args).fetchall()
        return [LedgerEntry(int(r["tx_id"]), float(r["committed_at"]), r["checksum"],
                            json.loads(r["payload"]), r["attachment_name"], r["attachment_sha256"])
                for r in rows]
