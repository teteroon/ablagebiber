#!/usr/bin/env python3
"""Ablagebiber-Bridge für den Mac.

Enthält nur, was in der HA-App nicht laufen kann:
- Zugriff auf iCloud Drive (Eingang, Unterlagen), inkl. ``brctl download``
- Finder-Tags und Ablagebiber-xattrs schreiben/lesen
- iWork-Export von Office-/iWork-Dateien nach PDF (osascript)

Keine Klassifikation, keine OCR, kein LLM. Nur Standardbibliothek + ``xattr``.
Authentifizierung per Bearer-Token (Schlüsselbund: ``ablagebiber-bridge-token``).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import plistlib
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

try:
    import xattr as _xattr  # macOS: pip install xattr
except ImportError:  # pragma: no cover
    _xattr = None

VERSION = "1.1.1"
HOME = Path.home()
ICLOUD = HOME / "Library/Mobile Documents/com~apple~CloudDocs"
CONF_DIR = Path(os.environ.get("ABLAGEBIBER_BRIDGE_HOME", HOME / ".ablagebiber-bridge"))
TAG_ATTR = "com.apple.metadata:_kMDItemUserTags"
AB_PREFIX = "app.ablagebiber."
SUPPORTED = {".pdf", ".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp",
             ".pages", ".numbers", ".key", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt"}
IGNORED_NAMES = {".DS_Store", "Icon\r"}
MAX_UPLOAD = 200 * 1024 * 1024
# iWork-Dokumente sind Ordner-Pakete: für Ablagebiber ist ein Paket genau EIN Dokument.
PACKAGE_EXT = {".pages", ".numbers", ".key"}

log = logging.getLogger("ablagebiber-bridge")


# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------
def load_config() -> dict:
    cfg = {
        "host": "0.0.0.0",
        "port": 8765,
        # Der Eingang darf innerhalb von "unterlagen" liegen.
        "roots": {"inbox": str(ICLOUD / "Ablagebiber/Eingang"), "unterlagen": str(ICLOUD / "Ablagebiber/Unterlagen")},
        # Nur diese Absender-IPs (zusätzlich zum Token). Leer = alle im LAN mit Token (nicht empfohlen).
        "allowed_clients": ["127.0.0.1"],
        # Gelöschtes landet hier statt endgültig weg; außerhalb von iCloud.
        "trash": str(HOME / ".ablagebiber-bridge/papierkorb"),
    }
    p = CONF_DIR / "config.json"
    if p.exists():
        cfg.update(json.loads(p.read_text(encoding="utf-8")))
    return cfg


def load_token() -> str:
    env = os.environ.get("ABLAGEBIBER_BRIDGE_TOKEN")
    if env:
        return env
    try:
        out = subprocess.run(["security", "find-generic-password", "-s", "ablagebiber-bridge-token", "-w"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    raise SystemExit("Kein Bridge-Token gefunden (Schlüsselbund-Eintrag ablagebiber-bridge-token).")


# ---------------------------------------------------------------------------
# Dateisystem-Helfer
# ---------------------------------------------------------------------------
class PathError(Exception):
    pass


class BadRequest(Exception):
    """Fehlerhafte Anfrage (z. B. ungültige Content-Length); ``code`` ist der HTTP-Status."""

    def __init__(self, msg: str, code: int = 400):
        super().__init__(msg)
        self.code = code


def is_package(p: Path) -> bool:
    """iWork-Paket (Ordner mit Endung .pages/.numbers/.key)."""
    return p.suffix.lower() in PACKAGE_EXT and p.is_dir()


def package_stat(p: Path) -> tuple[int, float]:
    """Gesamtgröße und jüngste mtime eines Pakets (für die Stabilitätsprüfung im Worker)."""
    size, mtime = 0, p.stat().st_mtime
    for dirpath, _, filenames in os.walk(p):
        for fn in filenames:
            try:
                st = (Path(dirpath) / fn).stat()
            except OSError:
                continue
            size += st.st_size
            mtime = max(mtime, st.st_mtime)
    return size, mtime


def resolve(root: Path, rel: str) -> Path:
    rel = rel.lstrip("/")
    if not rel or "\x00" in rel:
        raise PathError("leerer Pfad")
    parts = Path(rel).parts
    if any(p in ("..", "") for p in parts):
        raise PathError("ungültiger Pfad")
    # keine Ordner mit Unterstrich anlegen/ansprechen
    if any(p.startswith("_") for p in parts[:-1]):
        raise PathError("Unterstrich-Ordner sind nicht erlaubt")
    p = (root / rel)
    real_root = root.resolve()
    if not str(p.resolve()).startswith(str(real_root) + os.sep):
        raise PathError("Pfad außerhalb der Wurzel")
    return p


def placeholder(p: Path) -> Path:
    """iCloud-Platzhalter für nicht geladene Dateien: .name.icloud"""
    return p.with_name("." + p.name + ".icloud")


def is_downloaded(p: Path) -> bool:
    return p.exists() and not placeholder(p).exists()


def ensure_downloaded(p: Path, timeout: float = 60) -> bool:
    if p.exists() and not placeholder(p).exists():
        return True
    try:
        subprocess.run(["brctl", "download", str(p)], capture_output=True, timeout=15)
    except Exception as e:
        log.info("brctl download %s: %s", p, e)
    end = time.time() + timeout
    while time.time() < end:
        if p.exists() and not placeholder(p).exists():
            return True
        time.sleep(1)
    return False


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def get_xattr(p: Path, name: str) -> bytes | None:
    if _xattr is None:
        return None
    try:
        return _xattr.getxattr(str(p), name)
    except OSError:
        return None


def set_xattr(p: Path, name: str, value: bytes) -> None:
    if _xattr is None:
        raise RuntimeError("Paket xattr fehlt")
    _xattr.setxattr(str(p), name, value)


def read_tags(p: Path) -> list[str]:
    raw = get_xattr(p, TAG_ATTR)
    if not raw:
        return []
    try:
        return [t.split("\n")[0] for t in plistlib.loads(raw)]
    except Exception:
        return []


def write_tags(p: Path, tags: list[str]) -> list[str]:
    """Schreibt Finder-Tags (ohne Farbe; vorhandene Farben bleiben erhalten)."""
    raw = get_xattr(p, TAG_ATTR)
    existing: dict[str, str] = {}
    if raw:
        try:
            for t in plistlib.loads(raw):
                existing[t.split("\n")[0]] = t
        except Exception:
            pass
    seen, items = set(), []
    for t in tags:
        t = t.strip()
        if t and t not in seen:
            seen.add(t)
            items.append(existing.get(t, t))
    if items:
        set_xattr(p, TAG_ATTR, plistlib.dumps(items, fmt=plistlib.FMT_BINARY))
    elif raw is not None and _xattr is not None:
        try:
            _xattr.removexattr(str(p), TAG_ATTR)
        except OSError:
            pass
    return read_tags(p)


def dp_xattrs(p: Path) -> dict[str, str]:
    out = {}
    if _xattr is None:
        return out
    try:
        names = _xattr.listxattr(str(p))
    except OSError:
        return out
    for n in names:
        if n.startswith(AB_PREFIX):
            v = get_xattr(p, n)
            if v is not None:
                out[n] = v.decode("utf-8", "replace")
    return out


def iter_files(root: Path, exclude: Path | None = None):
    """Liefert (Pfad, geladen, Paket). iWork-Pakete sind ein Eintrag; in sie wird nicht abgestiegen."""
    ex = exclude.resolve() if exclude else None
    for dirpath, dirnames, filenames in os.walk(root):
        keep = []
        for d in dirnames:
            if d.startswith(".") or d.startswith("_"):
                continue
            if ex is not None and (Path(dirpath) / d).resolve() == ex:
                continue
            if Path(d).suffix.lower() in PACKAGE_EXT:
                yield Path(dirpath) / d, True, True
                continue
            keep.append(d)
        dirnames[:] = keep
        for fn in filenames:
            if fn in IGNORED_NAMES:
                continue
            if fn.startswith(".") and fn.endswith(".icloud"):
                real = fn[1:-len(".icloud")]
                yield Path(dirpath) / real, False, Path(real).suffix.lower() in PACKAGE_EXT
                continue
            if fn.startswith("."):
                continue
            yield Path(dirpath) / fn, True, False


def trash_path(trash_root: Path, name: str) -> Path:
    """Eindeutiges Ziel im Papierkorb: <trash>/<JJJJ-MM-TT>/<name>[ (n)]."""
    d = trash_root / time.strftime("%Y-%m-%d")
    d.mkdir(parents=True, exist_ok=True)
    t = d / name
    n = 2
    while t.exists():
        stem, suf = (name.rsplit(".", 1) + [""])[:2]
        t = d / (f"{stem} ({n}).{suf}" if suf else f"{stem} ({n})")
        n += 1
    return t


def source_sha(p: Path) -> str | None:
    raw = get_xattr(p, AB_PREFIX + "meta")
    try:
        return json.loads(raw.decode("utf-8")).get("source_sha256") if raw else None
    except Exception:
        return None


_DL_REQUESTED: dict[str, float] = {}


def request_download(p: Path) -> None:
    """Download eines iCloud-Platzhalters anstoßen, ohne zu warten (höchstens alle 10 min je Datei)."""
    key = str(p)
    if time.time() - _DL_REQUESTED.get(key, 0) < 600:
        return
    _DL_REQUESTED[key] = time.time()
    try:
        subprocess.Popen(["brctl", "download", key], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        log.info("brctl download %s: %s", p, e)


OFFICE_APP = {".pages": "Pages", ".docx": "Pages", ".doc": "Pages",
              ".numbers": "Numbers", ".xlsx": "Numbers", ".xls": "Numbers",
              ".key": "Keynote", ".pptx": "Keynote", ".ppt": "Keynote"}


# Pfade kommen ausschließlich über argv ins Skript, nie per String-Einbau (keine AppleScript-Injection).
OFFICE_SCRIPT = '''on run argv
    set inPath to item 1 of argv
    set outPath to item 2 of argv
    tell application "%s"
        set theDoc to open (POSIX file inPath)
        delay 1
        export theDoc to (POSIX file outPath) as PDF
        close theDoc saving no
    end tell
end run'''


def office_to_pdf(src: Path) -> bytes:
    app = OFFICE_APP.get(src.suffix.lower())
    if not app:
        raise ValueError("kein Office-Format")
    with tempfile.TemporaryDirectory() as td:
        # Fester Dateiname: der Originalname taucht weder im Skript noch in argv auf.
        tmp_src = Path(td) / ("src" + src.suffix.lower())
        if src.is_dir():
            if any(p.is_symlink() for p in src.rglob("*")):
                raise ValueError("Paket enthält Verknüpfungen")
            shutil.copytree(src, tmp_src)
        else:
            shutil.copy2(src, tmp_src)
        out = Path(td) / "out.pdf"
        script = OFFICE_SCRIPT % app  # app stammt aus der festen Tabelle OFFICE_APP
        r = subprocess.run(["osascript", "-e", script, str(tmp_src), str(out)],
                           capture_output=True, text=True, timeout=240)
        if r.returncode != 0 or not out.exists():
            raise RuntimeError(f"{app}-Export fehlgeschlagen: {r.stderr.strip()[:300]}")
        return out.read_bytes()


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
class Bridge:
    def __init__(self, cfg: dict, token: str):
        self.cfg = cfg
        self.token = token
        self.roots = {k: Path(v) for k, v in cfg["roots"].items()}
        self.write_lock = threading.Lock()
        self.office_lock = threading.Lock()

    def root(self, name: str) -> Path:
        if name not in self.roots:
            raise PathError(f"unbekannte Wurzel {name}")
        return self.roots[name]


def make_handler(bridge: Bridge):
    class H(BaseHTTPRequestHandler):
        timeout = 120  # Verbindungen ohne Daten halten keinen Thread fest
        server_version = f"AblagebiberBridge/{VERSION}"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # in eigenes Log
            log.info("%s %s", self.address_string(), re.sub(r"\?[^ \"]*", "?…", fmt % args))  # ohne Parameter

        # -- Antworten --------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        def _err(self, code: int, msg: str) -> None:
            self._json(code, {"error": msg})

        def _auth(self) -> bool:
            got = self.headers.get("Authorization", "").encode("utf-8")
            if not hmac.compare_digest(got, f"Bearer {bridge.token}".encode("utf-8")):
                self.close_connection = True  # Body wurde nicht gelesen
                self._err(401, "nicht autorisiert")
                return False
            allowed = bridge.cfg.get("allowed_clients") or []
            if allowed and self.client_address[0] not in allowed:
                self.close_connection = True
                self._err(403, "Client nicht erlaubt")
                return False
            return True

        def _body(self) -> bytes:
            raw = (self.headers.get("Content-Length") or "0").strip()
            if not raw.isdigit():  # lehnt auch negative Werte ab
                raise BadRequest("ungültige Content-Length")
            n = int(raw)
            if n > MAX_UPLOAD:
                raise BadRequest("zu groß", 413)
            data = self.rfile.read(n) if n else b""
            if len(data) != n:
                raise BadRequest("Body unvollständig")
            return data

        def _q(self) -> tuple[str, dict]:
            u = urlparse(self.path)
            return u.path, {k: v[0] for k, v in parse_qs(u.query).items()}

        # -- Routing ----------------------------------------------------
        def do_GET(self):
            path, q = self._q()
            if path == "/v1/health":
                # ohne Token nur ein Lebenszeichen, Details nur mit Token.
                if not hmac.compare_digest(self.headers.get("Authorization", "").encode("utf-8"),
                                           f"Bearer {bridge.token}".encode("utf-8")):
                    return self._json(200, {"ok": True, "version": VERSION})
                if not self._auth():
                    return
                return self.health()
            if not self._auth():
                return
            try:
                if path == "/v1/list":
                    return self.list_files(q)
                if path == "/v1/file":
                    return self.read_file(q)
                self._err(404, "unbekannt")
            except PathError as e:
                self._err(400, str(e))
            except BadRequest as e:
                self.close_connection = True
                self._err(e.code, str(e))
            except Exception as e:
                log.exception("GET %s", path)
                self._err(500, str(e))

        def do_PUT(self):
            path, q = self._q()
            if not self._auth():
                return
            try:
                if path == "/v1/file":
                    return self.write_file(q)
                self._err(404, "unbekannt")
            except PathError as e:
                self._err(400, str(e))
            except BadRequest as e:
                self.close_connection = True
                self._err(e.code, str(e))
            except Exception as e:
                log.exception("PUT %s", path)
                self._err(500, str(e))

        def do_POST(self):
            path, _ = self._q()
            if not self._auth():
                return
            try:
                body = json.loads(self._body() or b"{}")
                if path == "/v1/tags":
                    return self.tags(body)
                if path == "/v1/xattrs":
                    return self.xattrs(body)
                if path == "/v1/delete":
                    return self.delete(body)
                if path == "/v1/move":
                    return self.move(body)
                if path == "/v1/cleanup":
                    return self.cleanup(body)
                if path == "/v1/convert/office":
                    return self.convert(body)
                self._err(404, "unbekannt")
            except PathError as e:
                self._err(400, str(e))
            except BadRequest as e:
                self.close_connection = True
                self._err(e.code, str(e))
            except Exception as e:
                log.exception("POST %s", path)
                self._err(500, str(e))

        # -- Endpunkte --------------------------------------------------
        def health(self):
            roots = {k: v.is_dir() for k, v in bridge.roots.items()}
            self._json(200, {
                "ok": all(roots.values()), "version": VERSION, "roots": roots,
                "xattr": _xattr is not None, "time": time.time(),
            })

        def list_files(self, q):
            root = bridge.root(q.get("root", ""))
            with_meta = q.get("with_meta") == "1"
            # Fehlende Prüfsummen nur auf ausdrücklichen Wunsch zurückschreiben (Schattenmodus schreibt nichts).
            fill_sha = q.get("fill_sha") == "1"
            files = []
            inbox = bridge.roots.get("inbox")
            exclude = inbox if inbox and root != inbox else None
            for p, downloaded, package in iter_files(root, exclude):
                if p.suffix.lower() not in SUPPORTED and root != bridge.roots.get("inbox"):
                    continue
                rel = str(p.relative_to(root))
                item = {"path": rel, "downloaded": downloaded}
                if not downloaded and root == bridge.roots.get("inbox"):
                    request_download(p)  # Platzhalter im Eingang nicht still liegen lassen
                if package:
                    item["package"] = True
                try:
                    if package and downloaded:
                        size, mtime = package_stat(p)
                        item.update(size=size, mtime=mtime)
                    else:
                        st = (p if downloaded else placeholder(p)).stat()
                        item.update(size=st.st_size if downloaded else None, mtime=st.st_mtime)
                except OSError:
                    continue
                if downloaded:
                    item["tags"] = read_tags(p)
                    if with_meta:
                        x = dp_xattrs(p)
                        if fill_sha and not package and not x.get(AB_PREFIX + "sha256"):
                            # fehlende Prüfsumme lokal nachberechnen und zurückschreiben
                            try:
                                s = sha256_file(p)
                                set_xattr(p, AB_PREFIX + "sha256", s.encode())
                                x[AB_PREFIX + "sha256"] = s
                            except OSError:
                                pass
                        item["xattrs"] = x
                files.append(item)
            self._json(200, {"files": files})

        def read_file(self, q):
            root = bridge.root(q.get("root", ""))
            p = resolve(root, q.get("path", ""))
            if not p.exists() and not placeholder(p).exists():
                return self._err(404, "nicht gefunden")
            if p.is_dir():
                return self._err(400, "Pfad ist ein Ordner bzw. iWork-Paket; Inhalt nur über /v1/convert/office")
            if not ensure_downloaded(p):
                return self._err(409, "iCloud-Datei noch nicht geladen")
            self._send(200, p.read_bytes(), "application/octet-stream")

        def write_file(self, q):
            root = bridge.root(q.get("root", ""))
            p = resolve(root, q.get("path", ""))
            if p.suffix.lower() not in SUPPORTED:
                # in die Unterlagen nur Dokumentformate schreiben.
                return self._err(415, "Dateiendung nicht erlaubt")
            data = self._body()
            tags = json.loads(unquote(self.headers.get("X-Ablagebiber-Tags", "%5B%5D")))
            xa = json.loads(unquote(self.headers.get("X-Ablagebiber-Xattrs", "%7B%7D")))
            want_sha = (self.headers.get("X-Ablagebiber-SHA256") or "").strip().lower()
            with bridge.write_lock:
                p.parent.mkdir(parents=True, exist_ok=True)
                # Nie überschreiben: bei Kollision „Name (n).ext“.
                final = p
                n = 2
                while final.exists() or placeholder(final).exists():
                    final = p.with_name(f"{p.stem} ({n}){p.suffix}")
                    n += 1
                fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".ab-", suffix=".tmp")
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                    for k, v in xa.items():
                        if k.startswith(AB_PREFIX):
                            set_xattr(Path(tmp), k, str(v).encode("utf-8"))
                    if tags:
                        write_tags(Path(tmp), tags)
                    if want_sha and sha256_file(Path(tmp)) != want_sha:
                        # Übertragung beschädigt: temporäre Datei wird im finally entfernt.
                        return self._err(422, "Prüfsumme der empfangenen Daten weicht ab")
                    os.replace(tmp, final)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
            got = read_tags(final)
            self._json(200, {"path": str(final.relative_to(root)), "sha256": sha256_file(final),
                             "tags": got, "tags_ok": set(tags) <= set(got)})

        def tags(self, body):
            root = bridge.root(body.get("root", ""))
            p = resolve(root, body.get("path", ""))
            if not ensure_downloaded(p, 20):
                return self._err(409, "nicht geladen")
            cur = read_tags(p)
            new = [t for t in cur if t not in set(body.get("remove") or [])] + list(body.get("add") or [])
            self._json(200, {"tags": write_tags(p, new)})

        def xattrs(self, body):
            root = bridge.root(body.get("root", ""))
            p = resolve(root, body.get("path", ""))
            for k, v in (body.get("set") or {}).items():
                if not k.startswith(AB_PREFIX):
                    return self._err(400, f"nur {AB_PREFIX}* erlaubt")
                set_xattr(p, k, str(v).encode("utf-8"))
            self._json(200, {"ok": True})

        def delete(self, body):
            """Verschiebt in den Papierkorb (nie endgültig), nur mit nachgewiesener Kopie DIESER Datei.

            Kopie = Datei mit der angegebenen Prüfsumme, die entweder inhaltsgleich ist oder per
            ``source_sha256`` auf genau diese Datei verweist. iWork-Pakete werden nie
            gelöscht, sondern mit /v1/move abgelegt."""
            root = bridge.root(body.get("root", ""))
            p = resolve(root, body.get("path", ""))
            keep = body.get("keep_copies") or []
            if not keep:
                return self._err(400, "keep_copies erforderlich (Löschen nur mit nachgewiesener Kopie)")
            if any(not k.get("sha256") for k in keep):
                return self._err(400, "keep_copies brauchen eine Prüfsumme (sha256)")
            p_exists = p.exists() or p.is_symlink()
            if not p_exists:
                return self._json(200, {"deleted": False, "reason": "Datei existiert nicht mehr"})
            if p.is_dir():
                return self._err(400, "Ordner und iWork-Pakete werden nicht gelöscht")
            if not ensure_downloaded(p, 30):
                return self._json(200, {"deleted": False, "reason": "Datei nicht prüfbar (iCloud)"})
            own_sha = sha256_file(p)
            if body.get("expect_sha256") and own_sha != body["expect_sha256"]:
                return self._json(200, {"deleted": False, "reason": "Datei hat sich geändert"})
            for k in keep:
                kp = resolve(bridge.root(k.get("root", "")), k.get("path", ""))
                if kp == p:
                    return self._err(400, "Kopie und Ziel sind identisch")
                if not kp.exists() and not placeholder(kp).exists():
                    return self._json(200, {"deleted": False, "reason": f"Kopie fehlt: {k.get('path')}"})
                if not kp.is_file() and not placeholder(kp).exists():
                    return self._json(200, {"deleted": False, "reason": f"Kopie ist keine Datei: {k.get('path')}"})
                if not ensure_downloaded(kp, 30):
                    return self._json(200, {"deleted": False, "reason": f"Kopie nicht prüfbar (iCloud): {k.get('path')}"})
                if os.path.samefile(kp, p):
                    return self._err(400, "Kopie und Ziel sind dieselbe Datei")
                k_sha = sha256_file(kp)
                if k_sha != k["sha256"]:
                    return self._json(200, {"deleted": False, "reason": f"Prüfsumme der Kopie weicht ab: {k.get('path')}"})
                if k_sha != own_sha and source_sha(kp) != own_sha:
                    return self._json(200, {"deleted": False,
                                            "reason": f"Kopie gehört nicht zu dieser Datei: {k.get('path')}"})
            target = trash_path(Path(bridge.cfg.get("trash") or HOME / ".ablagebiber-bridge/papierkorb"), p.name)
            shutil.move(str(p), str(target))
            log.info("in den Papierkorb: %s -> %s (Kopie: %s)", p, target, [k.get("path") for k in keep])
            self._json(200, {"deleted": True, "trash": str(target)})

        def move(self, body):
            """Verschiebt ein iWork-Paket (oder eine Datei) vom Eingang nach Unterlagen, nie überschreibend."""
            src_root = bridge.root(body.get("root", ""))
            if src_root != bridge.roots.get("inbox"):
                return self._err(400, "nur aus dem Eingang")
            dst_root = bridge.root(body.get("dst_root", "unterlagen"))
            p = resolve(src_root, body.get("path", ""))
            dst = resolve(dst_root, body.get("dst_path", ""))
            if not p.exists():
                return self._err(404, "nicht gefunden")
            if p.is_dir() and not is_package(p):
                return self._err(400, "Ordner werden nicht verschoben")
            if dst.suffix.lower() != p.suffix.lower():
                return self._err(400, "Endung muss gleich bleiben")
            with bridge.write_lock:
                dst.parent.mkdir(parents=True, exist_ok=True)
                final, n = dst, 2
                while final.exists() or placeholder(final).exists():
                    final = dst.with_name(f"{dst.stem} ({n}){dst.suffix}")
                    n += 1
                shutil.move(str(p), str(final))
                for k, v in (body.get("xattrs") or {}).items():
                    if k.startswith(AB_PREFIX):
                        set_xattr(final, k, str(v).encode("utf-8"))
                if body.get("tags"):
                    write_tags(final, list(body["tags"]))
            log.info("verschoben: %s -> %s", p, final)
            self._json(200, {"path": str(final.relative_to(dst_root)), "moved": True})

        def cleanup(self, body):
            root = bridge.root(body.get("root", "inbox"))
            if root != bridge.roots.get("inbox"):
                return self._err(400, "nur im Eingang")
            removed = []
            # topdown, damit iWork-Pakete ausgelassen werden können; danach von innen nach außen.
            dirs = []
            for dirpath, dirnames, filenames in os.walk(root):
                packages = [x for x in dirnames if Path(x).suffix.lower() in PACKAGE_EXT]
                dirnames[:] = [x for x in dirnames if x not in packages]
                dirs.append((Path(dirpath), filenames, packages))
            for d, filenames, packages in reversed(dirs):
                if d == root or packages or d.suffix.lower() in PACKAGE_EXT:
                    continue
                junk = [f for f in filenames if f == ".DS_Store"]
                if set(filenames) - set(junk) or any(x.is_dir() for x in d.iterdir()):
                    continue
                for f in junk:
                    (d / f).unlink(missing_ok=True)
                try:
                    d.rmdir()
                    removed.append(str(d.relative_to(root)))
                except OSError:
                    pass
            self._json(200, {"removed": removed})

        def convert(self, body):
            root = bridge.root(body.get("root", ""))
            p = resolve(root, body.get("path", ""))
            if not ensure_downloaded(p):
                return self._err(409, "nicht geladen")
            with bridge.office_lock:
                pdf = office_to_pdf(p)
            self._send(200, pdf, "application/pdf")

    return H


class Server(ThreadingHTTPServer):
    """Ohne die Namensauflösung der Standardbibliothek beim Start: Sie kann über eine Minute hängen."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def main() -> None:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    (CONF_DIR / "logs").mkdir(exist_ok=True)
    os.umask(0o077)  # Logs nur für den Benutzer lesbar
    handler = RotatingFileHandler(CONF_DIR / "logs/bridge.log", maxBytes=5 * 1024 * 1024, backupCount=3)
    logging.basicConfig(level=logging.INFO, handlers=[handler, logging.StreamHandler(sys.stderr)],
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()
    bridge = Bridge(cfg, load_token())
    for root in bridge.roots.values():
        root.mkdir(parents=True, exist_ok=True)
    srv = Server((cfg["host"], int(cfg["port"])), make_handler(bridge))
    log.info("Ablagebiber-Bridge %s auf %s:%s, Wurzeln %s", VERSION, cfg["host"], cfg["port"], cfg["roots"])
    srv.serve_forever()


if __name__ == "__main__":
    main()
