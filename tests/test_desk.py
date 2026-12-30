"""Korrigieren, Lernen, Zurücknehmen und Hochladen im Panel."""
import asyncio
import hashlib
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ablagebiber import ocr
from ablagebiber.classifier import Classification
from ablagebiber.config import Config
from ablagebiber.db import DB
from ablagebiber.desk import DeskError
from ablagebiber.storage.local import LocalStorage
from ablagebiber.web import create_app
from ablagebiber.worker import Worker
from conftest import HOUSEHOLD
from fakes import FakeBridge, FakeLLM
from helpers import jpeg_bytes, text_image, text_pdf

TEXT = ["Musterfunk Service", "Herrn Max Mustermann", "Datum: 14.03.2026", "Ihre Rechnung zum Mobilfunk",
        "Rechnungsbetrag 19,99 EUR"]
ANSWER = {"begruendung": "x", "dokumenttyp": "Rechnung", "absender": "Musterfunk Service", "institution": "Musterfunk Service",
          "dokumentdatum": "2026-03-14", "periode": "", "personen": ["Max"], "kurzname": "Mobilfunk Rechnung",
          "steuerrelevant": False, "konfidenz": 0.95}
OLD = "Rechnungen und Nachweise/2026/Mobilfunk Rechnung Max Musterfunk Service - 14.03.2026.pdf"
NEW = {"doc_type": "Vertrag", "institution": "Musterfunk", "personen": ["Erika"], "doc_date": "2026-03-15",
       "periode": "", "kurzname": "", "steuer": False}


def sha(b):
    return hashlib.sha256(b).hexdigest()


def worker(tmp_path, mode="live", storage=None, answer=ANSWER):
    w = Worker(Config(mode=mode, family_name="Mustermann", household=HOUSEHOLD), DB(tmp_path / "w.db"))
    w.storage = w.pipe.storage = storage or FakeBridge()
    w.llm = w.clf.llm = FakeLLM(answer)
    return w


async def feed(w, name="scan.pdf", lines=TEXT):
    data = text_pdf(lines)
    await w.storage.write("inbox", name, data)
    return data, await w.pipe.process({"path": name, "size": len(data)})


def test_korrektur_zieht_um_und_lernt(tmp_path):
    async def run():
        w = worker(tmp_path)
        data, out = await feed(w)
        assert out.target == OLD and out.outcome == "sorted"
        await w.storage.tags("unterlagen", OLD, add=["Eigenes"])
        r = await w.desk.correct(out.doc_id, NEW)
        files = w.storage.fs["unterlagen"]
        want = "Verträge/Musterfunk/Vertrag Erika Musterfunk - 15.03.2026.pdf"
        assert list(files) == [want] == [r["target"]] and files[want] == data
        assert ("unterlagen", OLD) in w.storage.deleted
        assert set(w.storage.tags_[("unterlagen", want)]) == {"Erika", "Eigenes", "ablagebiber"}
        meta = json.loads(w.storage.x[("unterlagen", want)]["app.ablagebiber.meta"])
        assert meta["bestaetigt"] and meta["doc_type"] == "Vertrag" and meta["source_sha256"] == sha(data)
        assert w.index.by_content[sha(data)] == want and OLD not in w.index.files
        run = w.db.q("SELECT * FROM runs")[0]
        assert run["target"] == want and run["doc_type"] == "Vertrag"
        # Der falsche, automatisch angelegte Absender ist wieder weg.
        assert w.inst.names() == ["Musterfunk"]
        assert r["status"] == "korrigiert" and w.docs.review_count() == 0

        # Nächster Brief: Das Modell irrt genauso, die Regel gleicht es aus.
        _, out2 = await feed(w, "b.pdf", TEXT[:2] + ["Datum: 02.04.2026", "Rechnung April"])
        c = out2.classification
        assert (c["doc_type"], c["institution"], c["folder"]) == ("Vertrag", "Musterfunk", "Verträge")
        assert c["personen"] == ["Max"]  # erkannte Personen ändert keine Regel
        assert out2.target.startswith("Verträge/Musterfunk/Vertrag Max Musterfunk")
        assert w.docs.rules()[0]["hits"] == 1
        assert "Musterfunk Service" not in str(w.db.institutions())  # kein Alias des falschen Namens

        # Regel gelöscht: wieder wie vom Modell erkannt.
        w.docs.forget(w.docs.rules()[0]["id"])
        _, out3 = await feed(w, "c.pdf", TEXT[:2] + ["Datum: 03.05.2026", "Rechnung Mai"])
        assert out3.classification["doc_type"] == "Rechnung"
    asyncio.run(run())


def test_regel_verschwindet_wenn_sie_falsch_war(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, a = await feed(w)
        await w.desk.correct(a.doc_id, NEW)
        _, b = await feed(w, "b.pdf", TEXT[:2] + ["Datum: 02.04.2026", "Rechnung April"])
        assert w.docs.rules()
        # Diesmal war das Modell richtig: Korrektur zurück auf das Erkannte löscht die Regel.
        await w.desk.correct(b.doc_id, dict(NEW, doc_type="Rechnung", institution="Musterfunk Service", personen=["Max"]))
        assert w.docs.rules() == []
    asyncio.run(run())


def test_nicht_merken_und_ohne_absender_keine_regel(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, a = await feed(w)
        r = await w.desk.correct(a.doc_id, NEW, learn=False)
        assert r["rule"] is None and w.docs.rules() == []
        rec = {"institution": None, "doc_type": "Rechnung", "personen": []}
        assert w.docs.delta(rec, NEW) is None
        # Personen nur, wenn keine erkannt war; Datum nie.
        rec = {"institution": "X", "doc_type": "Vertrag", "personen": ["Max"]}
        assert w.docs.delta(rec, dict(NEW, institution="X")) is None
        rec["personen"] = []
        assert w.docs.delta(rec, dict(NEW, institution="X"))["set_personen"] == ["Erika"]
    asyncio.run(run())


def test_korrektur_im_schattenmodus_gilt_spaeter_live(tmp_path):
    async def run():
        w = worker(tmp_path, "shadow")
        data, out = await feed(w)
        r = await w.desk.correct(out.doc_id, NEW)
        assert not w.storage.fs["unterlagen"] and w.storage.fs["inbox"] == {"scan.pdf": data}
        assert r["target"].startswith("Verträge/Musterfunk/") and not r["can_undo"]
        live = Worker(Config(mode="live", family_name="Mustermann", household=HOUSEHOLD), w.db)
        live.storage = live.pipe.storage = w.storage
        live.llm = live.clf.llm = FakeLLM(ANSWER)
        out = await live.pipe.process({"path": "scan.pdf"})
        assert out.outcome == "sorted" and out.target == r["target"]
        assert not live.llm.calls  # kein Modellaufruf nötig
        assert live.docs.get(out.doc_id)["status"] == "korrigiert"
        assert "Prüfen" not in w.storage.tags_[("unterlagen", out.target)]
    asyncio.run(run())


def test_abgelegtes_bleibt_im_schattenmodus_unberuehrt(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, out = await feed(w)
        w.cfg.mode = "shadow"
        for job in (w.desk.correct(out.doc_id, NEW), w.desk.confirm(out.doc_id), w.desk.undo(out.doc_id)):
            with pytest.raises(DeskError):
                await job
        assert list(w.storage.fs["unterlagen"]) == [OLD] and not w.docs.rules()
    asyncio.run(run())


def test_fehler_beim_umzug_laesst_alles_beim_alten(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, out = await feed(w)
        w.storage.fail_write = ".pdf"
        with pytest.raises(RuntimeError):
            await w.desk.correct(out.doc_id, NEW)
        w.storage.fail_write = None
        w.storage.fail_delete = "gesperrt"
        with pytest.raises(RuntimeError):
            await w.desk.correct(out.doc_id, NEW)
        assert OLD in w.storage.fs["unterlagen"] and OLD in w.index.files
        assert w.docs.get(out.doc_id)["status"] == "offen" and not w.docs.rules()
        assert w.inst.names() == ["Musterfunk Service"]
    asyncio.run(run())


def test_stimmt_entfernt_tag_und_liste(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, out = await feed(w)  # Absender neu: bitte prüfen
        assert [d["id"] for d in w.docs.review()] == [out.doc_id]
        assert "Prüfen" in w.storage.tags_[("unterlagen", OLD)]
        await w.desk.confirm(out.doc_id)
        assert w.docs.review() == [] and "Prüfen" not in w.storage.tags_[("unterlagen", OLD)]
    asyncio.run(run())


def test_tag_von_hand_entfernt_und_datei_verschoben(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, out = await feed(w)
        st = w.storage
        st.fs["unterlagen"]["Verträge/neu.pdf"] = st.fs["unterlagen"].pop(OLD)
        st.x[("unterlagen", "Verträge/neu.pdf")] = st.x.pop(("unterlagen", OLD))
        st.tags_[("unterlagen", "Verträge/neu.pdf")] = ["Prüfen"]
        await w._build_index()
        assert w.docs.get(out.doc_id)["target"] == "Verträge/neu.pdf" and w.docs.review_count() == 1
        st.tags_[("unterlagen", "Verträge/neu.pdf")] = []
        await w._build_index()
        assert w.docs.review_count() == 0
    asyncio.run(run())


def test_nie_eine_fremde_datei_gleichen_namens(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, out = await feed(w)
        w.storage.fs["unterlagen"][OLD] = b"%PDF fremd"
        w.storage.x[("unterlagen", OLD)] = {"app.ablagebiber.sha256": sha(b"%PDF fremd")}
        await w._build_index()
        for job in (w.desk.correct(out.doc_id, NEW), w.desk.undo(out.doc_id)):
            with pytest.raises(DeskError):
                await job
        assert w.storage.fs["unterlagen"] == {OLD: b"%PDF fremd"}
    asyncio.run(run())


def test_bestaetigtes_sonstiges_wird_nicht_neu_einsortiert(tmp_path):
    async def run():
        w = worker(tmp_path)
        w.llm_ok = True
        _, out = await feed(w)
        await w.desk.correct(out.doc_id, dict(NEW, doc_type="Sonstiges"))
        path = w.docs.get(out.doc_id)["target"]
        meta = json.loads(w.index.files[path]["meta"])
        w.index.files[path]["meta"] = json.dumps(meta | {"processed_at": "2020-01-01T00:00:00+00:00"})
        w.llm.calls.clear()
        await w._phase_sonstiges()
        assert not w.llm.calls and path in w.storage.fs["unterlagen"]
    asyncio.run(run())


def local_worker(tmp_path):
    st = LocalStorage(str(tmp_path / "s/Eingang"), str(tmp_path / "s/Unterlagen"), tmp_path / "data", bases=(str(tmp_path),))
    w = worker(tmp_path, storage=st)
    return w, tmp_path / "s"


def test_zuruecknehmen_pdf_mit_echtem_ordner(tmp_path):
    async def run():
        w, root = local_worker(tmp_path)
        await w.storage.health()
        data, out = await feed(w)
        assert (root / "Unterlagen" / OLD).read_bytes() == data and not (root / "Eingang/scan.pdf").exists()
        r = await w.desk.undo(out.doc_id)
        assert (root / "Eingang/scan.pdf").read_bytes() == data and not (root / "Unterlagen" / OLD).exists()
        assert r["status"] == "zurueckgenommen" and OLD not in w.index.files
        # Wartet im Eingang, bis es freigegeben wird.
        f = (await w.storage.list("inbox"))[0]
        assert w.pipe.held.contains(f["path"], f["size"])
        with pytest.raises(DeskError):
            await w.desk.undo(out.doc_id)
        w.pipe.held.release("scan.pdf")
        again = await w.pipe.process(f)
        assert again.outcome == "sorted" and again.target == OLD
    asyncio.run(run())


def test_foto_korrigieren_und_zuruecknehmen_mit_echtem_ordner(tmp_path, monkeypatch):
    """Das Original wandert mit und kommt unverändert zurück; das PDF liegt im Papierkorb."""
    pdf = text_pdf(TEXT)

    async def fake_ocr(data, ext, languages="deu"):
        return ocr.OcrResult(pdf=pdf, text="\n".join(TEXT), pages=1, page_texts=["\n".join(TEXT)], ocr_applied=True)
    monkeypatch.setattr(ocr, "process", fake_ocr)
    jpg = jpeg_bytes(text_image(TEXT, size=(300, 420)))

    async def run():
        w, root = local_worker(tmp_path)
        await w.storage.write("inbox", "foto.JPG", jpg)
        out = await w.pipe.process({"path": "foto.JPG", "size": len(jpg)})
        r = await w.desk.correct(out.doc_id, NEW)
        archive = root / "Unterlagen"
        assert sorted(p.suffix for p in archive.rglob("*") if p.is_file()) == [".jpg", ".pdf"]
        assert (archive / r["target"]).with_suffix(".jpg").read_bytes() == jpg
        await w.desk.undo(out.doc_id)
        assert not [p for p in archive.rglob("*") if p.is_file()]
        assert [p.read_bytes() for p in (root / "Eingang").iterdir()] == [jpg]
        trash = [p.read_bytes() for p in (root / "Ablagebiber-Papierkorb").rglob("*") if p.is_file()]
        assert pdf in trash and jpg in trash
    asyncio.run(run())


def test_zuruecknehmen_verliert_keine_aenderung_am_pdf(tmp_path, monkeypatch):
    async def fake_ocr(data, ext, languages="deu"):
        return ocr.OcrResult(pdf=text_pdf(TEXT), text="\n".join(TEXT), pages=1, page_texts=["\n".join(TEXT)], ocr_applied=True)
    monkeypatch.setattr(ocr, "process", fake_ocr)
    jpg = jpeg_bytes(text_image(TEXT, size=(300, 420)))

    async def run():
        w = worker(tmp_path)
        w.storage.fs["inbox"]["f.jpg"] = jpg
        out = await w.pipe.process({"path": "f.jpg", "size": len(jpg)})
        w.storage.fs["unterlagen"][OLD] += b"% Notiz"
        with pytest.raises(DeskError):
            await w.desk.undo(out.doc_id)
        assert OLD in w.storage.fs["unterlagen"] and not w.storage.fs["inbox"]
    asyncio.run(run())


def test_absender_vom_falschen_alias_loesen(tmp_path):
    w = worker(tmp_path)
    w.db.institution_upsert("Bank Musterstadt", ["Bank Musterdorf"])
    w.inst.reload()
    assert w.desk._sender("Bank Musterdorf", "Bank Musterstadt", commit=False) == "Bank Musterdorf"
    assert w.inst.exact("Bank Musterdorf") == "Bank Musterstadt"  # Vorschau ändert nichts
    w.desk._sender("Bank Musterdorf", "Bank Musterstadt", commit=True)
    assert w.inst.exact("Bank Musterdorf") == "Bank Musterdorf"
    # Reine Schreibweise: Eintrag wird umbenannt.
    assert w.desk._sender("BANK Musterstadt", "Bank Musterstadt", commit=True) == "BANK Musterstadt"
    assert sorted(w.inst.names()) == ["BANK Musterstadt", "Bank Musterdorf"]


def test_gleicher_platz_ohne_zweite_datei(tmp_path):
    async def run():
        w = worker(tmp_path)
        _, out = await feed(w)
        v = dict(w.docs.get(out.doc_id)["data"], steuer=True)
        r = await w.desk.correct(out.doc_id, v)
        assert r["target"] == OLD and list(w.storage.fs["unterlagen"]) == [OLD]
        tags = w.storage.tags_[("unterlagen", OLD)]
        assert "Steuer" in tags and "Prüfen" not in tags and r["rule"] is None
    asyncio.run(run())


def test_panel_schnittstelle(tmp_path):
    async def run():
        w = worker(tmp_path)
        async with TestClient(TestServer(create_app(w))) as c:
            pdf = text_pdf(TEXT)
            octet = {"Content-Type": "application/octet-stream"}
            r = await c.post("/api/upload", params={"name": "../../_Brief: März.PDF"}, data=pdf, headers=octet)
            assert r.status == 200, await r.text()
            name = (await r.json())["path"]
            assert name == "Brief März.pdf" and w.storage.fs["inbox"][name] == pdf
            for bad, body, head, code in (("x.exe", b"1", octet, 409), ("x.pdf", b"", octet, 409),
                                          ("x.docx", b"1", octet, 409),
                                          ("x.pdf", pdf, {"Content-Type": "multipart/form-data"}, 415)):
                assert (await c.post("/api/upload", params={"name": bad}, data=body, headers=head)).status == code
            import ablagebiber.web as web_module
            old, web_module.MAX_UPLOAD = web_module.MAX_UPLOAD, 100
            assert (await c.post("/api/upload", params={"name": "x.pdf"}, data=pdf, headers=octet)).status == 413
            web_module.MAX_UPLOAD = old

            out = await w.pipe.process({"path": name, "size": len(pdf)})
            w._remember(out.__dict__)
            url = f"/api/documents/{out.doc_id}"
            rev = await (await c.get("/api/review")).json()
            assert rev["count"] == 1 and rev["items"][0]["can_undo"]
            img = await c.get(url + "/image")
            assert img.status == 200 and (await img.read()).startswith(b"\xff\xd8")
            o = await (await c.get("/api/options")).json()
            assert sum(len(g["types"]) for g in o["groups"]) > 30 and o["persons"][0] == "Max"
            p = await (await c.post(url + "/plan", json={"fields": NEW})).json()
            assert p["target"].startswith("Verträge/Musterfunk/") and "Vertrag" in p["rule"]["dann"]
            assert w.docs.review_count() == 1 and not w.docs.rules()  # Vorschau ändert nichts
            assert (await c.post(url + "/correct", json={"fields": {"doc_type": "Quatsch"}})).status == 409
            assert (await c.post(url + "/correct", json={"fields": dict(NEW, doc_date="2026-13-01")})).status == 409
            assert (await c.post(url + "/correct", json={"fields": NEW})).status == 200
            rec = (await (await c.get("/api/recent")).json())[0]
            assert rec["status"] == "korrigiert" and rec["target"].startswith("Verträge/")
            assert (await (await c.get("/api/runs")).json())[0]["status"] == "korrigiert"
            rules = await (await c.get("/api/rules")).json()
            assert len(rules) == 1
            assert (await c.post("/api/rules/delete", json={"id": rules[0]["id"]})).status == 200
            assert (await c.post(url + "/undo", json={})).status == 200
            assert (await c.post(url + "/undo", json={})).status == 409
            assert (await c.get("/api/documents/999/image")).status == 404
            checks = {x["name"]: x["ok"] for x in await (await c.post("/api/check", json={})).json()}
            assert checks == {"Ablage": True, "Sprachmodell": True, "Haushalt": True}
    asyncio.run(run())


def test_regel_im_klassifikator_und_datenbank_von_1_0(tmp_path):
    """Eine Datenbank aus 1.0.0 bekommt die neuen Spalten; eine Regel wirkt auch ohne Pipeline."""
    import sqlite3
    con = sqlite3.connect(tmp_path / "w.db")
    con.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, ts REAL NOT NULL, file TEXT, target TEXT, doc_type TEXT, "
                "folder TEXT, institution TEXT, personen TEXT, confidence REAL, escalated INTEGER, model TEXT, "
                "ocr_s REAL, llm_s REAL, total_s REAL, mode TEXT, outcome TEXT)")
    con.commit()
    con.close()
    w = worker(tmp_path)
    w.docs.learn({"institution": "Musterfunk Service", "doc_type": "Rechnung", "personen": []},
                 dict(NEW, doc_type="Nebenkostenabrechnung"))
    c = Classification(doc_type="Rechnung", folder="Rechnungen und Nachweise", institution="Musterfunk Service GmbH",
                       institution_raw="roh", doc_date=None, periode=None, kurzname="Rechnung X", personen=[], steuer=False,
                       confidence=0.9, reason="", needs_review=True, review_reasons=["absender_unbekannt", "kein_datum"])
    w.docs.apply(c, "")
    assert (c.doc_type, c.institution, c.personen, c.kurzname, c.steuer) == (
        "Nebenkostenabrechnung", "Musterfunk", ["Erika"], None, True)
    assert c.review_reasons == ["kein_datum"] and c.needs_review and c.institution_raw is None
