"""Ablage in Google Drive (Drive API v3, ohne zusätzliche Bibliotheken).

Anmeldung: eigener OAuth-Client vom Typ „Desktop-App“, Ablauf mit PKCE. Der Nutzer
öffnet die Anmeldeseite, bestätigt und kopiert die Adresse der Weiterleitung ins Panel.
Der Refresh-Token liegt nur in /data.

Tags stehen in der Dateibeschreibung („Ablagebiber-Tags: …“), Attribute in der
App-Datenbank. Gelöscht wird in den Drive-Papierkorb, nur mit nachgewiesener Kopie.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import aiohttp

from .base import SUPPORTED, XATTR_PREFIX, MetaStore, StorageError, source_sha, split_path

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
SCOPE = "https://www.googleapis.com/auth/drive"
REDIRECT = "http://127.0.0.1:8766/"  # nicht der Port der Mac-Bridge
FOLDER_MIME = "application/vnd.google-apps.folder"
# Google-eigene Formate erscheinen mit dieser Endung und werden als PDF exportiert.
NATIVE = {"application/vnd.google-apps.document": ".docx",
          "application/vnd.google-apps.spreadsheet": ".xlsx",
          "application/vnd.google-apps.presentation": ".pptx"}
CONVERT = {".doc": "application/vnd.google-apps.document", ".docx": "application/vnd.google-apps.document",
           ".xls": "application/vnd.google-apps.spreadsheet", ".xlsx": "application/vnd.google-apps.spreadsheet",
           ".ppt": "application/vnd.google-apps.presentation", ".pptx": "application/vnd.google-apps.presentation"}
TAG_PREFIX = "Ablagebiber-Tags:"
CONVERT_COPY = "ablagebiber-umwandlung"
FIELDS = "id,name,mimeType,size,sha256Checksum,modifiedTime,description,parents"


def tags_from(description: str | None) -> list[str]:
    for line in (description or "").splitlines():
        if line.startswith(TAG_PREFIX):
            return [t.strip() for t in line[len(TAG_PREFIX):].split(",") if t.strip()]
    return []


def with_tags(description: str | None, tags: list[str]) -> str:
    rest = [x for x in (description or "").splitlines() if not x.startswith(TAG_PREFIX)]
    if tags:
        rest.append(f"{TAG_PREFIX} {', '.join(tags)}")
    return "\n".join(rest)


def _q(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class GoogleDriveStorage:
    kind = "google_drive"

    def __init__(self, client_id: str, client_secret: str, inbox_folder: str, archive_folder: str,
                 data_dir: Path, api: str = API, upload: str = UPLOAD, token_url: str = TOKEN_URL):
        self.client_id, self.client_secret = client_id, client_secret
        self.folders = {"inbox": inbox_folder, "unterlagen": archive_folder}
        self.api, self.upload, self.token_url = api, upload, token_url
        self.token_file = Path(data_dir) / "google_token.json"
        self.meta = MetaStore(Path(data_dir) / "storage.db")
        self._session: aiohttp.ClientSession | None = None
        self._access = ("", 0.0)
        self._files: dict[str, dict[str, dict]] = {"inbox": {}, "unterlagen": {}}
        self._root_ids: dict[str, str] = {}
        self._pkce: tuple[str, str] | None = None  # (verifier, state)
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self.meta.close()

    async def _s(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300))
        return self._session

    # -- Anmeldung ----------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self.token_file.exists()

    def auth_url(self) -> str:
        if not self.client_id or not self.client_secret:
            raise StorageError(400, "Google Client-ID und Client-Secret in der App-Konfiguration eintragen")
        verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
        self._pkce = (verifier, state)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return AUTH_URL + "?" + urlencode({
            "client_id": self.client_id, "redirect_uri": REDIRECT, "response_type": "code", "scope": SCOPE,
            "access_type": "offline", "prompt": "consent", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256"})

    async def connect(self, redirected: str) -> None:
        """Nimmt die kopierte Adresse ``http://127.0.0.1:8766/?code=…&state=…`` entgegen."""
        if not self._pkce:
            raise StorageError(400, "Bitte zuerst die Anmeldeseite öffnen")
        query = parse_qs(urlparse((redirected or "").strip()).query)
        code, state = (query.get("code") or [""])[0], (query.get("state") or [""])[0]
        if not code or state != self._pkce[1]:
            raise StorageError(400, "Die Adresse passt nicht zur letzten Anmeldung")
        data = await self._token({"grant_type": "authorization_code", "code": code,
                                  "code_verifier": self._pkce[0], "redirect_uri": REDIRECT})
        if not data.get("refresh_token"):
            raise StorageError(400, "Google hat keinen Refresh-Token geliefert")
        fd = os.open(self.token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"refresh_token": data["refresh_token"]}, f)
        self._access = (data.get("access_token", ""), time.time() + int(data.get("expires_in", 0)) - 60)
        self._pkce = None

    async def _token(self, form: dict) -> dict:
        s = await self._s()
        async with s.post(self.token_url, data=form | {"client_id": self.client_id,
                                                       "client_secret": self.client_secret}) as r:
            if r.status >= 400:
                raise StorageError(401, f"Google-Anmeldung abgelehnt (HTTP {r.status}), bitte neu verbinden")
            return await r.json()

    async def _bearer(self) -> dict:
        if time.time() >= self._access[1]:
            if not self.connected:
                raise StorageError(401, "Google Drive ist noch nicht verbunden (Panel → Werkzeuge)")
            refresh = json.loads(self.token_file.read_text())["refresh_token"]
            data = await self._token({"grant_type": "refresh_token", "refresh_token": refresh})
            self._access = (data["access_token"], time.time() + int(data.get("expires_in", 3600)) - 60)
        return {"Authorization": f"Bearer {self._access[0]}"}

    async def _call(self, method: str, url: str, raw: bool = False, **kw):
        s = await self._s()
        headers = (await self._bearer()) | kw.pop("headers", {})
        async with s.request(method, url, headers=headers, **kw) as r:
            body = await r.read()
            if r.status >= 400:
                raise StorageError(r.status, body[:300].decode("utf-8", "replace"))
            return body if raw else json.loads(body or b"{}")

    # -- Ordner -------------------------------------------------------------
    async def _children(self, folder_id: str, name: str | None = None) -> list[dict]:
        q = f"'{_q(folder_id)}' in parents and trashed=false"
        if name is not None:
            q += f" and name='{_q(name)}'"
        out, token = [], None
        while True:
            params = {"q": q, "pageSize": "1000", "orderBy": "createdTime", "fields": f"nextPageToken,files({FIELDS})"}
            if token:
                params["pageToken"] = token
            data = await self._call("GET", f"{self.api}/files", params=params)
            out += data.get("files", [])
            token = data.get("nextPageToken")
            if not token:
                return out

    async def _folder(self, parent: str, name: str) -> str:
        for f in await self._children(parent, name):
            if f["mimeType"] == FOLDER_MIME:
                return f["id"]
        return (await self._call("POST", f"{self.api}/files", json={
            "name": name, "mimeType": FOLDER_MIME, "parents": [parent]}))["id"]

    async def _root_id(self, root: str) -> str:
        if root not in self.folders:
            raise StorageError(400, f"unbekannte Wurzel {root}")
        if root not in self._root_ids:
            current = "root"
            for part in split_path(self.folders[root]):
                current = await self._folder(current, part)
            self._root_ids[root] = current
        return self._root_ids[root]

    async def _walk(self, root: str) -> dict[str, dict]:
        inbox_id = await self._root_id("inbox")
        found: dict[str, dict] = {}
        todo = [(await self._root_id(root), "")]
        while todo:
            folder, prefix = todo.pop()
            for f in await self._children(folder):
                name = f["name"].replace("/", "-")
                if name.startswith(".") or name == CONVERT_COPY:
                    continue
                if f["mimeType"] == FOLDER_MIME:
                    if not name.startswith("_") and not (root != "inbox" and f["id"] == inbox_id):
                        todo.append((f["id"], prefix + name + "/"))
                    continue
                ext = NATIVE.get(f["mimeType"])
                if ext:
                    name += ext
                elif f["mimeType"].startswith("application/vnd.google-apps."):
                    continue  # Verknüpfungen, Formulare usw.
                path, n = prefix + name, 2
                while path in found:  # Drive erlaubt gleiche Namen
                    stem, dot, suffix = name.rpartition(".")
                    path = prefix + (f"{stem} ({n}).{suffix}" if dot else f"{name} ({n})")
                    n += 1
                found[path] = f
        self._files[root] = found
        return found

    async def _file(self, root: str, path: str) -> dict:
        split_path(path)
        f = self._files.get(root, {}).get(path)
        if f is None:
            f = (await self._walk(root)).get(path)
        if f is None:
            raise StorageError(404, "nicht gefunden")
        return f

    async def _fresh(self, root: str, path: str) -> dict | None:
        """Aktueller Stand einer Datei; None, wenn sie fehlt oder im Papierkorb liegt."""
        try:
            f = await self._file(root, path)
            now = await self._call("GET", f"{self.api}/files/{f['id']}", params={"fields": FIELDS + ",trashed"})
        except StorageError as e:
            if e.status == 404:
                return None
            raise
        return None if now.get("trashed") else now

    # -- Schnittstelle -------------------------------------------------------
    async def health(self) -> dict:
        inbox, archive = (split_path(self.folders[r]) for r in ("inbox", "unterlagen"))
        if archive[:len(inbox)] == inbox:
            raise StorageError(400, "Die Ablage darf nicht der Eingang sein oder in ihm liegen")
        await self._root_id("inbox")
        await self._root_id("unterlagen")
        await self._call("GET", f"{self.api}/about", params={"fields": "user(permissionId)"})
        return {"ok": True, "kind": self.kind}

    async def list(self, root: str, with_meta: bool = True, fill_sha: bool = False) -> list[dict]:
        out = []
        for path, f in (await self._walk(root)).items():
            native = f["mimeType"] in NATIVE
            if root != "inbox" and Path(path).suffix.lower() not in SUPPORTED:
                continue
            mtime = datetime.fromisoformat(f["modifiedTime"].replace("Z", "+00:00")).timestamp()
            item = {"path": path, "downloaded": True, "size": int(f.get("size") or 0), "mtime": mtime,
                    "tags": tags_from(f.get("description"))}
            if native:
                item["package"] = True
            if with_meta:
                x = dict(self.meta.get(f["id"]).get("xattrs", {}))
                if f.get("sha256Checksum"):
                    x.setdefault(XATTR_PREFIX + "sha256", f["sha256Checksum"])
                item["xattrs"] = x
            out.append(item)
        return out

    async def read(self, root: str, path: str) -> bytes:
        f = await self._file(root, path)
        return await self._call("GET", f"{self.api}/files/{f['id']}", raw=True, params={"alt": "media"})

    async def write(self, root: str, path: str, data: bytes, tags: list[str] | None = None,
                    xattrs: dict[str, str] | None = None) -> dict:
        parts = split_path(path)
        if Path(parts[-1]).suffix.lower() not in SUPPORTED:
            raise StorageError(415, "Dateiendung nicht erlaubt")
        async with self._lock:
            folder = await self._root_id(root)
            for part in parts[:-1]:
                folder = await self._folder(folder, part)
            taken = {f["name"].lower() for f in await self._children(folder)}
            name, n, p = parts[-1], 2, Path(parts[-1])
            while name.lower() in taken:  # nie doppelt
                name = f"{p.stem} ({n}){p.suffix}"
                n += 1
            meta = {"name": name, "parents": [folder], "description": with_tags("", tags or [])}
            boundary = "ablagebiber-" + secrets.token_hex(16)
            body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
                    f"{json.dumps(meta)}\r\n--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n"
                    ).encode() + data + f"\r\n--{boundary}--".encode()
            f = await self._call("POST", f"{self.upload}/files", data=body,
                                 params={"uploadType": "multipart", "fields": FIELDS},
                                 headers={"Content-Type": f"multipart/related; boundary={boundary}"})
        final = "/".join([*parts[:-1], name])
        self._files[root][final] = f
        self.meta.set(f["id"], {"xattrs": {k: v for k, v in (xattrs or {}).items() if k.startswith(XATTR_PREFIX)}})
        return {"path": final, "sha256": f.get("sha256Checksum"), "tags": tags or [], "tags_ok": True}

    async def _patch(self, file_id: str, body: dict, **params) -> dict:
        return await self._call("PATCH", f"{self.api}/files/{file_id}", json=body,
                                params={"fields": FIELDS} | params)

    async def tags(self, root: str, path: str, add: list[str] | None = None,
                   remove: list[str] | None = None) -> list[str]:
        f = await self._fresh(root, path)
        if f is None:
            raise StorageError(404, "nicht gefunden")
        add = [t.split("\n")[0] for t in add or []]
        cur = [t for t in tags_from(f.get("description")) if t not in set(remove or [])]
        cur += [t for t in add if t not in cur]
        self._files[root][path] = await self._patch(f["id"], {"description": with_tags(f.get("description"), cur)})
        return cur

    async def set_xattrs(self, root: str, path: str, values: dict[str, str]) -> None:
        if any(not k.startswith(XATTR_PREFIX) for k in values):
            raise StorageError(400, f"nur {XATTR_PREFIX}* erlaubt")
        f = await self._file(root, path)
        self.meta.set(f["id"], {"xattrs": self.meta.get(f["id"]).get("xattrs", {}) | values})

    async def delete(self, root: str, path: str, expect_sha256: str | None, keep_copies: list[dict]) -> dict:
        if not keep_copies or any(not k.get("sha256") for k in keep_copies):
            raise StorageError(400, "Löschen nur mit nachgewiesener Kopie")
        f = await self._fresh(root, path)
        if f is None:
            return {"deleted": False, "reason": "Datei existiert nicht mehr"}
        own = f.get("sha256Checksum")
        if not own or (expect_sha256 and own != expect_sha256):
            return {"deleted": False, "reason": "Datei hat sich geändert"}
        for k in keep_copies:
            kf = await self._fresh(k.get("root", ""), k.get("path", ""))
            if kf is None:
                return {"deleted": False, "reason": f"Kopie fehlt: {k.get('path')}"}
            if kf["id"] == f["id"]:
                raise StorageError(400, "Kopie und Ziel sind dieselbe Datei")
            if kf.get("sha256Checksum") != k["sha256"]:
                return {"deleted": False, "reason": f"Prüfsumme der Kopie weicht ab: {k.get('path')}"}
            if k["sha256"] != own and source_sha(self.meta.get(kf["id"]).get("xattrs", {})
                                                 .get(XATTR_PREFIX + "meta")) != own:
                return {"deleted": False, "reason": f"Kopie gehört nicht zu dieser Datei: {k.get('path')}"}
        await self._patch(f["id"], {"trashed": True})
        self._files[root].pop(path, None)
        return {"deleted": True, "trash": "Google-Drive-Papierkorb"}

    async def move(self, root: str, path: str, dst_root: str, dst_path: str, tags: list[str] | None = None,
                   xattrs: dict[str, str] | None = None) -> dict:
        if root != "inbox":
            raise StorageError(400, "nur aus dem Eingang")
        f = await self._file(root, path)
        parts = split_path(dst_path)
        native = f["mimeType"] in NATIVE
        async with self._lock:
            folder = await self._root_id(dst_root)
            for part in parts[:-1]:
                folder = await self._folder(folder, part)
            name = Path(parts[-1]).stem if native else parts[-1]
            moved = await self._patch(f["id"], {"name": name, "description": with_tags(f.get("description"), tags or [])},
                                      addParents=folder, removeParents=",".join(f.get("parents", [])))
        self._files[root].pop(path, None)
        self._files[dst_root][dst_path] = moved
        self.meta.set(f["id"], {"xattrs": dict(xattrs or {})})
        return {"path": dst_path, "moved": True}

    async def cleanup(self, root: str = "inbox") -> dict:
        if root != "inbox":
            raise StorageError(400, "nur im Eingang")
        removed: list[str] = []

        async def visit(folder: str, prefix: str) -> bool:
            empty = True
            for f in await self._children(folder):
                if f["mimeType"] == FOLDER_MIME and await visit(f["id"], prefix + f["name"] + "/"):
                    await self._patch(f["id"], {"trashed": True})
                    removed.append(prefix + f["name"])
                else:
                    empty = False
            return empty

        await visit(await self._root_id("inbox"), "")
        return {"removed": removed}

    async def convert_office(self, root: str, path: str) -> bytes:
        f = await self._file(root, path)
        pdf = {"mimeType": "application/pdf"}
        if f["mimeType"] in NATIVE:
            return await self._call("GET", f"{self.api}/files/{f['id']}/export", raw=True, params=pdf)
        target = CONVERT.get(Path(path).suffix.lower())
        if not target:
            raise StorageError(415, "Dieses Format kann Google Drive nicht umwandeln")
        copy = await self._call("POST", f"{self.api}/files/{f['id']}/copy",
                                json={"mimeType": target, "name": CONVERT_COPY})
        try:
            return await self._call("GET", f"{self.api}/files/{copy['id']}/export", raw=True, params=pdf)
        finally:
            try:
                await self._call("DELETE", f"{self.api}/files/{copy['id']}", raw=True)  # eigene Hilfskopie
            except (StorageError, aiohttp.ClientError, asyncio.TimeoutError) as e:
                log.warning("Hilfskopie „%s“ in Google Drive nicht gelöscht: %s", CONVERT_COPY, type(e).__name__)
