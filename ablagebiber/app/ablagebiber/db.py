"""SQLite für bekannte Absender und Betriebsdaten. Die Dokumente selbst leben in der Ablage.

Tabellen: institutions, errors, runs (je verarbeitetes Dokument: Dauer, Modell,
Ergebnis, kein Dokumentinhalt), documents und rules (Korrekturen, siehe documents.py),
processing_log (Crash-WAL), meta.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS institutions (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    aliases TEXT NOT NULL DEFAULT '[]',
    roles TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    doc_count INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'auto'
);
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    file TEXT,
    error_class TEXT,
    message TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    file TEXT,
    target TEXT,
    doc_type TEXT,
    folder TEXT,
    institution TEXT,
    personen TEXT,
    confidence REAL,
    escalated INTEGER,
    model TEXT,
    ocr_s REAL,
    llm_s REAL,
    total_s REAL,
    mode TEXT,
    outcome TEXT
);
CREATE TABLE IF NOT EXISTS processing_log (
    sha256 TEXT PRIMARY KEY,
    file TEXT,
    stage TEXT,
    target TEXT,
    ts REAL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    ts REAL NOT NULL,
    file TEXT,
    target TEXT,
    sha256 TEXT,
    source_sha256 TEXT,
    mode TEXT,
    outcome TEXT,
    package INTEGER NOT NULL DEFAULT 0,
    review INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    confidence REAL,
    reasons TEXT NOT NULL DEFAULT '[]',
    data TEXT NOT NULL,
    recognized TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY,
    created_at REAL NOT NULL,
    sender TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    set_sender TEXT,
    set_type TEXT,
    set_personen TEXT NOT NULL DEFAULT '[]',
    hits INTEGER NOT NULL DEFAULT 0,
    last_used REAL
);
CREATE INDEX IF NOT EXISTS idx_documents_review ON documents(status, review, ts);
CREATE INDEX IF NOT EXISTS idx_runs_ts ON runs(ts);
CREATE INDEX IF NOT EXISTS idx_errors_ts ON errors(ts);
"""


class DB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        # Migration: Prüfsumme der abgelegten Datei im WAL (für sichere Wiederaufnahme)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(processing_log)")}
        if "keep_sha256" not in cols:
            self.conn.execute("ALTER TABLE processing_log ADD COLUMN keep_sha256 TEXT")
        if "doc_id" not in {r[1] for r in self.conn.execute("PRAGMA table_info(runs)")}:
            self.conn.execute("ALTER TABLE runs ADD COLUMN doc_id INTEGER")
        self.conn.commit()

    # -- generic ---------------------------------------------------------
    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self.conn.execute(sql, args))

    def x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur.lastrowid

    # -- meta ------------------------------------------------------------
    def meta_get(self, key: str, default: Any = None) -> Any:
        rows = self.q("SELECT value FROM meta WHERE key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def meta_set(self, key: str, value: Any) -> None:
        self.x("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value)))

    # -- errors / runs ---------------------------------------------------
    def error(self, file: str, error_class: str, message: str) -> None:
        self.x("INSERT INTO errors(ts,file,error_class,message) VALUES(?,?,?,?)",
               (time.time(), file, error_class, message[:2000]))

    def run(self, **kw: Any) -> None:
        kw.setdefault("ts", time.time())
        if isinstance(kw.get("personen"), list):
            kw["personen"] = json.dumps(kw["personen"], ensure_ascii=False)
        cols = ",".join(kw)
        self.x(f"INSERT INTO runs({cols}) VALUES({','.join('?' * len(kw))})", tuple(kw.values()))

    def wal_begin(self, sha: str, file: str, stage: str, target: str = "", keep_sha256: str | None = None) -> None:
        """``target`` ist bei Stufe ``delete`` der tatsächliche Ablagepfad, ``keep_sha256`` dessen Prüfsumme."""
        self.x("INSERT OR REPLACE INTO processing_log(sha256,file,stage,target,ts,keep_sha256) VALUES(?,?,?,?,?,?)",
               (sha, file, stage, target, time.time(), keep_sha256))

    def wal_end(self, sha: str) -> None:
        self.x("DELETE FROM processing_log WHERE sha256=?", (sha,))

    def wal_pending(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM processing_log")

    # -- institutions ----------------------------------------------------
    def institutions(self) -> list[dict]:
        out = []
        for r in self.q("SELECT * FROM institutions ORDER BY name COLLATE NOCASE"):
            d = dict(r)
            d["aliases"] = json.loads(d["aliases"] or "[]")
            d["roles"] = json.loads(d["roles"] or "[]")
            out.append(d)
        return out

    def institution_upsert(self, name: str, aliases: list[str] | None = None,
                           roles: list[str] | None = None, source: str = "auto") -> int:
        now = time.time()
        rows = self.q("SELECT * FROM institutions WHERE name=?", (name,))
        if rows:
            r = rows[0]
            al = sorted(set(json.loads(r["aliases"]) + (aliases or [])) - {name})
            ro = sorted(set(json.loads(r["roles"]) + (roles or [])))
            self.x("UPDATE institutions SET aliases=?, roles=?, updated_at=? WHERE id=?",
                   (json.dumps(al, ensure_ascii=False), json.dumps(ro, ensure_ascii=False), now, r["id"]))
            return r["id"]
        return self.x("INSERT INTO institutions(name,aliases,roles,created_at,updated_at,source) VALUES(?,?,?,?,?,?)",
                      (name, json.dumps(sorted(set(aliases or []) - {name}), ensure_ascii=False),
                       json.dumps(sorted(set(roles or [])), ensure_ascii=False), now, now, source))

    def institution_update(self, inst_id: int, name: str, aliases: list[str], roles: list[str]) -> None:
        self.x("UPDATE institutions SET name=?, aliases=?, roles=?, updated_at=?, source='manual' WHERE id=?",
               (name, json.dumps(sorted(set(aliases) - {name}), ensure_ascii=False),
                json.dumps(sorted(set(roles)), ensure_ascii=False), time.time(), inst_id))

    def institution_merge(self, keep_id: int, drop_id: int) -> None:
        rows = {r["id"]: r for r in self.q("SELECT * FROM institutions WHERE id IN (?,?)", (keep_id, drop_id))}
        if keep_id not in rows or drop_id not in rows or keep_id == drop_id:
            raise ValueError("Ungültige Institutionen für Merge")
        keep, drop = rows[keep_id], rows[drop_id]
        aliases = set(json.loads(keep["aliases"])) | set(json.loads(drop["aliases"])) | {drop["name"]}
        roles = set(json.loads(keep["roles"])) | set(json.loads(drop["roles"]))
        with self._lock:
            self.conn.execute("DELETE FROM institutions WHERE id=?", (drop_id,))
            self.conn.execute("UPDATE institutions SET aliases=?, roles=?, doc_count=doc_count+?, updated_at=? WHERE id=?",
                              (json.dumps(sorted(aliases - {keep['name']}), ensure_ascii=False),
                               json.dumps(sorted(roles), ensure_ascii=False), drop["doc_count"], time.time(), keep_id))
            self.conn.commit()

    def institution_bump(self, name: str) -> None:
        self.x("UPDATE institutions SET doc_count=doc_count+1 WHERE name=?", (name,))

    def institution_unbump(self, name: str) -> None:
        """Eine Zuordnung zurücknehmen. Ein automatisch angelegter Absender ohne Dokument verschwindet."""
        self.x("UPDATE institutions SET doc_count=MAX(0, doc_count-1) WHERE name=?", (name,))
        self.x("DELETE FROM institutions WHERE name=? AND source='auto' AND doc_count=0", (name,))

    # -- stats -----------------------------------------------------------
    def stats(self, days: int = 30) -> dict:
        since = time.time() - days * 86400
        now = time.localtime(time.time())
        today = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1))  # Mitternacht in Ortszeit
        return {
            "runs_total": self.q("SELECT COUNT(*) c FROM runs WHERE outcome IN ('sorted','proposed')")[0]["c"],
            "runs_today": self.q("SELECT COUNT(*) c FROM runs WHERE ts>=? AND outcome IN ('sorted','proposed')", (today,))[0]["c"],
            "errors_today": self.q("SELECT COUNT(*) c FROM errors WHERE ts>=?", (today,))[0]["c"],
            "by_folder": [dict(r) for r in self.q(
                "SELECT folder, COUNT(*) c FROM runs WHERE ts>=? AND folder IS NOT NULL GROUP BY folder ORDER BY c DESC", (since,))],
            "by_month": [dict(r) for r in self.q(
                "SELECT strftime('%Y-%m', ts, 'unixepoch', 'localtime') m, COUNT(*) c FROM runs WHERE outcome IN ('sorted','proposed') GROUP BY m ORDER BY m DESC LIMIT 12")],
            "top_institutions": [dict(r) for r in self.q(
                "SELECT name, doc_count FROM institutions ORDER BY doc_count DESC LIMIT 10")],
            "avg_total_s": (self.q("SELECT AVG(total_s) a FROM runs WHERE ts>=?", (since,))[0]["a"] or 0),
            "escalation_rate": (self.q("SELECT AVG(escalated) a FROM runs WHERE ts>=?", (since,))[0]["a"] or 0),
        }
