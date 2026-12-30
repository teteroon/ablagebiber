"""OneDrive gegen einen nachgebauten Graph-Dienst (nur die Aufrufe, die Ablagebiber nutzt)."""
import asyncio
import hashlib
import json
import shutil
import uuid

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ablagebiber.config import Config
from ablagebiber.db import DB
from ablagebiber.storage import StorageError, onedrive
from ablagebiber.storage.onedrive import OneDriveStorage, clean_name, quickxor
from ablagebiber.web import create_app
from ablagebiber.worker import Worker
from fakes import FakeLLM
from helpers import LETTER, jpeg_bytes, text_image
from test_pipeline import ANSWER

sha = lambda b: hashlib.sha256(b).hexdigest()
OLD = "2026-01-01T00:00:00Z"


class FakeGraph:
    def __init__(self):
        self.items = {"root": {"id": "root", "name": "root", "folder": {}, "parentReference": {}}}
        self.trash = []
        self.calls = []
        self.refresh = "r1"
        self.access = "a1"
        self.pending = 1
        self.fail = []  # (Status, Header) für die nächsten Aufrufe
        self.alter = lambda data: data  # OneDrive für Firmen verändert manche Office-Dateien
        self.page = 2

    def add(self, name, parent, data=None, **extra):
        i = {"id": "ID!" + uuid.uuid4().hex, "name": name, "parentReference": {"id": parent}, "eTag": uuid.uuid4().hex,
             "lastModifiedDateTime": OLD} | extra
        if data is None:
            i["folder"] = {}
        else:
            i |= {"_data": data, "size": len(data), "file": {"hashes": {"quickXorHash": quickxor(data)}}}
        self.items[i["id"]] = i
        return i

    def change(self, item, data):
        item |= {"_data": data, "size": len(data), "eTag": uuid.uuid4().hex,
                 "file": {"hashes": {"quickXorHash": quickxor(data)}}}

    def kids(self, parent):
        return [i for i in self.items.values() if i["parentReference"].get("id") == parent]

    def child(self, parent, name):
        return next((i for i in self.kids(parent) if i["name"].lower() == name.lower()), None)

    def path(self, item):
        parts = []
        while item["id"] != "root":
            parts.insert(0, item["name"])
            item = self.items[item["parentReference"]["id"]]
        return "/".join(parts)

    @staticmethod
    def public(i, status=200):
        return web.json_response({k: v for k, v in i.items() if not k.startswith("_")}, status=status)

    @staticmethod
    def error(status, code):
        return web.json_response({"error": {"code": code, "message": "Test"}}, status=status)

    def app(self):
        async def device(req):
            self.calls.append(dict(await req.post()))
            return web.json_response({"device_code": "geheim", "user_code": "ABCD1234", "interval": 1,
                                      "verification_uri": "https://login.example/link", "expires_in": 900})

        async def token(req):
            form = dict(await req.post())
            self.calls.append(form)
            if form["grant_type"] == "refresh_token":
                if form["refresh_token"] != self.refresh:
                    return web.json_response({"error": "invalid_grant", "error_description": "AADSTS70000: x"}, status=400)
            elif self.pending:
                self.pending -= 1
                return web.json_response({"error": "authorization_pending"}, status=400)
            n = int(self.refresh[1:]) + 1
            self.refresh, self.access = f"r{n}", f"a{n}"
            return web.json_response({"access_token": self.access, "refresh_token": self.refresh, "expires_in": 3600})

        async def graph(req):
            if self.fail:
                status, headers = self.fail.pop(0)
                return web.Response(status=status, headers=headers)
            if req.headers.get("Authorization") != f"Bearer {self.access}":
                return self.error(401, "InvalidAuthenticationToken")
            path = req.match_info["path"]
            if path == "root":
                return self.public(self.items["root"])
            ref, _, name = path.removeprefix("items/").partition(":/")
            iid, _, verb = ref.partition("/")
            item = self.items.get(iid)
            if item is None:
                return self.error(404, "itemNotFound")
            if name:
                name, upload, _ = name.partition(":/content")
                found = self.child(iid, name)
                if not upload:
                    return self.public(found) if found else self.error(404, "itemNotFound")
                assert req.query["@microsoft.graph.conflictBehavior"] == "fail"
                if found:
                    return self.error(409, "nameAlreadyExists")
                return self.public(self.add(name, iid, self.alter(await req.read())), 201)
            if verb == "children" and req.method == "GET":
                skip, kids = int(req.query.get("$skiptoken", 0)), self.kids(iid)
                out = {"value": [{k: v for k, v in i.items() if not k.startswith("_")}
                                 for i in kids[skip:skip + self.page]]}
                if skip + self.page < len(kids):
                    out["@odata.nextLink"] = str(req.url.with_query({"$skiptoken": skip + self.page}))
                return web.json_response(out)
            if verb == "children":
                b = await req.json()
                assert b["@microsoft.graph.conflictBehavior"] == "fail"
                return self.error(409, "nameAlreadyExists") if self.child(iid, b["name"]) else \
                    self.public(self.add(b["name"], iid), 201)
            if verb == "content":
                if req.query.get("format") == "pdf":
                    return web.Response(body=b"%PDF" + item["_data"])
                # Anderer Rechnername wie beim echten Dienst: dort darf der Zugriffstoken nicht ankommen
                raise web.HTTPFound(str(req.url.with_host("localhost").with_path(f"/download/{iid}")))
            if req.method == "DELETE":
                if req.headers.get("If-Match", item["eTag"]) != item["eTag"]:
                    return self.error(412, "preconditionFailed")
                self.trash.append(self.items.pop(iid))
                return web.Response(status=204)
            if req.method == "PATCH":
                b = await req.json()
                if self.child(b["parentReference"]["id"], b["name"]):
                    return self.error(409, "nameAlreadyExists")
                item |= {"name": b["name"], "parentReference": b["parentReference"]}
            return self.public(item)

        async def download(req):
            assert "Authorization" not in req.headers
            return web.Response(body=self.items[req.match_info["id"]]["_data"])

        app = web.Application(client_max_size=20 * 1024 * 1024)
        app.router.add_post("/consumers/oauth2/v2.0/devicecode", device)
        app.router.add_post("/consumers/oauth2/v2.0/token", token)
        app.router.add_get("/download/{id}", download)
        app.router.add_route("*", "/v1.0/me/drive/{path:.+}", graph)
        return app


def setup(tmp_path, server, login=True):
    base = str(server.make_url("")).rstrip("/")
    if login:
        (tmp_path / "onedrive_token.json").write_text(
            json.dumps({"refresh_token": "r1", "client_id": "cid", "tenant": "consumers"}))
    return OneDriveStorage("cid", "", "Ablagebiber/Eingang", "Ablagebiber", tmp_path, api=base + "/v1.0", login=base)


def with_graph(tmp_path, test, login=True):
    async def run():
        fake = FakeGraph()
        async with TestServer(fake.app()) as server:
            s = setup(tmp_path, server, login)
            try:
                await test(fake, s)
            finally:
                await s.close()
    asyncio.run(run())


def test_quickxor_known_values():
    # Gegengeprüft mit einer unabhängigen Umsetzung (PyPI: quickxorhash)
    assert quickxor(b"") == "AAAAAAAAAAAAAAAAAAAAAAAAAAA="
    assert quickxor(b"J") == "SgAAAAAAAAAAAAAAAQAAAAAAAAA="
    assert quickxor(b"Ablagebiber" * 50) == "2DKVtbHI8EeyKR+h2E8CsGFrZw8="


@pytest.mark.parametrize("name,clean", [
    ("Rechnung.pdf", "Rechnung.pdf"), ("Muster Co.", "Muster Co"), ("a:b?.pdf", "a-b-.pdf"), ("CON", "CON-"),
    ("con.pdf", "con-.pdf"), ("~$Brief.docx", "Brief.docx"), (" x ", "x"), ("Konto.pdf", "Konto.pdf")])
def test_names_onedrive_accepts(name, clean):
    assert clean_name(name) == clean


def test_login_with_device_code(tmp_path, monkeypatch):
    async def test(fake, s):
        with pytest.raises(StorageError):
            await s.finish_login()  # noch nicht gestartet
        assert not s.connected
        d = await s.start_login()
        assert d == {"url": "https://login.example/link", "code": "ABCD1234", "interval": 1}
        assert "offline_access" in fake.calls[0]["scope"] and "client_secret" not in fake.calls[0]
        assert await s.finish_login() is False
        n = len(fake.calls)
        assert await s.finish_login() is False and len(fake.calls) == n  # nicht schneller fragen als erlaubt
        s._device["next"] = 0
        assert await s.finish_login() is True and s.connected
        assert (tmp_path / "onedrive_token.json").stat().st_mode & 0o777 == 0o600
        assert (await s.health())["ok"]
        s.client_id = "andere"
        assert not s.connected  # Token gehört zu einer anderen Registrierung
    with_graph(tmp_path, test, login=False)


def test_refresh_token_is_replaced(tmp_path):
    async def test(fake, s):
        await asyncio.gather(*(s._bearer() for _ in range(5)))
        assert len(fake.calls) == 1  # nur eine Erneuerung
        assert json.loads((tmp_path / "onedrive_token.json").read_text())["refresh_token"] == "r2"
        fake.access = "widerrufen"  # der alte Zugriff gilt nicht mehr: einmal neu holen
        assert (await s.health())["ok"] and fake.refresh == "r3"
        fake.refresh, s._access = "r9", ("", 0)
        with pytest.raises(StorageError, match="neu verbinden"):
            await s.health()
    with_graph(tmp_path, test)


def test_waits_when_throttled(tmp_path):
    async def test(fake, s):
        fake.fail = [(429, {"Retry-After": "0"}), (503, {"Retry-After": "0"})]
        assert (await s.health())["ok"]
        fake.fail = [(429, {"Retry-After": "3600"})]
        with pytest.raises(StorageError) as e:
            await s.health()
        assert e.value.status == 429 and not fake.fail
    with_graph(tmp_path, test)


def test_list_skips_foreign_items_and_the_inbox(tmp_path):
    async def test(fake, s):
        await s.health()
        inbox, archive = await s._root_id("inbox"), await s._root_id("unterlagen")
        fake.add("scan.pdf", inbox, b"S")
        year = fake.add("2026", archive)["id"]
        for i in range(5):  # mehrere Seiten
            fake.add(f"{i}.pdf", year, b"%d" % i)
        fake.add("geteilt", archive, remoteItem={"id": "x"})
        fake.add("Notizbuch", archive, package={"type": "oneNote"})
        fake.add("~$Brief.docx", archive, b"x")
        fake.add("notiz.txt", archive, b"x")
        assert [f["path"] for f in await s.list("inbox")] == ["scan.pdf"]
        files = await s.list("unterlagen")
        assert sorted(f["path"] for f in files) == [f"2026/{i}.pdf" for i in range(5)]
        assert not any(f["xattrs"] for f in files)
        files = await s.list("unterlagen", fill_sha=True)
        assert {f["xattrs"]["app.ablagebiber.sha256"] for f in files} == {sha(b"%d" % i) for i in range(5)}
        fake.change(fake.child(year, "0.pdf"), b"neu")  # geänderter Inhalt: gemerkte Prüfsumme verfällt
        assert {f["path"] for f in await s.list("unterlagen") if not f["xattrs"]} == {"2026/0.pdf"}
    with_graph(tmp_path, test)


def test_write_never_overwrites_and_uses_real_names(tmp_path):
    async def test(fake, s):
        a = await s.write("unterlagen", "Verträge/50% #1.pdf", b"A", ["Max"], {"app.ablagebiber.meta": "{}", "x": "y"})
        assert a == {"path": "Verträge/50% #1.pdf", "sha256": sha(b"A"), "tags": ["Max"], "tags_ok": True}
        b = await s.write("unterlagen", "verträge/50% #1.PDF", b"B")
        assert b["path"] == "Verträge/50% #1 (2).PDF"  # vorhandener Ordner, freier Name
        assert await s.read("unterlagen", a["path"]) == b"A"
        f = {f["path"]: f for f in await s.list("unterlagen")}[a["path"]]
        assert f["tags"] == ["Max"] and set(f["xattrs"]) == {"app.ablagebiber.meta", "app.ablagebiber.sha256"}
        assert await s.tags("unterlagen", a["path"], add=["Steuer\n6"], remove=["Max"]) == ["Steuer"]
        for path in ("../x.pdf", "_neu/x.pdf", ""):
            with pytest.raises(StorageError):
                await s.write("unterlagen", path, b"x")
    with_graph(tmp_path, test)


def test_write_reports_what_was_really_stored(tmp_path):
    async def test(fake, s):
        fake.alter = lambda data: data + b" veraendert"
        w = await s.write("unterlagen", "a.docx", b"A")
        assert w["sha256"] == sha(b"A veraendert")  # die Pipeline bricht dann ab und behält das Original
    with_graph(tmp_path, test)


def test_delete_needs_proven_copy(tmp_path):
    async def test(fake, s):
        await s.health()
        src = fake.add("a.pdf", await s._root_id("inbox"), b"A")
        w = await s.write("unterlagen", "K/a.pdf", b"A")
        other = await s.write("unterlagen", "K/b.pdf", b"B")
        keep = [{"root": "unterlagen", "path": w["path"], "sha256": sha(b"A")}]
        with pytest.raises(StorageError):
            await s.delete("inbox", "a.pdf", sha(b"A"), [])
        for copies in ([{"root": "unterlagen", "path": other["path"], "sha256": sha(b"B")}],
                       [{"root": "unterlagen", "path": other["path"], "sha256": sha(b"A")}],
                       [{"root": "unterlagen", "path": "fehlt.pdf", "sha256": sha(b"A")}]):
            assert not (await s.delete("inbox", "a.pdf", sha(b"A"), copies))["deleted"]
        assert not (await s.delete("inbox", "a.pdf", sha(b"X"), keep))["deleted"]
        copy = fake.child(fake.child(await s._root_id("unterlagen"), "K")["id"], "a.pdf")
        fake.change(copy, b"kaputt")  # Kopie nachträglich verändert
        assert not (await s.delete("inbox", "a.pdf", sha(b"A"), keep))["deleted"]
        fake.change(copy, b"A")
        # Datei ändert sich zwischen Prüfung und Löschen
        real = s._trash

        async def late(item):
            fake.change(src, b"neu")
            return await real(item)
        s._trash = late
        assert not (await s.delete("inbox", "a.pdf", sha(b"A"), keep))["deleted"] and not fake.trash
        s._trash = real
        fake.change(src, b"A")
        assert (await s.delete("inbox", "a.pdf", sha(b"A"), keep))["deleted"]
        assert [i["name"] for i in fake.trash] == ["a.pdf"]
    with_graph(tmp_path, test)


def test_move_cleanup_and_office(tmp_path):
    async def test(fake, s):
        await s.health()
        inbox = await s._root_id("inbox")
        sub = fake.add("Stapel", inbox)["id"]
        fake.add("a.docx", sub, b"A")
        fake.add("frisch", inbox, lastModifiedDateTime="2999-01-01T00:00:00Z")
        await s.list("inbox")
        assert await s.convert_office("inbox", "Stapel/a.docx") == b"%PDFA"
        with pytest.raises(StorageError):
            await s.convert_office("inbox", "Stapel/a.pages")
        assert (await s.cleanup())["removed"] == []
        await s.write("unterlagen", "K/a.docx", b"B")
        mv = await s.move("inbox", "Stapel/a.docx", "unterlagen", "K/a.docx", ["Max"])
        assert mv["path"] == "K/a (2).docx" and await s.read("unterlagen", mv["path"]) == b"A"
        assert (await s.cleanup())["removed"] == ["Stapel"]  # „frisch“ bleibt: dort wird vielleicht gerade kopiert
    with_graph(tmp_path, test)


def test_folder_deleted_by_hand_is_created_again(tmp_path):
    async def test(fake, s):
        await s.health()
        fake.items.pop(await s._root_id("inbox"))
        assert (await s.health())["ok"] and await s.list("inbox") == []
        s.folders["unterlagen"] = "ablagebiber/eingang/Ablage"
        with pytest.raises(StorageError):
            await s.health()
    with_graph(tmp_path, test)


def test_folder_vanishes_while_listing(tmp_path):
    async def test(fake, s):
        await s.health()
        archive = await s._root_id("unterlagen")
        gone = fake.add("weg", archive)["id"]
        fake.add("a.pdf", archive, b"A")
        real = s._children

        async def children(folder):
            if folder == gone:
                fake.items.pop(gone)
            return await real(folder)
        s._children = children
        assert [f["path"] for f in await s.list("unterlagen")] == ["a.pdf"]
        fake.items.pop(archive)
        with pytest.raises(StorageError):  # nie als leere Ablage ausgeben
            await s.list("unterlagen")
    with_graph(tmp_path, test)


def test_token_only_goes_to_graph(tmp_path):
    async def test(fake, s):
        with pytest.raises(StorageError):
            await s._call("GET", "https://boese.example/v1.0/me")
    with_graph(tmp_path, test)


def test_panel_login_route(tmp_path):
    async def test(fake, s):
        w = Worker(Config(storage="onedrive"), DB(tmp_path / "d.db"))
        assert isinstance(w.storage, onedrive.OneDriveStorage)
        await w.storage.close()
        w.storage = s
        async with TestClient(TestServer(create_app(w))) as c:
            assert (await (await c.get("/api/status")).json())["storage_connected"] is False
            assert (await (await c.post("/api/onedrive/start", json={})).json())["code"] == "ABCD1234"
            fake.pending = 0
            assert (await (await c.post("/api/onedrive/finish", json={})).json()) == {"connected": True}
            assert (await (await c.get("/api/status")).json())["storage_connected"] is True
            assert (await c.post("/api/gdrive/auth", json={})).status == 400
    with_graph(tmp_path, test, login=False)


@pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract fehlt")
def test_worker_sorts_end_to_end(tmp_path):
    async def test(fake, s):
        cfg = Config(mode="live", ocr_languages="deu", storage="onedrive", family_name="Mustermann",
                     household=[{"name": "Max"}])
        w = Worker(cfg, DB(tmp_path / "d.db"))
        await w.storage.close()
        w.storage = w.pipe.storage = s
        scan = jpeg_bytes(text_image(LETTER))
        fake.add("scan.jpg", await s._root_id("inbox"), scan)
        w.llm = w.clf.llm = FakeLLM(ANSWER)
        w.llm.model = cfg.llm_model
        await w.tick()
        await w.tick()
        assert w.state == "bereit", w.state
        assert await s.list("inbox") == [] and [i["name"] for i in fake.trash] == ["scan.jpg"]
        files = await s.list("unterlagen")
        assert {f["path"].rsplit(".", 1)[1] for f in files} == {"pdf", "jpg"}
        assert all(f["path"].startswith("Kontoauszüge/2026/") and "Max" in f["tags"] for f in files)
        doc_id = w.recent[0]["doc_id"]
        await w.desk.correct(doc_id, dict(w.docs.get(doc_id)["data"], doc_type="Vertrag", institution="Musterbank",
                                          kurzname="", periode=""))
        stem = "Verträge/Musterbank/Vertrag Max Musterbank - 14.03.2026"
        assert {f["path"] for f in await s.list("unterlagen")} == {stem + ".pdf", stem + ".jpg"}
        await w.desk.undo(doc_id)
        assert await s.list("unterlagen") == [] and await s.read("inbox", "scan.jpg") == scan
    with_graph(tmp_path, test)
