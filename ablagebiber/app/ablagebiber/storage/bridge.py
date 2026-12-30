"""Ablage in iCloud Drive oder OneDrive: Client für die Ablagebiber-Bridge auf einem Mac oder Windows-PC.

Die Bridge kapselt nur, was HA nicht kann: iCloud-Dateizugriff, Finder-Tags,
xattrs und iWork-Export.
"""
from __future__ import annotations

import hashlib
import json
import logging
from typing import Any
from urllib.parse import quote

import aiohttp

from .base import StorageError

log = logging.getLogger(__name__)


class Bridge:
    kind = "mac_bridge"

    def __init__(self, base_url: str, token: str, timeout_s: int = 120):
        self.base = (base_url or "http://bridge-nicht-konfiguriert.invalid").rstrip("/")
        self.token = token
        self.timeout = aiohttp.ClientTimeout(total=timeout_s)
        self._session: aiohttp.ClientSession | None = None

    async def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"Authorization": f"Bearer {self.token}"}, timeout=self.timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _json(self, method: str, path: str, **kw: Any) -> Any:
        s = await self.session()
        async with s.request(method, self.base + path, **kw) as r:
            body = await r.read()
            if r.status >= 400:
                raise StorageError(r.status, body.decode("utf-8", "replace")[:500])
            return json.loads(body or b"{}")

    async def health(self) -> dict:
        data = await self._json("GET", "/v1/health")
        if not data.get("ok") or "roots" not in data:  # ohne gültiges Token nur ein Lebenszeichen
            raise StorageError(503, "Ordner auf dem Rechner mit der Bridge fehlen oder das Token ist falsch")
        return data

    async def list(self, root: str, with_meta: bool = True, fill_sha: bool = False) -> list[dict]:
        """``fill_sha`` lässt die Bridge fehlende Prüfsummen als xattr nachtragen (nur im Live-Modus)."""
        params = {"root": root, "with_meta": "1" if with_meta else "0"}
        if fill_sha:
            params["fill_sha"] = "1"
        data = await self._json("GET", "/v1/list", params=params)
        return data.get("files", [])

    async def read(self, root: str, path: str) -> bytes:
        s = await self.session()
        async with s.get(self.base + "/v1/file", params={"root": root, "path": path}) as r:
            if r.status >= 400:
                raise StorageError(r.status, (await r.text())[:500])
            return await r.read()

    async def write(self, root: str, path: str, data: bytes, tags: list[str] | None = None,
                    xattrs: dict[str, str] | None = None) -> dict:
        """Schreibt nie über vorhandene Dateien; die Bridge prüft die Prüfsumme vor dem Umbenennen."""
        s = await self.session()
        headers = {
            "Content-Type": "application/octet-stream",
            "X-Ablagebiber-SHA256": hashlib.sha256(data).hexdigest(),
            "X-Ablagebiber-Tags": quote(json.dumps(tags or [], ensure_ascii=False)),
            "X-Ablagebiber-Xattrs": quote(json.dumps(xattrs or {}, ensure_ascii=False)),
        }
        params = {"root": root, "path": path}
        async with s.put(self.base + "/v1/file", params=params, data=data, headers=headers) as r:
            body = await r.read()
            if r.status >= 400:
                raise StorageError(r.status, body.decode("utf-8", "replace")[:500])
            return json.loads(body)

    async def tags(self, root: str, path: str, add: list[str] | None = None,
                   remove: list[str] | None = None) -> list[str]:
        add = [t + "\n6" if t == "Nicht verarbeitbar" else t for t in add or []]  # 6 = rot im Finder
        d = await self._json("POST", "/v1/tags", json={"root": root, "path": path,
                                                       "add": add or [], "remove": remove or []})
        return d.get("tags", [])

    async def set_xattrs(self, root: str, path: str, values: dict[str, str]) -> None:
        await self._json("POST", "/v1/xattrs", json={"root": root, "path": path, "set": values})

    async def delete(self, root: str, path: str, expect_sha256: str | None,
                     keep_copies: list[dict]) -> dict:
        """Löscht nur, wenn jede genannte Kopie nachweislich existiert."""
        return await self._json("POST", "/v1/delete", json={
            "root": root, "path": path, "expect_sha256": expect_sha256, "keep_copies": keep_copies})

    async def move(self, root: str, path: str, dst_root: str, dst_path: str, tags: list[str] | None = None,
                   xattrs: dict[str, str] | None = None) -> dict:
        """Verschiebt (z. B. ein iWork-Paket) vom Eingang nach Unterlagen, nie überschreibend."""
        return await self._json("POST", "/v1/move", json={
            "root": root, "path": path, "dst_root": dst_root, "dst_path": dst_path,
            "tags": tags or [], "xattrs": xattrs or {}})

    async def cleanup(self, root: str = "inbox") -> dict:
        return await self._json("POST", "/v1/cleanup", json={"root": root})

    async def convert_office(self, root: str, path: str) -> bytes:
        s = await self.session()
        async with s.post(self.base + "/v1/convert/office", json={"root": root, "path": path},
                          timeout=aiohttp.ClientTimeout(total=300)) as r:
            if r.status >= 400:
                raise StorageError(r.status, (await r.text())[:500])
            return await r.read()
