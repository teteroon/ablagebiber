"""Ablage in einem Ordner von Home Assistant (/share oder /media).

Tags und Attribute liegen in der App-Datenbank. Gelöscht wird nie endgültig, sondern in
den Papierkorb neben der Ablage verschoben, und nur mit nachgewiesener Kopie.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

from .base import SUPPORTED, XATTR_PREFIX, MetaStore, StorageError, source_sha, split_path

log = logging.getLogger(__name__)

# Außerhalb dieser Verzeichnisse legt die App nichts an.
ALLOWED_BASES = ("/share", "/media")
TRASH_NAME = "Ablagebiber-Papierkorb"
IGNORED_NAMES = {"thumbs.db", "desktop.ini"}


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class LocalStorage:
    kind = "local"

    def __init__(self, inbox: str, archive: str, data_dir: Path, bases: tuple[str, ...] = ALLOWED_BASES):
        self.roots = {"inbox": Path(inbox), "unterlagen": Path(archive)}
        self.bases = tuple(Path(b).resolve() for b in bases)
        self.trash = Path(archive).parent / TRASH_NAME
        self.meta = MetaStore(Path(data_dir) / "storage.db")
        self._write_lock = threading.Lock()

    async def close(self) -> None:
        self.meta.close()

    # -- Pfade ------------------------------------------------------------
    def _root(self, name: str) -> Path:
        if name not in self.roots:
            raise StorageError(400, f"unbekannte Wurzel {name}")
        root = self.roots[name].resolve()
        if not any(b in root.parents for b in self.bases):
            # Auch /share und /media selbst nicht: der Papierkorb läge sonst außerhalb der Volumes.
            raise StorageError(400, f"Ordner {root} muss ein Unterordner von /share oder /media sein")
        return root

    def _path(self, root: str, rel: str) -> Path:
        base = self._root(root)
        p = base.joinpath(*split_path(rel))
        if base not in p.resolve().parents:
            raise StorageError(400, "Pfad außerhalb der Wurzel")
        return p

    def _key(self, p: Path) -> str:
        return str(p)

    def _record(self, p: Path) -> dict:
        """Gespeicherte Tags/Attribute; verfallen, wenn die Datei ausgetauscht wurde."""
        rec = self.meta.get(self._key(p))
        if rec and p.exists() and rec.get("size") != p.stat().st_size:
            return {}
        return rec

    def _save(self, p: Path, tags: list[str], xattrs: dict[str, str]) -> None:
        self.meta.set(self._key(p), {"size": p.stat().st_size, "tags": tags, "xattrs": xattrs})

    # -- Schnittstelle -----------------------------------------------------
    async def health(self) -> dict:
        def run():
            inbox, archive = self._root("inbox"), self._root("unterlagen")
            if inbox == archive or inbox in archive.parents:
                raise StorageError(400, "Die Ablage darf nicht der Eingang sein oder in ihm liegen")
            trash = self.trash.resolve()
            if trash == inbox or inbox in trash.parents:
                raise StorageError(400, "Der Eingang darf den Papierkorb neben der Ablage nicht enthalten")
            for folder in (inbox, archive):
                folder.mkdir(parents=True, exist_ok=True)
            return {"ok": True, "kind": self.kind}
        return await asyncio.to_thread(run)

    async def list(self, root: str, with_meta: bool = True, fill_sha: bool = False) -> list[dict]:
        return await asyncio.to_thread(self._list, root, with_meta, fill_sha)

    def _list(self, root: str, with_meta: bool, fill_sha: bool) -> list[dict]:
        base = self._root(root)
        inbox = self._root("inbox")
        out = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if not d.startswith((".", "_")) and d != TRASH_NAME
                           and not (root != "inbox" and Path(dirpath, d).resolve() == inbox)]
            for fn in filenames:
                p = Path(dirpath, fn)
                if fn.lower() in IGNORED_NAMES:
                    continue
                try:
                    str(p).encode("utf-8")
                except UnicodeEncodeError:
                    # z. B. Umlaute in alter Kodierung: eine solche Datei darf nicht den Eingang blockieren.
                    log.warning("Dateiname ohne gültiges UTF-8 übersprungen: %r", fn)
                    continue
                if fn.startswith(".") or p.is_symlink() or (root != "inbox" and p.suffix.lower() not in SUPPORTED):
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue  # gerade verschoben oder gelöscht
                rec = self._record(p)
                item = {"path": str(p.relative_to(base)), "downloaded": True, "size": st.st_size,
                        "mtime": st.st_mtime, "tags": rec.get("tags", [])}
                if with_meta:
                    x = dict(rec.get("xattrs", {}))
                    if fill_sha and not x.get(XATTR_PREFIX + "sha256"):
                        x[XATTR_PREFIX + "sha256"] = sha256_file(p)
                        self._save(p, item["tags"], x)
                    item["xattrs"] = x
                out.append(item)
        return out

    async def read(self, root: str, path: str) -> bytes:
        p = self._path(root, path)
        if not p.is_file():
            raise StorageError(404, "nicht gefunden")
        return await asyncio.to_thread(p.read_bytes)

    async def write(self, root: str, path: str, data: bytes, tags: list[str] | None = None,
                    xattrs: dict[str, str] | None = None) -> dict:
        return await asyncio.to_thread(self._write, root, path, data, tags or [], xattrs or {})

    @staticmethod
    def _free(p: Path) -> Path:
        final, n = p, 2
        while final.exists():
            final = p.with_name(f"{p.stem} ({n}){p.suffix}")
            n += 1
        return final

    def _write(self, root, path, data, tags, xattrs) -> dict:
        p = self._path(root, path)
        if p.suffix.lower() not in SUPPORTED:
            raise StorageError(415, "Dateiendung nicht erlaubt")
        with self._write_lock:
            p.parent.mkdir(parents=True, exist_ok=True)
            final = self._free(p)  # nie überschreiben
            fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".ab-", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                os.chmod(tmp, 0o644)
                os.replace(tmp, final)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        self._save(final, tags, {k: v for k, v in xattrs.items() if k.startswith(XATTR_PREFIX)})
        return {"path": str(final.relative_to(self._root(root))), "sha256": sha256_file(final),
                "tags": tags, "tags_ok": True}

    async def tags(self, root: str, path: str, add: list[str] | None = None,
                   remove: list[str] | None = None) -> list[str]:
        p = self._path(root, path)
        if not p.is_file():
            raise StorageError(404, "nicht gefunden")
        rec = self._record(p)
        add = [t.split("\n")[0] for t in add or []]  # Farbangaben („Name\n6“) kennt nur der Finder
        cur = [t for t in rec.get("tags", []) if t.split("\n")[0] not in set(remove or [])]
        cur += [t for t in add if t not in cur]
        self._save(p, cur, rec.get("xattrs", {}))
        return cur

    async def set_xattrs(self, root: str, path: str, values: dict[str, str]) -> None:
        p = self._path(root, path)
        if any(not k.startswith(XATTR_PREFIX) for k in values):
            raise StorageError(400, f"nur {XATTR_PREFIX}* erlaubt")
        rec = self._record(p)
        self._save(p, rec.get("tags", []), rec.get("xattrs", {}) | values)

    async def delete(self, root: str, path: str, expect_sha256: str | None, keep_copies: list[dict]) -> dict:
        return await asyncio.to_thread(self._delete, root, path, expect_sha256, keep_copies)

    def _delete(self, root, path, expect_sha256, keep_copies) -> dict:
        p = self._path(root, path)
        if not keep_copies or any(not k.get("sha256") for k in keep_copies):
            raise StorageError(400, "Löschen nur mit nachgewiesener Kopie")
        if not p.is_file():
            return {"deleted": False, "reason": "Datei existiert nicht mehr"}
        own = sha256_file(p)
        if expect_sha256 and own != expect_sha256:
            return {"deleted": False, "reason": "Datei hat sich geändert"}
        for k in keep_copies:
            kp = self._path(k.get("root", ""), k.get("path", ""))
            if not kp.is_file():
                return {"deleted": False, "reason": f"Kopie fehlt: {k.get('path')}"}
            if os.path.samefile(kp, p):
                raise StorageError(400, "Kopie und Ziel sind dieselbe Datei")
            k_sha = sha256_file(kp)
            if k_sha != k["sha256"]:
                return {"deleted": False, "reason": f"Prüfsumme der Kopie weicht ab: {k.get('path')}"}
            if k_sha != own and source_sha(self._record(kp).get("xattrs", {}).get(XATTR_PREFIX + "meta")) != own:
                return {"deleted": False, "reason": f"Kopie gehört nicht zu dieser Datei: {k.get('path')}"}
        day = self.trash / time.strftime("%Y-%m-%d")
        day.mkdir(parents=True, exist_ok=True)
        target = self._free(day / p.name)
        shutil.move(str(p), str(target))
        self.meta.drop(self._key(p))
        return {"deleted": True, "trash": str(target)}

    async def move(self, root: str, path: str, dst_root: str, dst_path: str, tags: list[str] | None = None,
                   xattrs: dict[str, str] | None = None) -> dict:
        if root != "inbox":
            raise StorageError(400, "nur aus dem Eingang")
        src, dst = self._path(root, path), self._path(dst_root, dst_path)
        if not src.is_file():
            raise StorageError(404, "nicht gefunden")
        if src.suffix.lower() != dst.suffix.lower():
            raise StorageError(400, "Endung muss gleich bleiben")
        with self._write_lock:
            dst.parent.mkdir(parents=True, exist_ok=True)
            final = self._free(dst)
            shutil.move(str(src), str(final))
        self.meta.drop(self._key(src))
        self._save(final, list(tags or []), dict(xattrs or {}))
        return {"path": str(final.relative_to(self._root(dst_root))), "moved": True}

    async def cleanup(self, root: str = "inbox") -> dict:
        if root != "inbox":
            raise StorageError(400, "nur im Eingang")
        base, removed = self._root(root), []
        for dirpath, _, _ in os.walk(base, topdown=False):
            d = Path(dirpath)
            try:
                if d == base or any(d.iterdir()):
                    continue
                d.rmdir()
            except OSError as e:
                log.debug("Leerer Ordner bleibt: %s", e)
                continue
            removed.append(str(d.relative_to(base)))
        return {"removed": removed}

    async def convert_office(self, root: str, path: str) -> bytes:
        raise StorageError(415, "Office-Dateien brauchen Google Drive, OneDrive oder die Mac-Bridge")
