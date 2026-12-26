"""SQLite persistence for patients, submissions, assessments, reviews, messages, alerts and audit."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS patients (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    age INTEGER,
    gravida INTEGER,
    parity INTEGER,
    lmp_date TEXT,              -- last menstrual period (ISO date) -> gestational age
    edd TEXT,                   -- estimated due date
    conditions TEXT DEFAULT '[]',
    baseline_sbp INTEGER,
    baseline_dbp INTEGER,
    phone TEXT,
    preferred_language TEXT DEFAULT 'en',
    assigned_physician TEXT,
    status TEXT DEFAULT 'active',
    synthetic INTEGER DEFAULT 1,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id TEXT NOT NULL REFERENCES patients(id),
    created_at TEXT NOT NULL,
    gestational_weeks REAL,
    systolic INTEGER, diastolic INTEGER, heart_rate INTEGER,
    temperature REAL, spo2 INTEGER, glucose INTEGER, weight_kg REAL,
    fetal_movement TEXT,
    symptoms TEXT DEFAULT '[]',
    notes TEXT,
    source TEXT DEFAULT 'portal',     -- portal | chat | seed
    status TEXT DEFAULT 'received',   -- received|processing|auto_responded|pending_review|resolved|historical|error
    orchestrator TEXT,                -- n8n | local
    rule_level TEXT, final_level TEXT, route TEXT
);
CREATE INDEX IF NOT EXISTS idx_sub_patient ON submissions(patient_id, created_at);
CREATE TABLE IF NOT EXISTS assessments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id INTEGER UNIQUE REFERENCES submissions(id),
    created_at TEXT,
    engine TEXT,
    rule_level TEXT, ai_level TEXT, risk_level TEXT, risk_score INTEGER,
    summary TEXT, key_findings TEXT, recommended_actions TEXT,
    patient_message TEXT, citations TEXT, flags TEXT, retrieved TEXT,
    agent_trace TEXT, confidence REAL
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id INTEGER UNIQUE REFERENCES submissions(id),
    patient_id TEXT,
    created_at TEXT,
    priority TEXT,              -- urgent | routine
    due_at TEXT,
    status TEXT DEFAULT 'pending',  -- pending | decided
    resume_url TEXT,
    decision TEXT,              -- approve | modify | escalate
    physician TEXT, physician_notes TEXT, final_message TEXT, final_level TEXT,
    decided_at TEXT, n8n_notified INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id TEXT, created_at TEXT,
    sender TEXT,                -- patient | ai | physician | system
    body TEXT, submission_id INTEGER, meta TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id TEXT, created_at TEXT,
    kind TEXT, severity TEXT, detail TEXT,
    dedupe_key TEXT UNIQUE,
    acknowledged INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT, actor TEXT, action TEXT, entity TEXT, entity_id TEXT, detail TEXT
);
"""

JSON_COLUMNS = {
    "conditions", "symptoms", "key_findings", "recommended_actions", "citations",
    "flags", "retrieved", "agent_trace", "meta",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _decode(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    out = dict(row)
    for key in JSON_COLUMNS & out.keys():
        if isinstance(out[key], str):
            try:
                out[key] = json.loads(out[key])
            except json.JSONDecodeError:
                pass
    return out


def _encode(values: dict) -> dict:
    return {k: (json.dumps(v) if k in JSON_COLUMNS and not isinstance(v, str) else v) for k, v in values.items()}


class Database:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # -- generic helpers -------------------------------------------------
    def query(self, sql: str, params: tuple | list = ()) -> list[dict]:
        with self.lock:
            return [_decode(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | list = ()) -> dict | None:
        with self.lock:
            return _decode(self.conn.execute(sql, params).fetchone())

    def insert(self, table: str, values: dict, or_ignore: bool = False) -> int | None:
        values = _encode(values)
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        verb = "INSERT OR IGNORE" if or_ignore else "INSERT"
        with self.lock:
            cur = self.conn.execute(f"{verb} INTO {table} ({cols}) VALUES ({marks})", list(values.values()))
            self.conn.commit()
            return cur.lastrowid if cur.rowcount else None

    def update(self, table: str, row_id: Any, values: dict, key: str = "id") -> None:
        values = _encode(values)
        sets = ", ".join(f"{c} = ?" for c in values)
        with self.lock:
            self.conn.execute(f"UPDATE {table} SET {sets} WHERE {key} = ?", [*values.values(), row_id])
            self.conn.commit()

    def audit(self, actor: str, action: str, entity: str, entity_id: Any, detail: dict | None = None) -> None:
        self.insert("audit_log", {
            "ts": now_iso(), "actor": actor, "action": action, "entity": entity,
            "entity_id": str(entity_id), "detail": json.dumps(detail or {}),
        })

    # -- domain helpers --------------------------------------------------
    def patient(self, patient_id: str) -> dict | None:
        return self.one("SELECT * FROM patients WHERE id = ?", (patient_id,))

    def submission(self, submission_id: int) -> dict | None:
        return self.one("SELECT * FROM submissions WHERE id = ?", (submission_id,))

    def assessment_for(self, submission_id: int) -> dict | None:
        return self.one("SELECT * FROM assessments WHERE submission_id = ?", (submission_id,))

    def review_for(self, submission_id: int) -> dict | None:
        return self.one("SELECT * FROM reviews WHERE submission_id = ?", (submission_id,))

    def history(self, patient_id: str, limit: int = 10, before_id: int | None = None) -> list[dict]:
        if before_id is None:
            return self.query(
                "SELECT * FROM submissions WHERE patient_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
                (patient_id, limit))
        return self.query(
            "SELECT * FROM submissions WHERE patient_id = ? AND id < ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (patient_id, before_id, limit))

    def add_message(self, patient_id: str, sender: str, body: str,
                    submission_id: int | None = None, meta: dict | None = None) -> int:
        return self.insert("messages", {
            "patient_id": patient_id, "created_at": now_iso(), "sender": sender, "body": body,
            "submission_id": submission_id, "meta": meta or {},
        })

    def add_alert(self, patient_id: str, kind: str, severity: str, detail: str, dedupe_key: str) -> int | None:
        return self.insert("alerts", {
            "patient_id": patient_id, "created_at": now_iso(), "kind": kind,
            "severity": severity, "detail": detail, "dedupe_key": dedupe_key,
        }, or_ignore=True)
