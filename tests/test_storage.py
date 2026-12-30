"""Lokale Ablage und Google Drive (gegen einen nachgebauten Drive-Dienst)."""
import asyncio
import hashlib
import json
import shutil
import uuid

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from ablagebiber.config import Config
from ablagebiber.db import DB
from ablagebiber.storage import StorageError
from ablagebiber.storage.gdrive import GoogleDriveStorage, tags_from, with_tags
from ablagebiber.storage.local import LocalStorage
from ablagebiber.worker import Worker
from fakes import FakeLLM
from helpers import LETTER, jpeg_bytes, text_image
from test_pipeline import ANSWER

sha = lambda b: hashlib.sha256(b).hexdigest()


def local(tmp_path):
    return LocalStorage(str(tmp_path / "Unterlagen/Eingang"), str(tmp_path / "Unterlagen"), tmp_path / "data",
                        bases=(str(tmp_path),))


def test_local_write_delete_needs_proven_copy(tmp_path):
    async def run():
        s = local(tmp_path)
        await s.health()
        inbox = tmp_path / "Unterlagen/Eingang"
        (inbox / "a.pdf").write_bytes(b"A")
        w = await s.write("unterlagen", "K/a.pdf", b"A", ["Max"], {"app.ablagebiber.sha256": sha(b"A")})
        again = await s.write("unterlagen", "K/a.pdf", b"B")
        assert again["path"] == "K/a (2).pdf"  # nie überschreiben
        assert [f["path"] for f in await s.list("unterlagen")] != [] and \
            all(not f["path"].startswith("Eingang") for f in await s.list("unterlagen"))
        bad = await s.delete("inbox", "a.pdf", sha(b"A"), [{"root": "unterlagen", "path": again["path"],
                                                            "sha256": sha(b"B")}])
        assert not bad["deleted"] and (inbox / "a.pdf").exists()
        ok = await s.delete("inbox", "a.pdf", sha(b"A"), [{"root": "unterlagen", "path": w["path"],
                                                           "sha256": sha(b"A")}])
        assert ok["deleted"] and not (inbox / "a.pdf").exists()
        assert list((tmp_path / "Ablagebiber-Papierkorb").rglob("a.pdf"))
        for path in ("../x.pdf", "a/../../x.pdf", "_neu/x.pdf", ""):
            with pytest.raises(StorageError):
                await s.write("unterlagen", path, b"x")
    asyncio.run(run())


def test_local_refuses_folders_outside_share(tmp_path):
    s = LocalStorage("/data/inbox", "/etc", tmp_path, bases=("/share",))
    with pytest.raises(StorageError):
        asyncio.run(s.health())


class FakeDrive:
    """Nur die Aufrufe der Drive API v3, die Ablagebiber nutzt."""

    def __init__(self):
        self.files = {}
        self.calls = []

    def add(self, name, parent, data=None, mime="application/pdf", **extra):
        fid = uuid.uuid4().hex
        f = {"id": fid, "name": name, "mimeType": mime, "parents": [parent], "modifiedTime": "2026-01-01T00:00:00Z",
             "trashed": False, "description": ""} | extra
        if data is not None:
            f |= {"size": str(len(data)), "sha256Checksum": sha(data), "_data": data}
        self.files[fid] = f
        return f

    @staticmethod
    def public(f):
        return {k: v for k, v in f.items() if not k.startswith("_")}

    def app(self):
        async def token(req):
            form = await req.post()
            self.calls.append(dict(form))
            return web.json_response({"access_token": "a", "refresh_token": "r", "expires_in": 3600})

        async def listing(req):
            q = req.query["q"]
            parent = q.split("'")[1]
            name = q.split("name='")[1].rsplit("'", 1)[0] if "name='" in q else None
            return web.json_response({"files": [self.public(f) for f in self.files.values()
                                                if parent in f["parents"] and not f["trashed"]
                                                and (name is None or f["name"] == name)]})

        async def create(req):
            b = await req.json()
            return web.json_response(self.public(self.add(b["name"], b["parents"][0], mime=b["mimeType"])))

        async def upload(req):
            raw = await req.read()
            boundary = req.headers["Content-Type"].split("boundary=")[1].encode()
            parts = raw.split(b"--" + boundary)
            meta = json.loads(parts[1].split(b"\r\n\r\n", 1)[1])
            data = parts[2].split(b"\r\n\r\n", 1)[1][:-2]
            f = self.add(meta["name"], meta["parents"][0], data, description=meta["description"])
            return web.json_response(self.public(f))

        async def get(req):
            f = self.files.get(req.match_info["id"])
            if not f:
                raise web.HTTPNotFound()
            if req.query.get("alt") == "media":
                return web.Response(body=f["_data"])
            return web.json_response(self.public(f))

        async def patch(req):
            f = self.files[req.match_info["id"]]
            f.update(await req.json())
            if "addParents" in req.query:
                f["parents"] = [req.query["addParents"]]
            return web.json_response(self.public(f))

        async def about(_):
            return web.json_response({"user": {}})

        app = web.Application(client_max_size=20 * 1024 * 1024)
        r = app.router
        r.add_post("/token", token)
        r.add_get("/drive/files", listing)
        r.add_post("/drive/files", create)
        r.add_get("/drive/about", about)
        r.add_post("/upload/files", upload)
        r.add_get("/drive/files/{id}", get)
        r.add_patch("/drive/files/{id}", patch)
        return app


def drive_setup(tmp_path, server):
    base = str(server.make_url("")).rstrip("/")
    return GoogleDriveStorage("cid", "secret", "Ablagebiber/Eingang", "Ablagebiber/Unterlagen", tmp_path,
                              api=base + "/drive", upload=base + "/upload", token_url=base + "/token")


def test_drive_login_uses_pkce_and_checks_state(tmp_path):
    async def run():
        fake = FakeDrive()
        async with TestServer(fake.app()) as server:
            s = drive_setup(tmp_path, server)
            url = s.auth_url()
            assert "code_challenge_method=S256" in url and "access_type=offline" in url
            with pytest.raises(StorageError):
                await s.connect("http://127.0.0.1:8766/?code=x&state=falsch")
            state = url.split("state=")[1].split("&")[0]
            await s.connect(f"http://127.0.0.1:8766/?state={state}&code=abc")
            assert s.connected and fake.calls[0]["code"] == "abc" and fake.calls[0]["code_verifier"]
            assert (tmp_path / "google_token.json").stat().st_mode & 0o777 == 0o600
            await s.close()
    asyncio.run(run())


def test_drive_tags_in_description():
    d = with_tags("Notiz", ["Max", "Steuer"])
    assert d.startswith("Notiz") and tags_from(d) == ["Max", "Steuer"] and with_tags(d, []) == "Notiz"


@pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract fehlt")
@pytest.mark.parametrize("kind", ["local", "google_drive"])
def test_worker_sorts_end_to_end(tmp_path, kind):
    """Ein Scan im Eingang landet mit Tags in der Ablage, das Original verschwindet aus dem Eingang."""
    async def run():
        fake = FakeDrive()
        async with TestServer(fake.app()) as server:
            cfg = Config(mode="live", ocr_languages="deu", storage=kind, family_name="Mustermann",
                         household=[{"name": "Max"}])
            w = Worker(cfg, DB(tmp_path / "d.db"))
            scan = jpeg_bytes(text_image(LETTER))
            if kind == "local":
                w.storage = local(tmp_path)
                await w.storage.health()
                (tmp_path / "Unterlagen/Eingang/scan.jpg").write_bytes(scan)
                import os
                os.utime(tmp_path / "Unterlagen/Eingang/scan.jpg", (0, 0))
            else:
                w.storage = drive_setup(tmp_path, server)
                (tmp_path / "google_token.json").write_text(json.dumps({"refresh_token": "r"}))
                fake.add("scan.jpg", await w.storage._root_id("inbox"), scan)
            w.pipe.storage = w.storage
            w.llm = w.clf.llm = FakeLLM(ANSWER)
            w.llm.model = cfg.llm_model
            await w.tick()  # erster Durchlauf: Größe merken
            await w.tick()
            assert w.state == "bereit", w.state
            assert await w.storage.list("inbox") == []
            files = await w.storage.list("unterlagen")
            pdf = next(f for f in files if f["path"].endswith(".pdf"))
            assert pdf["path"].startswith("Kontoauszüge/2026/") and "Max" in pdf["tags"]
            assert any(f["path"].endswith(".jpg") for f in files)  # Original bleibt daneben
            # Im Panel ändern: beide Dateien ziehen um. Zurücknehmen: das Original liegt wieder im Eingang.
            doc_id = w.recent[0]["doc_id"]
            values = dict(w.docs.get(doc_id)["data"], doc_type="Vertrag", institution="Musterbank", kurzname="", periode="")
            await w.desk.correct(doc_id, values)
            stem = "Verträge/Musterbank/Vertrag Max Musterbank - 14.03.2026"
            files = {f["path"]: f for f in await w.storage.list("unterlagen")}
            assert set(files) == {stem + ".pdf", stem + ".jpg"} and "Prüfen" not in files[stem + ".pdf"]["tags"]
            await w.desk.undo(doc_id)
            assert await w.storage.list("unterlagen") == []
            assert await w.storage.read("inbox", "scan.jpg") == scan
            await w.storage.close()
    asyncio.run(run())
