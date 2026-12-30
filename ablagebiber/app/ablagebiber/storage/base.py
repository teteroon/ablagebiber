"""Gemeinsames für alle Ablagen."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

XATTR_PREFIX = "app.ablagebiber."
SUPPORTED = {".pdf", ".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp",
             ".pages", ".numbers", ".key", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt"}


class StorageError(RuntimeError):
    """``status`` folgt HTTP: 400 ungültig, 404 fehlt, 409 noch nicht bereit, 415 Format."""

    def __init__(self, status: int, message: str):
        super().__init__(f"Ablage {status}: {message}")
        self.status = status


def split_path(rel: str) -> list[str]:
    """Prüft einen relativen Pfad (kein Ausbrechen aus der Wurzel) und zerlegt ihn."""
    parts = [p for p in (rel or "").split("/") if p]
    if not parts or "\x00" in rel or any(p in (".", "..") for p in parts):
        raise StorageError(400, "ungültiger Pfad")
    if any(p.startswith("_") for p in parts[:-1]):
        raise StorageError(400, "Unterstrich-Ordner sind nicht erlaubt")
    return parts


def source_sha(meta_json: str | None) -> str | None:
    """``source_sha256`` aus dem meta-Attribut einer abgelegten Datei."""
    try:
        return json.loads(meta_json).get("source_sha256") if meta_json else None
    except (ValueError, AttributeError):
        return None


class MetaStore:
    """Tags und Attribute je Datei, für Ablagen ohne eigene Metadaten."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
        self.conn.execute("CREATE TABLE IF NOT EXISTS files (key TEXT PRIMARY KEY, data TEXT NOT NULL)")
        self.conn.commit()

    def get(self, key: str) -> dict:
        with self._lock:
            row = self.conn.execute("SELECT data FROM files WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else {}

    def set(self, key: str, data: dict) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO files(key,data) VALUES(?,?)",
                              (key, json.dumps(data, ensure_ascii=False)))
            self.conn.commit()

    def drop(self, key: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM files WHERE key=?", (key,))
            self.conn.commit()

    def close(self) -> None:
        self.conn.close()
