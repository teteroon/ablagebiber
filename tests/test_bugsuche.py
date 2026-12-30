"""Fehler aus der Bugsuche: jeder Test schlug vor der Behebung fehl."""
import asyncio
import json
import os
import time
from datetime import date

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ablagebiber import dedup, taxonomy
from ablagebiber.desk import DeskError
from ablagebiber.extract import extract
from ablagebiber.llm import LLMError
from ablagebiber.storage import StorageError
from ablagebiber.storage.gdrive import CONVERT_COPY, GoogleDriveStorage
from ablagebiber.storage.local import LocalStorage
from ablagebiber.web import create_app
from helpers import jpeg_bytes, text_image, text_pdf
from test_desk import ANSWER, NEW, OLD, TEXT, feed, worker

UNKLAR = dict(ANSWER, dokumenttyp="Sonstiges", konfidenz=0.3)


async def sonstiges(tmp_path):
    """Ein Dokument unter Sonstiges, dessen Wartezeit für den nächsten Versuch abgelaufen ist."""
    w = worker(tmp_path, answer=UNKLAR)
    w.llm_ok = True
    w.cfg.sonstiges_reprocess_days = 0
    _, out = await feed(w)
    assert out.target.startswith("Sonstiges/")
    return w, out


def meta(w, path):
    return json.loads(w.storage.x[("unterlagen", path)]["app.ablagebiber.meta"])


# -- Erneuter Versuch für „Sonstiges“ ----------------------------------------
@pytest.mark.parametrize("ausfall", [False, True])
def test_bestaetigung_waehrend_neuem_versuch_bleibt(tmp_path, ausfall):
    async def run():
        w, out = await sonstiges(tmp_path)
        echt = w.clf.classify

        async def classify(*a, **kw):
            await w.desk.confirm(out.doc_id)  # Klick auf „Stimmt“, während das Modell rechnet
            if ausfall:
                raise RuntimeError("Fehler")
            return await echt(*a, **kw)
        w.clf.classify = classify
        await w._phase_sonstiges()
        assert meta(w, out.target).get("bestaetigt")
    asyncio.run(run())


def test_tag_von_hand_entfernt_zaehlt_als_bestaetigt(tmp_path):
    async def run():
        w, out = await sonstiges(tmp_path)
        await w.storage.tags("unterlagen", out.target, remove=["Prüfen"])
        await w._build_index()
        assert w.docs.get(out.doc_id)["status"] == "bestaetigt"
        w.llm.answer = ANSWER
        await w._phase_sonstiges()
        assert list(w.storage.fs["unterlagen"]) == [out.target]
    asyncio.run(run())


def test_modellausfall_verbraucht_keinen_versuch(tmp_path):
    async def run():
        w, out = await sonstiges(tmp_path)

        async def aus(*a, **kw):
            raise LLMError("nicht erreichbar")
        echt, w.clf.classify = w.clf.classify, aus
        for _ in range(3):
            w.llm_ok = True
            await w._phase_sonstiges()
        w.clf.classify, w.llm.answer, w.llm_ok = echt, ANSWER, True
        await w._phase_sonstiges()
        assert list(w.storage.fs["unterlagen"]) == [OLD]
    asyncio.run(run())


# -- Eingang -------------------------------------------------------------------
def test_modellausfall_zaehlt_nicht_als_fehlversuch(tmp_path):
    async def run():
        w = worker(tmp_path)
        await w.storage.write("inbox", "a.pdf", text_pdf(TEXT))
        w._stable = lambda f: True
        w._backoff_ok = lambda p: True
        fehler = LLMError("nicht erreichbar")

        async def process(f):
            raise fehler
        w.pipe.process = process
        for _ in range(6):
            await w._phase_inbox()
        fehler = StorageError(500, "kurz weg")
        await w._phase_inbox()
        assert not w.pipe.held.items
    asyncio.run(run())


def test_modellausfall_wartet_vor_neuem_versuch(tmp_path):
    async def run():
        w = worker(tmp_path)
        await w.storage.write("inbox", "a.pdf", text_pdf(TEXT))
        w._stable = lambda f: True
        n = 0

        async def process(f):
            nonlocal n
            n += 1
            raise LLMError("nicht erreichbar")
        w.pipe.process = process
        await w._phase_inbox()
        await w._phase_inbox()
        assert n == 1
    asyncio.run(run())


def test_datei_mit_datum_in_der_zukunft_wird_verarbeitet(tmp_path):
    w = worker(tmp_path)
    f = {"path": "scan.pdf", "size": 10, "mtime": time.time() + 86400 * 300}
    assert not w._stable(f) and w._stable(f)
    gerade = {"path": "neu.pdf", "size": 10, "mtime": time.time() + 2}  # Uhren weichen leicht ab
    assert not w._stable(gerade) and not w._stable(gerade)


def test_nicht_verarbeitbare_im_schattenmodus_erneut_versuchen(tmp_path):
    async def run():
        w = worker(tmp_path, "shadow")
        w._stable = lambda f: True
        await w.storage.write("inbox", "leer.pdf", text_pdf([]))
        await w.storage.write("inbox", "gut.pdf", text_pdf(TEXT))
        await w._phase_inbox()
        assert len(w._shadow_seen) == 2
        async with TestClient(TestServer(create_app(w))) as c:
            assert (await c.post("/api/control", json={"action": "retry_failed"})).status == 200
        assert [k.split("|")[0] for k in w._shadow_seen] == ["gut.pdf"]
        assert [k.split("|")[0] for k in w.db.meta_get("shadow_seen")] == ["gut.pdf"]
    asyncio.run(run())


# -- Panel ---------------------------------------------------------------------
def test_zusammengefuehrter_absender_bleibt_zusammen(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, out = await feed(w)
        keep = w.db.institution_upsert("Musterfunk", source="manual")
        drop = next(i["id"] for i in w.db.institutions() if i["name"] == "Musterfunk Service")
        async with TestClient(TestServer(create_app(w))) as c:
            assert (await c.post("/api/institutions/merge", json={"keep": keep, "drop": drop})).status == 200
            fields = (await (await c.get(f"/api/documents/{out.doc_id}")).json())["fields"]
            assert fields["institution"] == "Musterfunk"
            r = await c.post(f"/api/documents/{out.doc_id}/correct", json={"fields": dict(fields, doc_date="2026-03-15")})
            assert r.status == 200
        assert w.inst.names() == ["Musterfunk"] and w.inst.exact("Musterfunk Service") == "Musterfunk"
        assert w.db.institutions()[0]["doc_count"] == 1
    asyncio.run(run())


def test_umbenannter_absender_kommt_nicht_zurueck(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, out = await feed(w)
        i = w.db.institutions()[0]
        async with TestClient(TestServer(create_app(w))) as c:
            await c.post("/api/institutions", json={"id": i["id"], "name": "Funkhaus", "aliases": [], "roles": []})
            fields = (await (await c.get(f"/api/documents/{out.doc_id}")).json())["fields"]
            await c.post(f"/api/documents/{out.doc_id}/correct", json={"fields": dict(fields, doc_date="2026-03-15")})
        assert w.inst.names() == ["Funkhaus"]
    asyncio.run(run())


def test_absender_ohne_namen_wird_abgelehnt(tmp_path):
    async def run():
        w = worker(tmp_path)
        i = w.db.institution_upsert("Musterfunk")
        async with TestClient(TestServer(create_app(w))) as c:
            for body in ({"name": "  "}, {"id": i, "name": ""}, {"id": i, "name": None}):
                assert (await c.post("/api/institutions", json=body)).status == 400
        assert [x["name"] for x in w.db.institutions()] == ["Musterfunk"]
    asyncio.run(run())


def test_bestaetigen_nach_zuruecknehmen_wird_abgelehnt(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, out = await feed(w)
        lesen = w.storage.read

        async def langsam(*a):
            await asyncio.sleep(0.01)
            return await lesen(*a)
        w.storage.read = langsam
        undo, confirm = await asyncio.gather(w.desk.undo(out.doc_id), w.desk.confirm(out.doc_id), return_exceptions=True)
        assert undo["status"] == "zurueckgenommen" and isinstance(confirm, DeskError)
        assert w.docs.get(out.doc_id)["status"] == "zurueckgenommen"
    asyncio.run(run())


def test_gleichnamige_absender_beim_korrigieren(tmp_path):
    """„… GmbH“ und „… AG“ gelten beim Abgleich als gleich, stehen aber beide im Register."""
    async def run():
        w = worker(tmp_path, answer=dict(ANSWER, institution="Musterfunk AG", absender="Musterfunk AG"))
        _, out = await feed(w)
        w.db.institution_upsert("Musterfunk GmbH", source="manual")
        w.inst.reload()
        r = await w.desk.correct(out.doc_id, dict(NEW, institution="Musterfunk GmbH"))
        assert r["fields"]["institution"] == "Musterfunk GmbH" and r["status"] == "korrigiert"
    asyncio.run(run())


def test_fehlermeldung_verschwindet_wenn_ablage_wieder_da_ist(tmp_path):
    async def run():
        w = worker(tmp_path)
        w.llm.model = w.cfg.llm_model
        await w._check_backends()
        w._llm_checked = time.time() - 60
        echt = w.storage.health

        async def weg():
            raise StorageError(503, "weg")
        w.storage.health = weg
        await w._check_backends()
        assert "weg" in w.last_error
        w.storage.health = echt
        await w._check_backends()
        assert w.storage_ok and w.last_error == ""
    asyncio.run(run())


@pytest.fixture
def berlin(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_heute_beginnt_um_mitternacht_ortszeit(tmp_path, monkeypatch, berlin):
    w = worker(tmp_path)
    halb_eins = time.mktime((2026, 7, 1, 0, 30, 0, 0, 0, -1))
    w.db.run(file="gestern.pdf", outcome="sorted", ts=halb_eins - 3600)
    w.db.run(file="heute.pdf", outcome="sorted", ts=halb_eins - 60)
    monkeypatch.setattr("ablagebiber.db.time.time", lambda: halb_eins)
    s = w.db.stats()
    assert s["runs_today"] == 1
    assert {r["m"]: r["c"] for r in s["by_month"]} == {"2026-06": 1, "2026-07": 1}


# -- Datum und Dateiname ---------------------------------------------------------
def test_iso_geburtsdatum_ist_kein_dokumentdatum():
    ex = extract("Geburtsdatum: 1990-01-01\nBefund vom Labor\nerstellt 2026-03-14")
    assert date(1990, 1, 1) in ex.bad_dates and date(2026, 3, 14) not in ex.bad_dates


def test_langer_dateiname_behaelt_das_datum():
    name = taxonomy.build_filename("Vertrag", ["Erika", "Max"], "Ä" * 60, "ü" * 40, date(2026, 3, 14), kurzname="ö" * 80)
    assert name.endswith(" - 14.03.2026.pdf") and len(name.encode()) <= 230
    assert taxonomy.parse_filename(name)["date"] == date(2026, 3, 14)


# -- Ablagen ---------------------------------------------------------------------
def test_lokal_verschwundene_datei_stoppt_den_durchlauf_nicht(tmp_path, monkeypatch):
    st = LocalStorage(str(tmp_path / "in"), str(tmp_path / "ab"), tmp_path / "d", bases=(str(tmp_path),))

    async def run():
        await st.health()
        await st.write("inbox", "a.pdf", b"a")
        await st.write("inbox", "b.pdf", b"b")
        echt = os.walk

        def walk(*a, **kw):
            for x in echt(*a, **kw):
                (tmp_path / "in" / "a.pdf").unlink(missing_ok=True)  # der Scanner räumt seine Datei weg
                yield x
        monkeypatch.setattr("ablagebiber.storage.local.os.walk", walk)
        assert [f["path"] for f in await st.list("inbox")] == ["b.pdf"]
    asyncio.run(run())


def test_lokal_ordner_nicht_loeschbar(tmp_path, monkeypatch):
    st = LocalStorage(str(tmp_path / "in"), str(tmp_path / "ab"), tmp_path / "d", bases=(str(tmp_path),))

    async def run():
        await st.health()
        (tmp_path / "in" / "leer").mkdir()

        def rmdir(self):
            raise PermissionError("nicht erlaubt")
        monkeypatch.setattr("pathlib.Path.rmdir", rmdir)
        assert (await st.cleanup())["removed"] == []
    asyncio.run(run())


def test_drive_hilfskopie_nicht_loeschbar(tmp_path):
    st = GoogleDriveStorage("id", "geheim", "E", "A", tmp_path)
    st._files["inbox"]["a.docx"] = {"id": "1", "mimeType": "application/x"}

    async def call(method, url, raw=False, **kw):
        if method == "DELETE":
            raise StorageError(500, "kurz weg")
        if method == "POST":
            assert kw["json"]["name"] == CONVERT_COPY
            return {"id": "2"}
        return b"%PDF"
    st._call = call
    assert asyncio.run(st.convert_office("inbox", "a.docx")) == b"%PDF"


def test_bridge_startet_ohne_namensaufloesung(monkeypatch):
    import ablagebiber_bridge as bridge

    def haengt(*a):
        raise AssertionError("Namensauflösung beim Start")
    monkeypatch.setattr("socket.getfqdn", haengt)
    srv = bridge.Server(("127.0.0.1", 0), bridge.BaseHTTPRequestHandler)
    srv.server_close()
    assert srv.server_port
