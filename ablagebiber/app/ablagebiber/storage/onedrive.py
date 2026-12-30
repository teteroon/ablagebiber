"""Ablage in OneDrive (Microsoft Graph v1.0, ohne zusätzliche Bibliotheken).

Anmeldung: eigene App-Registrierung als öffentlicher Client, Ablauf mit Gerätecode. Der
Nutzer öffnet die Seite von Microsoft und gibt den Code aus dem Panel ein. Ein Secret gibt
es nicht. Der Refresh-Token liegt nur in /data und wird bei jeder Erneuerung ersetzt.

OneDrive nennt keine SHA-256, sondern nur quickXorHash. Die App rechnet beide Werte selbst
aus dem Dateiinhalt und merkt sich die SHA-256 zum quickXorHash. Passt der nicht mehr, lädt
sie die Datei neu. Tags und Attribute liegen in der App-Datenbank, denn eine Beschreibung
kennt nur das private OneDrive. Gelöscht wird in den Papierkorb von OneDrive, nur mit
nachgewiesener Kopie.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import aiohttp
from yarl import URL

from .base import SUPPORTED, XATTR_PREFIX, MetaStore, StorageError, source_sha, split_path

log = logging.getLogger(__name__)

LOGIN = "https://login.microsoftonline.com"
API = "https://graph.microsoft.com/v1.0"
SCOPE = "Files.ReadWrite offline_access"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
FIELDS = "id,name,size,eTag,cTag,file,folder,package,remoteItem,lastModifiedDateTime,parentReference"
CONVERT = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"}
MAX_SIZE = 250 * 1000 * 1000  # Grenze von Graph für einen einfachen Upload
MAX_FILL = 50  # so viele fehlende Prüfsummen je Durchlauf nachtragen, jede kostet einen Download
MAX_WAIT = 60  # längere Wartezeiten von Microsoft überlassen wir dem nächsten Durchlauf
FOLDER_REST = 600  # leere Ordner im Eingang erst nach dieser Ruhezeit aufräumen
X_SHA = XATTR_PREFIX + "sha256"
IGNORED_NAMES = {"thumbs.db", "desktop.ini"}
RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d|\.lock|desktop\.ini)")
HINTS = {  # Fehlernummern der Microsoft-Anmeldung
    "AADSTS7000218": "In der App-Registrierung „Öffentliche Clientflows zulassen“ einschalten",
    "AADSTS700016": "Diese Client-ID kennt Microsoft nicht. Prüfe onedrive_client_id und onedrive_tenant",
    "AADSTS9002331": "Diese App ist nur für private Konten. Setze onedrive_tenant auf consumers",
    "AADSTS9002346": "Diese App ist nur für private Konten. Setze onedrive_tenant auf consumers",
    "AADSTS50059": "Prüfe onedrive_tenant",
    "AADSTS90002": "Prüfe onedrive_tenant",
}


def quickxor(data: bytes) -> str:
    """quickXorHash nach Microsofts Beschreibung: Byte i wird um i*11 Bit rotiert (mod 160) verknüpft."""
    folded = 0
    for i in range(0, len(data), 160):  # nach 160 Bytes wiederholt sich die Verschiebung
        folded ^= int.from_bytes(data[i:i + 160], "little")
    acc = 0
    for i, b in enumerate(folded.to_bytes(160, "little")):
        acc ^= b << (i * 11 % 160)
    acc = (acc & (1 << 160) - 1) ^ (acc >> 160)
    return base64.b64encode((acc ^ len(data) << 96).to_bytes(20, "little")).decode()


def hashes(data: bytes) -> tuple[str, str]:
    return quickxor(data), hashlib.sha256(data).hexdigest()


def clean_name(name: str) -> str:
    """Was OneDrive in Namen ablehnt, vorher ersetzen."""
    name = re.sub(r'["*:<>?/\\|\x00-\x1f]', "-", name).replace("_vti_", "-")
    name = re.sub(r"^~\$", "", name.strip()).strip().rstrip(".")
    if not name:
        raise StorageError(400, "ungültiger Name")
    stem, dot, ext = name.partition(".")
    return f"{stem}-{dot}{ext}" if RESERVED.fullmatch(stem) or RESERVED.fullmatch(name) else name


def _quick(item: dict) -> str:
    return ((item.get("file") or {}).get("hashes") or {}).get("quickXorHash") or ""


def _time(item: dict) -> float:
    return datetime.fromisoformat(item["lastModifiedDateTime"].replace("Z", "+00:00")).timestamp()


class OneDriveStorage:
    kind = "onedrive"

    def __init__(self, client_id: str, tenant: str, inbox_folder: str, archive_folder: str, data_dir: Path,
                 api: str = API, login: str = LOGIN):
        self.client_id, self.tenant = client_id.strip(), (tenant or "consumers").strip()
        self.folders = {"inbox": inbox_folder, "unterlagen": archive_folder}
        self.api, self.login = api, login
        self.token_file = Path(data_dir) / "onedrive_token.json"
        self.meta = MetaStore(Path(data_dir) / "storage.db")
        self._session: aiohttp.ClientSession | None = None
        self._access = ("", 0.0)
        self._files: dict[str, dict[str, dict]] = {"inbox": {}, "unterlagen": {}}
        self._root_ids: dict[str, str] = {}
        self._device: dict | None = None  # laufende Anmeldung
        self._lock = asyncio.Lock()
        self._auth_lock = asyncio.Lock()

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self.meta.close()

    async def _s(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            # Signierte Download-Adressen unverändert aufrufen
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600, sock_connect=30),
                                                  requote_redirect_url=False)
        return self._session

    # -- Anmeldung ----------------------------------------------------------
    def _saved(self) -> str:
        """Gespeicherter Refresh-Token; leer, wenn er zu einer anderen App-Registrierung gehört."""
        try:
            d = json.loads(self.token_file.read_text())
            return d["refresh_token"] if (d["client_id"], d["tenant"]) == (self.client_id, self.tenant) else ""
        except (OSError, ValueError, KeyError, TypeError):
            return ""

    @property
    def connected(self) -> bool:
        return bool(self._saved())

    async def start_login(self) -> dict:
        """Gerätecode holen. Der Nutzer gibt ``code`` auf der Seite ``url`` ein."""
        if not self.client_id:
            raise StorageError(400, "onedrive_client_id in der App-Konfiguration eintragen")
        async with self._auth_lock:
            d = await self._login("devicecode", {"scope": SCOPE})
            url = str(d.get("verification_uri") or "")
            if not d.get("device_code") or not url.startswith("https://"):
                raise StorageError(502, "Unerwartete Antwort der Microsoft-Anmeldung")
            interval = max(1, int(d.get("interval") or 5))
            self._device = {"code": d["device_code"], "interval": interval, "next": 0.0,
                            "until": time.time() + int(d.get("expires_in") or 900)}
        return {"url": url, "code": d.get("user_code", ""), "interval": interval}

    async def finish_login(self) -> bool:
        """Fragt einmal nach, ob der Nutzer bestätigt hat. ``False``: noch nicht."""
        async with self._auth_lock:
            dev = self._device
            if not dev or time.time() > dev["until"]:
                self._device = None
                raise StorageError(400, "Der Code ist abgelaufen, bitte die Anmeldung neu starten")
            if time.time() < dev["next"]:
                return False
            dev["next"] = time.time() + dev["interval"]
            d = await self._login("token", {"grant_type": DEVICE_GRANT, "device_code": dev["code"]}, pending=True)
            if d.get("error") == "slow_down":
                dev["interval"] += 5
            if d.get("error"):
                return False
            self._device = None
            if not d.get("refresh_token"):
                raise StorageError(400, "Microsoft hat keinen Refresh-Token geliefert")
            self._keep(d)
            self._root_ids.clear()
            return True

    async def _login(self, endpoint: str, form: dict, pending: bool = False) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9.-]+", self.tenant):
            raise StorageError(400, "onedrive_tenant ist ungültig")
        s = await self._s()
        async with s.post(f"{self.login}/{self.tenant}/oauth2/v2.0/{endpoint}",
                          data=form | {"client_id": self.client_id}, allow_redirects=False) as r:
            body = await r.read()
            try:
                d = json.loads(body)
            except ValueError:
                d = {}
            if r.status == 200 and isinstance(d, dict):
                return d
            if r.status == 429 or r.status >= 500:
                raise StorageError(503, f"Microsoft-Anmeldung gerade nicht erreichbar (HTTP {r.status})")
            error, text = str(d.get("error", "")), str(d.get("error_description", ""))
            if pending and error in ("authorization_pending", "slow_down"):
                return {"error": error}
            if pending:
                self._device = None
            number = re.match(r"AADSTS\d+", text)
            hint = HINTS.get(number[0] if number else "")
            if not hint:
                hint = {"authorization_declined": "Die Anmeldung wurde abgelehnt",
                        "expired_token": "Der Code ist abgelaufen, bitte neu starten"}.get(error, "Bitte neu verbinden")
            raise StorageError(401, f"Microsoft-Anmeldung abgelehnt ({number[0] if number else error or r.status}). {hint}")

    def _keep(self, d: dict) -> None:
        """Zugriff merken und den neuen Refresh-Token unteilbar speichern."""
        if d.get("refresh_token"):
            tmp = self.token_file.with_suffix(".tmp")
            tmp.unlink(missing_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"refresh_token": d["refresh_token"], "client_id": self.client_id,
                           "tenant": self.tenant}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.token_file)
        self._access = (d["access_token"], time.time() + int(d.get("expires_in", 3600)) - 60)

    async def _bearer(self) -> str:
        async with self._auth_lock:  # nie zwei Erneuerungen zugleich
            if time.time() >= self._access[1]:
                refresh = self._saved()
                if not refresh:
                    raise StorageError(401, "OneDrive ist noch nicht verbunden (Panel → Werkzeuge)")
                self._keep(await self._login("token", {"grant_type": "refresh_token", "refresh_token": refresh,
                                                       "scope": SCOPE}))
            return self._access[0]

    async def _call(self, method: str, path: str, raw: bool = False, headers: dict | None = None, **kw):
        """``path`` ist fertig kodiert, entweder ab der API-Adresse oder als vollständige Folgeadresse."""
        url = URL(path if path.startswith("http") else self.api + path, encoded=True)
        if url.origin() != URL(self.api).origin():
            raise StorageError(502, "Unerwartete Adresse in der Antwort von OneDrive")
        s = await self._s()
        for attempt in range(3):
            token = await self._bearer()
            # Bei der Weiterleitung zum Download entfernt aiohttp den Zugriffstoken (anderer Rechner).
            async with s.request(method, url, headers={"Authorization": f"Bearer {token}"} | (headers or {}), **kw) as r:
                body = await r.read()
                if r.status < 400:
                    return body if raw else json.loads(body or b"{}")
                status, wait = r.status, r.headers.get("Retry-After", "")
            if attempt < 2:
                if status == 401 and attempt == 0:
                    if self._access[0] == token:
                        self._access = ("", 0.0)
                    continue
                if status in (429, 503):
                    pause = int(wait) if wait.isdigit() else 2 ** attempt
                    if pause <= MAX_WAIT:
                        await asyncio.sleep(pause)
                        continue
            break
        if status == 507:
            raise StorageError(507, "In OneDrive ist kein Speicherplatz mehr frei")
        try:
            err = json.loads(body)["error"]
            text = f"{err.get('code')}: {err.get('message')}"
        except (ValueError, KeyError, TypeError, AttributeError):
            text = body[:300].decode("utf-8", "replace")
        raise StorageError(status, f"OneDrive meldet {text[:300]}")

    # -- Ordner -------------------------------------------------------------
    async def _item(self, item_id: str) -> dict | None:
        try:
            return await self._call("GET", f"/me/drive/items/{quote(item_id, safe='!')}?$select={FIELDS}")
        except StorageError as e:
            if e.status == 404:
                return None
            raise

    async def _children(self, folder_id: str) -> list[dict]:
        out = []
        url = f"/me/drive/items/{quote(folder_id, safe='!')}/children?$top=200&$select={FIELDS}"
        while url:
            data = await self._call("GET", url)
            out += data.get("value", [])
            url = data.get("@odata.nextLink")
        return out

    async def _child(self, parent: str, name: str) -> dict | None:
        try:
            return await self._call("GET", f"/me/drive/items/{quote(parent, safe='!')}:/{quote(name, safe='')}"
                                           f"?$select={FIELDS}")
        except StorageError as e:
            if e.status == 404:
                return None
            raise

    async def _folder(self, parent: str, name: str) -> dict:
        """Unterordner suchen oder anlegen. OneDrive unterscheidet Groß- und Kleinschreibung nicht."""
        name = clean_name(name)
        f = await self._child(parent, name)
        if f is None:
            try:
                f = await self._call("POST", f"/me/drive/items/{quote(parent, safe='!')}/children", json={
                    "name": name, "folder": {}, "@microsoft.graph.conflictBehavior": "fail"})
            except StorageError as e:
                if e.status != 409:
                    raise
                f = await self._child(parent, name)  # gerade von anderer Seite angelegt
        if not f or "folder" not in f or f.get("remoteItem"):
            raise StorageError(400, f"„{name}“ ist in OneDrive kein eigener Ordner")
        return f

    async def _root_id(self, root: str) -> str:
        if root not in self.folders:
            raise StorageError(400, f"unbekannte Wurzel {root}")
        if root not in self._root_ids:
            current = (await self._call("GET", "/me/drive/root?$select=id"))["id"]
            for part in split_path(self.folders[root]):
                current = (await self._folder(current, part))["id"]
            self._root_ids[root] = current
        return self._root_ids[root]

    async def _target(self, root: str, folders: list[str]) -> tuple[str, str]:
        """Zielordner anlegen; liefert Kennung und den Pfad, wie er in OneDrive wirklich heißt."""
        current, prefix = await self._root_id(root), ""
        for part in folders:
            f = await self._folder(current, part)
            current, prefix = f["id"], prefix + f["name"] + "/"
        return current, prefix

    async def _walk(self, root: str) -> dict[str, dict]:
        inbox_id = await self._root_id("inbox")
        found: dict[str, dict] = {}
        todo = [(await self._root_id(root), "")]
        while todo:
            folder, prefix = todo.pop()
            try:
                children = await self._children(folder)
            except StorageError as e:
                if e.status == 404 and prefix:
                    continue  # Unterordner ist gerade verschwunden; fehlt die Wurzel, ist das ein Fehler
                raise
            for f in children:
                name = f["name"]
                # Verknüpfungen auf fremde Ordner, OneNote-Bücher, Sperrdateien von Office
                if f.get("remoteItem") or f.get("package") or name.startswith((".", "~$")) \
                        or name.lower() in IGNORED_NAMES:
                    continue
                if "folder" in f:
                    if not name.startswith("_") and not (root != "inbox" and f["id"] == inbox_id):
                        todo.append((f["id"], prefix + name + "/"))
                elif "file" in f:
                    found[prefix + name] = f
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
        """Aktueller Stand einer Datei; None, wenn sie fehlt oder nicht mehr an diesem Platz liegt."""
        try:
            f = await self._file(root, path)
        except StorageError as e:
            if e.status == 404:
                return None
            raise
        now = await self._item(f["id"])
        same = now and now["name"] == f["name"] and \
            (now.get("parentReference") or {}).get("id") == (f.get("parentReference") or {}).get("id")
        if not same:
            self._files[root].pop(path, None)
            return None
        return now

    # -- Prüfsummen und gemerkte Angaben --------------------------------------
    def _record(self, item: dict) -> dict:
        """Gemerktes zur Datei. Prüfsumme und Attribute verfallen, wenn sich der Inhalt geändert hat."""
        rec = self.meta.get("onedrive:" + item["id"])
        if rec.get("quick") and _quick(item) and rec["quick"] != _quick(item):
            return {"tags": rec.get("tags", [])}
        return rec

    def _save(self, item: dict, **values) -> None:
        self.meta.set("onedrive:" + item["id"], self._record(item) | values)

    async def _content(self, item: dict) -> bytes:
        return await self._call("GET", f"/me/drive/items/{quote(item['id'], safe='!')}/content", raw=True)

    async def _load(self, item: dict) -> tuple[bytes, str]:
        """Inhalt laden und seine SHA-256 merken."""
        data = await self._content(item)
        quick, sha = await asyncio.to_thread(hashes, data)
        if quick == _quick(item):  # sonst gehört der Inhalt schon zu einem neueren Stand
            self._save(item, quick=quick, sha256=sha)
        return data, sha

    async def _sha(self, item: dict) -> str:
        rec = self._record(item)
        if rec.get("sha256") and _quick(item) and rec.get("quick") == _quick(item):
            return rec["sha256"]
        return (await self._load(item))[1]

    # -- Schnittstelle -------------------------------------------------------
    async def health(self) -> dict:
        inbox, archive = ([p.lower() for p in split_path(self.folders[r])] for r in ("inbox", "unterlagen"))
        if archive[:len(inbox)] == inbox:
            raise StorageError(400, "Die Ablage darf nicht der Eingang sein oder in ihm liegen")
        for root in ("inbox", "unterlagen"):
            if await self._item(await self._root_id(root)) is None:  # Ordner wurde gelöscht
                self._root_ids.clear()
                await self._root_id(root)
        return {"ok": True, "kind": self.kind}

    async def list(self, root: str, with_meta: bool = True, fill_sha: bool = False) -> list[dict]:
        out, fill = [], MAX_FILL if fill_sha else 0
        for path, f in (await self._walk(root)).items():
            if root != "inbox" and Path(path).suffix.lower() not in SUPPORTED:
                continue
            rec = self._record(f)
            item = {"path": path, "downloaded": True, "size": int(f.get("size") or 0), "mtime": _time(f),
                    "tags": rec.get("tags", [])}
            if with_meta:
                sha = rec.get("sha256")
                if not sha and fill > 0:
                    fill -= 1
                    try:
                        sha = await self._sha(f)
                    except StorageError as e:
                        log.debug("Prüfsumme für %s nicht möglich: %s", path, e)
                x = dict(rec.get("xattrs", {}))
                x.pop(X_SHA, None)
                item["xattrs"] = x | ({X_SHA: sha} if sha else {})
            out.append(item)
        return out

    async def read(self, root: str, path: str) -> bytes:
        return (await self._load(await self._file(root, path)))[0]

    async def write(self, root: str, path: str, data: bytes, tags: list[str] | None = None,
                    xattrs: dict[str, str] | None = None) -> dict:
        parts = split_path(path)
        if Path(parts[-1]).suffix.lower() not in SUPPORTED:
            raise StorageError(415, "Dateiendung nicht erlaubt")
        if len(data) > MAX_SIZE:
            raise StorageError(413, "OneDrive nimmt auf diesem Weg nur Dateien bis 250 MB an")
        quick, sha = await asyncio.to_thread(hashes, data)
        async with self._lock:
            folder, prefix = await self._target(root, parts[:-1])

            async def put(name: str) -> dict:
                # Bei jedem Upload ausdrücklich „fail“: Die Voreinstellung von Graph wäre Überschreiben.
                return await self._call(
                    "PUT", f"/me/drive/items/{quote(folder, safe='!')}:/{quote(name, safe='')}:/content"
                           "?@microsoft.graph.conflictBehavior=fail",
                    data=data, headers={"Content-Type": "application/octet-stream"})
            f = await self._free(folder, clean_name(parts[-1]), put)
        final = prefix + f["name"]
        f.setdefault("parentReference", {}).setdefault("id", folder)
        self._files[root][final] = f
        stored = sha
        if _quick(f) != quick:  # Prüfsumme fehlt oder weicht ab: zurücklesen, was wirklich gespeichert ist
            back_quick, stored = await asyncio.to_thread(hashes, await self._content(f))
            f = await self._item(f["id"]) or f
            self._files[root][final] = f
            quick = _quick(f) or back_quick
        self.meta.set("onedrive:" + f["id"], {
            "quick": quick, "sha256": stored, "tags": list(tags or []),
            "xattrs": {k: v for k, v in (xattrs or {}).items() if k.startswith(XATTR_PREFIX)}})
        return {"path": final, "sha256": stored, "tags": tags or [], "tags_ok": True}

    async def _free(self, folder: str, name: str, action) -> dict:
        """``action`` mit dem ersten freien Namen ausführen, nie überschreibend."""
        p = Path(name)
        for n in range(1, 1000):
            candidate = name if n == 1 else f"{p.stem} ({n}){p.suffix}"
            if await self._child(folder, candidate) is not None:
                continue
            try:
                return await action(candidate)
            except StorageError as e:
                if e.status != 409:
                    raise
        raise StorageError(400, "kein freier Dateiname")

    async def tags(self, root: str, path: str, add: list[str] | None = None,
                   remove: list[str] | None = None) -> list[str]:
        f = await self._fresh(root, path)
        if f is None:
            raise StorageError(404, "nicht gefunden")
        cur = [t for t in self._record(f).get("tags", []) if t not in set(remove or [])]
        cur += [t for t in (t.split("\n")[0] for t in add or []) if t not in cur]
        self._save(f, tags=cur)
        return cur

    async def set_xattrs(self, root: str, path: str, values: dict[str, str]) -> None:
        if any(not k.startswith(XATTR_PREFIX) for k in values):
            raise StorageError(400, f"nur {XATTR_PREFIX}* erlaubt")
        f = await self._file(root, path)
        self._save(f, xattrs=self._record(f).get("xattrs", {}) | values)

    async def _trash(self, item: dict) -> bool:
        """In den Papierkorb, aber nur, wenn die Datei seit der Prüfung unverändert ist."""
        try:
            await self._call("DELETE", f"/me/drive/items/{quote(item['id'], safe='!')}", raw=True,
                             headers={"If-Match": item["eTag"]} if item.get("eTag") else {})
        except StorageError as e:
            if e.status == 412:
                return False
            raise
        return True

    async def delete(self, root: str, path: str, expect_sha256: str | None, keep_copies: list[dict]) -> dict:
        if not keep_copies or any(not k.get("sha256") for k in keep_copies):
            raise StorageError(400, "Löschen nur mit nachgewiesener Kopie")
        f = await self._fresh(root, path)
        if f is None:
            return {"deleted": False, "reason": "Datei existiert nicht mehr"}
        own = await self._sha(f)
        if expect_sha256 and own != expect_sha256:
            return {"deleted": False, "reason": "Datei hat sich geändert"}
        for k in keep_copies:
            kf = await self._fresh(k.get("root", ""), k.get("path", ""))
            if kf is None:
                return {"deleted": False, "reason": f"Kopie fehlt: {k.get('path')}"}
            if kf["id"] == f["id"]:
                raise StorageError(400, "Kopie und Ziel sind dieselbe Datei")
            if await self._sha(kf) != k["sha256"]:
                return {"deleted": False, "reason": f"Prüfsumme der Kopie weicht ab: {k.get('path')}"}
            if k["sha256"] != own and source_sha(self._record(kf).get("xattrs", {})
                                                 .get(XATTR_PREFIX + "meta")) != own:
                return {"deleted": False, "reason": f"Kopie gehört nicht zu dieser Datei: {k.get('path')}"}
        if not await self._trash(f):
            return {"deleted": False, "reason": "Datei hat sich geändert"}
        self._files[root].pop(path, None)
        self.meta.drop("onedrive:" + f["id"])
        return {"deleted": True, "trash": "OneDrive-Papierkorb"}

    async def move(self, root: str, path: str, dst_root: str, dst_path: str, tags: list[str] | None = None,
                   xattrs: dict[str, str] | None = None) -> dict:
        if root != "inbox":
            raise StorageError(400, "nur aus dem Eingang")
        f = await self._file(root, path)
        parts = split_path(dst_path)
        if Path(path).suffix.lower() != Path(parts[-1]).suffix.lower():
            raise StorageError(400, "Endung muss gleich bleiben")
        async with self._lock:
            folder, prefix = await self._target(dst_root, parts[:-1])

            async def patch(name: str) -> dict:
                return await self._call("PATCH", f"/me/drive/items/{quote(f['id'], safe='!')}"
                                                 "?@microsoft.graph.conflictBehavior=fail",
                                        json={"name": name, "parentReference": {"id": folder}})
            moved = await self._free(folder, clean_name(parts[-1]), patch)
        final = prefix + moved["name"]
        moved.setdefault("parentReference", {}).setdefault("id", folder)
        self._files[root].pop(path, None)
        self._files[dst_root][final] = moved
        self._save(moved, tags=list(tags or []), xattrs=dict(xattrs or {}))
        return {"path": final, "moved": True}

    async def cleanup(self, root: str = "inbox") -> dict:
        if root != "inbox":
            raise StorageError(400, "nur im Eingang")
        removed: list[str] = []

        async def visit(folder: str, prefix: str) -> bool:
            empty = True
            for f in await self._children(folder):
                if "folder" in f and not f.get("remoteItem") and not f.get("package") \
                        and await visit(f["id"], prefix + f["name"] + "/") and time.time() - _time(f) > FOLDER_REST \
                        and await self._trash(f):
                    removed.append(prefix + f["name"])
                else:
                    empty = False
            return empty

        await visit(await self._root_id("inbox"), "")
        return {"removed": removed}

    async def convert_office(self, root: str, path: str) -> bytes:
        if Path(path).suffix.lower() not in CONVERT:
            raise StorageError(415, "Dieses Format kann OneDrive nicht umwandeln")
        f = await self._file(root, path)
        return await self._call("GET", f"/me/drive/items/{quote(f['id'], safe='!')}/content?format=pdf", raw=True)
