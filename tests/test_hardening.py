"""Tests für die Härtungen: Duplikate, Pakete, WAL, Backoff, Personen, Institutionen, Bridge."""
import asyncio
import hashlib
import io
import json
import os
import shutil
import socket
import time

import pytest
from PIL import Image

import ablagebiber_bridge as b
from ablagebiber import ocr
from ablagebiber.classifier import Classifier, raw_confidence
from ablagebiber.config import Config
from ablagebiber.db import DB
from ablagebiber.institutions import Institutions
from ablagebiber.pipeline import DUP_TAG, Index, Outcome, Pipeline
from ablagebiber.worker import Worker
from fakes import FakeBridge, FakeLLM
from helpers import LETTER, jpeg_bytes, text_image
from test_bridge import req, server  # noqa: F401  (Fixture)
from test_pipeline import ANSWER, setup

needs_tess = pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract fehlt")
TARGET = "Kontoauszüge/2026/Kontoauszug März 2026 Max Sparkasse Musterstadt - 14.03.2026"


def sha(b_: bytes) -> str:
    return hashlib.sha256(b_).hexdigest()


# --- Pipeline ---------------------------------------------------------------
@needs_tess
def test_l2_duplicate_is_tagged_never_deleted(tmp_path):
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    br.fs["inbox"]["scan.jpg"] = jpeg_bytes(text_image(LETTER))
    first = asyncio.run(pipe.process({"path": "scan.jpg"}))
    assert first.outcome == "sorted"
    # Bild-Original liegt als Companion neben dem PDF, mit denselben Tags
    assert br.fs["unterlagen"][TARGET + ".jpg"].startswith(b"\xff\xd8")
    assert br.tags_[("unterlagen", TARGET + ".jpg")] == br.tags_[("unterlagen", TARGET + ".pdf")]
    # Gleicher Inhalt, andere Bytes (neu gescannt) -> L2-Treffer
    img = text_image(LETTER)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70, dpi=(150, 150))
    br.fs["inbox"]["nochmal.jpg"] = buf.getvalue()
    out = asyncio.run(pipe.process({"path": "nochmal.jpg"}))
    assert out.outcome == "sorted", out.detail
    assert "Mögliches Duplikat" in out.detail and first.target in out.detail
    assert DUP_TAG in br.tags_[("unterlagen", out.target)]
    # Beide Ablagen existieren, nichts wurde als Duplikat gelöscht
    assert first.target in br.fs["unterlagen"] and out.target in br.fs["unterlagen"]


@needs_tess
def test_package_is_converted_without_read_and_deleted(tmp_path):
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    pdf = ocr.image_to_pdf(jpeg_bytes(text_image(LETTER)))
    br.packages[("inbox", "Brief.pages")] = pdf
    out = asyncio.run(pipe.process({"path": "Brief.pages", "package": True}))
    assert out.outcome == "sorted", out.detail
    assert ("inbox", "Brief.pages") not in br.packages and not br.deleted  # verschoben, nie gelöscht
    pdf_path = next(p for p in br.fs["unterlagen"] if p.endswith(".pdf"))
    assert ("unterlagen", pdf_path[:-4] + ".pages") in br.moved  # Paket liegt neben dem PDF


def test_package_move_failure_keeps_and_holds(tmp_path):
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    br.packages[("inbox", "Brief.pages")] = ocr.image_to_pdf(jpeg_bytes(text_image(LETTER)))
    br.fail_move = True
    out = asyncio.run(pipe.process({"path": "Brief.pages", "package": True, "size": 1}))
    assert out.outcome == "kept" and ("inbox", "Brief.pages") in br.packages
    assert pipe.held.contains("Brief.pages", 1)


@needs_tess
def test_companion_failure_keeps_original_and_holds(tmp_path):
    """ohne gesichertes Original wird der Eingang nicht gelöscht, auch nicht später per L1."""
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    br.fs["inbox"]["scan.jpg"] = jpeg_bytes(text_image(LETTER))
    br.fail_write = ".jpg"
    out = asyncio.run(pipe.process({"path": "scan.jpg", "size": 5}))
    assert out.outcome == "kept" and "scan.jpg" in br.fs["inbox"] and not br.deleted
    assert pipe.held.contains("scan.jpg", 5)


def test_office_export_transient_then_unprocessable(tmp_path):
    """5xx beim Export ist erst ein neuer Versuch, nach mehreren Versuchen nicht verarbeitbar."""
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    br.fs["inbox"]["brief.docx"] = b"docx"
    outs = [asyncio.run(pipe.process({"path": "brief.docx"})).outcome for _ in range(4)]
    assert outs == ["retry", "retry", "retry", "unprocessable"]


@needs_tess
def test_refused_delete_gives_kept(tmp_path):
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    br.fs["inbox"]["scan.jpg"] = jpeg_bytes(text_image(LETTER))
    br.fail_delete = "Datei hat sich geändert"
    out = asyncio.run(pipe.process({"path": "scan.jpg"}))
    assert out.outcome == "kept" and "scan.jpg" in br.fs["inbox"]
    assert db.q("SELECT COUNT(*) c FROM errors WHERE error_class='DeleteRefused'")[0]["c"] == 1
    assert db.q("SELECT outcome FROM runs")[0]["outcome"] == "kept"


@needs_tess
def test_low_confidence_after_escalation_goes_to_sonstiges(tmp_path):
    low = dict(ANSWER, konfidenz=0.3, dokumenttyp="Rechnung")
    low2 = dict(ANSWER, konfidenz=0.6, dokumenttyp="Vertrag")
    cfg, db, br, llm, pipe, idx = setup(tmp_path, answer=low, second=low2)
    br.fs["inbox"]["scan.jpg"] = jpeg_bytes(text_image(LETTER))
    out = asyncio.run(pipe.process({"path": "scan.jpg"}))
    assert out.classification["escalated"] and out.classification["doc_type"] == "Sonstiges"
    assert out.target.startswith("Sonstiges/")


def test_raw_confidence_none_and_zero():
    assert raw_confidence(0) == 0.0
    assert raw_confidence(None) == 0.5
    assert raw_confidence("x") == 0.5
    assert raw_confidence(93) == 0.93


@needs_tess
def test_llm_and_escalation_count_as_one_source(tmp_path):
    # Beide Durchgänge nennen Erika, der Text nennt sie nicht -> Prüffrage (verneint) -> kein Tag
    low = dict(ANSWER, dokumenttyp="Rechnung", konfidenz=0.5, personen=["Max", "Erika"])
    second = dict(ANSWER, dokumenttyp="Rechnung", personen=["Max", "Erika"])
    cfg, db, br, llm, pipe, idx = setup(tmp_path, answer=low, second=second)
    br.fs["inbox"]["scan.jpg"] = jpeg_bytes(text_image(LETTER))
    out = asyncio.run(pipe.process({"path": "scan.jpg"}))
    assert out.classification["personen"] == ["Max"]
    assert any("Welche dieser Personen" in c["user"] for c in llm.calls)


# --- Institutionen -----------------------------------------------------------
def test_institutions_no_generic_subset(tmp_path):
    db = DB(tmp_path / "t.db")
    db.institution_upsert("Sparkasse Musterstadt", [], [])
    db.institution_upsert("AOK Nord", [], [])
    inst = Institutions(db)
    assert inst.match("Sparkasse").name is None  # Gattungsbegriff allein
    assert inst.match("Sparkasse Neustadt").name != "Sparkasse Musterstadt"
    assert inst.match("AOK Nord Region").name == "AOK Nord"  # Teilmenge mit 2 Wörtern
    inst.learn("Sparkasse Musterstadt", "Sparkasse")
    assert db.institutions()[1]["aliases"] == []
    inst.learn("Sparkasse Musterstadt", "Spk Musterstadt")
    assert "Spk Musterstadt" in next(i for i in db.institutions() if i["name"] == "Sparkasse Musterstadt")["aliases"]


# --- Worker ------------------------------------------------------------------
def make_worker(tmp_path, mode="live"):
    w = Worker(Config(mode=mode), DB(tmp_path / "w.db"))
    w.storage = w.pipe.storage = FakeBridge()
    w.llm = w.clf.llm = FakeLLM()
    w.llm_ok = True
    return w


def test_inbox_poison_file_does_not_block(tmp_path):
    w = make_worker(tmp_path)
    w.storage.fs["inbox"] = {"a.pdf": b"1", "b.pdf": b"2"}
    seen = []

    async def process(f):
        seen.append(f["path"])
        if f["path"] == "a.pdf":
            raise ValueError("kaputt")
        return Outcome(f["path"], "retry")
    w.pipe.process = process
    w._stable = lambda f: True

    async def nop():
        pass
    w._publish = nop
    asyncio.run(w._phase_inbox())
    assert seen == ["a.pdf", "b.pdf"]
    assert w._attempts["a.pdf"][0] == 1 and w._attempts["b.pdf"][0] == 1
    assert w.db.q("SELECT error_class FROM errors")[0]["error_class"] == "ValueError"
    # Backoff wächst bei wiederholtem „retry“
    w._attempts["b.pdf"] = (1, 0)
    asyncio.run(w._phase_inbox())
    assert w._attempts["b.pdf"][0] == 2


def test_build_index_fill_sha_only_live(tmp_path):
    for mode, want in (("live", True), ("shadow", False)):
        w = make_worker(tmp_path / mode, mode)
        asyncio.run(w._build_index())
        assert w.storage.list_calls[-1]["fill_sha"] is want


def test_wal_recovery_only_delete_stage_with_matching_sha(tmp_path):
    w = make_worker(tmp_path)
    keep = b"%PDF abgelegt"
    w.storage.fs["unterlagen"]["K/a.pdf"] = keep
    w.storage.x[("unterlagen", "K/a.pdf")] = {"app.ablagebiber.sha256": sha(keep)}
    w.storage.fs["inbox"] = {"a.jpg": b"A", "b.jpg": b"B", "c.jpg": b"C"}
    asyncio.run(w._build_index())
    w.db.wal_begin(sha(b"A"), "a.jpg", "delete", "K/a.pdf", sha(keep))
    w.db.wal_begin(sha(b"B"), "b.jpg", "write", "K/a.pdf")
    w.db.wal_begin(sha(b"C"), "c.jpg", "delete", "K/a.pdf", "falsch")
    asyncio.run(w._recover_wal())
    assert "a.jpg" not in w.storage.fs["inbox"]
    assert "b.jpg" in w.storage.fs["inbox"] and "c.jpg" in w.storage.fs["inbox"]
    assert w.db.wal_pending() == []


def test_wal_recovery_skipped_in_shadow(tmp_path):
    w = make_worker(tmp_path, "shadow")
    w.db.wal_begin("x", "a.jpg", "delete", "K/a.pdf", "y")
    asyncio.run(w._recover_wal())
    assert len(w.db.wal_pending()) == 1


def test_sonstiges_reprocess_moves_companion_and_verifies(tmp_path, monkeypatch):
    # Das Test-PDF hat keine Textebene; die Nicht-Dokument-Regel würde es sonst zu Recht liegen lassen.
    from ablagebiber import extract as _ex
    monkeypatch.setattr(_ex, "RULES_OFF", _ex.RULES_OFF | {"nichtdok"})
    w = make_worker(tmp_path)
    w.llm.answer = dict(ANSWER)
    w.clf.threshold = 0.5
    pdf = ocr.image_to_pdf(jpeg_bytes(text_image(LETTER)))
    jpg = b"\xff\xd8original"
    old = "Sonstiges/2026/Brief - 14.03.2026"
    meta = json.dumps({"processed_at": "2020-01-01T00:00:00+00:00", "pipeline": "ablagebiber"})
    w.storage.fs["unterlagen"][old + ".pdf"] = pdf
    w.storage.x[("unterlagen", old + ".pdf")] = {"app.ablagebiber.sha256": sha(pdf),
                                                 "app.ablagebiber.meta": meta}
    w.storage.fs["unterlagen"][old + ".jpg"] = jpg
    w.storage.x[("unterlagen", old + ".jpg")] = {"app.ablagebiber.sha256": sha(jpg)}
    asyncio.run(w._build_index())
    w.pipe.clf = w.clf
    w.clf.llm = w.llm
    asyncio.run(w._phase_sonstiges())
    files = w.storage.fs["unterlagen"]
    assert old + ".pdf" not in files and old + ".jpg" not in files, list(files)
    new_pdf = next(p for p in files if p.endswith(".pdf"))
    assert new_pdf.startswith("Kontoauszüge/") and new_pdf[:-4] + ".jpg" in files


def test_sonstiges_failure_sets_reprocessed_at(tmp_path):
    w = make_worker(tmp_path)
    old = "Sonstiges/x.pdf"
    w.storage.fs["unterlagen"][old] = b"kein pdf"
    w.storage.x[("unterlagen", old)] = {"app.ablagebiber.meta": json.dumps({"pipeline": "ablagebiber"})}
    asyncio.run(w._build_index())
    asyncio.run(w._phase_sonstiges())
    m = json.loads(w.storage.x[("unterlagen", old)]["app.ablagebiber.meta"])
    assert m["reprocessed_at"]
    assert w.db.q("SELECT error_class FROM errors")[0]["error_class"] == "SonstigesReprocess"


def test_sonstiges_skips_hand_placed_files(tmp_path):
    """Dateien ohne Ablagebiber-Kennung (von Hand abgelegt) bleiben unberührt."""
    w = make_worker(tmp_path)
    for name, x in (("Sonstiges/hand.pdf", {}), ("Sonstiges/alt.pdf", {"app.ablagebiber.meta": "kaputt{"}),
                    ("Sonstiges/v2.pdf", {"app.ablagebiber.meta": json.dumps({"processed_at": "2020-01-01"})})):
        w.storage.fs["unterlagen"][name] = b"kein pdf"
        w.storage.x[("unterlagen", name)] = x
    asyncio.run(w._build_index())
    asyncio.run(w._phase_sonstiges())
    assert len(w.storage.fs["unterlagen"]) == 3 and not w.db.q("SELECT * FROM errors")


# --- OCR ---------------------------------------------------------------------
def test_image_to_pdf_img2pdf_lossless_and_png_alpha_fallback():
    jpg = jpeg_bytes(text_image(["Hallo"]))
    pdf = ocr.image_to_pdf(jpg)
    if ocr.img2pdf is not None:
        assert jpg in pdf  # JPEG unverändert eingebettet
    rgba = Image.new("RGBA", (200, 100), (255, 255, 255, 128))
    buf = io.BytesIO()
    rgba.save(buf, format="PNG")
    assert ocr.image_to_pdf(buf.getvalue()).startswith(b"%PDF")


# --- Bridge ------------------------------------------------------------------
def test_office_to_pdf_passes_paths_via_argv(tmp_path, monkeypatch):
    calls = []

    def fake_run(args, **kw):
        calls.append(args)
        open(args[-1], "wb").write(b"%PDF export")

        class R:
            returncode = 0
            stderr = ""
        return R()
    monkeypatch.setattr(b.subprocess, "run", fake_run)
    evil = tmp_path / 'x" & do shell script "rm -rf ~" & ".docx'
    evil.write_bytes(b"docx")
    assert b.office_to_pdf(evil) == b"%PDF export"
    args = calls[0]
    assert args[0] == "osascript" and "on run argv" in args[2]
    assert "rm -rf" not in args[2] and args[3].endswith("/src.docx") and args[4].endswith("/out.pdf")
    pkg = tmp_path / "Brief.pages"
    pkg.mkdir()
    (pkg / "Index.zip").write_bytes(b"z")
    b.office_to_pdf(pkg)
    assert calls[1][3].endswith("/src.pages")


def test_bridge_package_handling(server):  # noqa: F811
    base, unt, inbox, store = server
    pkg = inbox / "sub" / "Brief.pages"
    (pkg / "Data").mkdir(parents=True)
    (pkg / "Index.zip").write_bytes(b"zip")
    (pkg / "Data" / "bild.jpg").write_bytes(b"jpg")
    st, body = req(base, "GET", "/v1/list?root=inbox&with_meta=0")
    files = json.loads(body)["files"]
    assert [(f["path"], f.get("package")) for f in files] == [("sub/Brief.pages", True)]
    assert files[0]["size"] == 6
    st, body = req(base, "GET", "/v1/file?root=inbox&path=sub/Brief.pages")
    assert st == 400 and "Paket" in json.loads(body)["error"]
    # Cleanup steigt nicht in Pakete ab und entfernt keine Ordner mit Paket
    (pkg / "leer").mkdir()
    req(base, "POST", "/v1/cleanup", {"root": "inbox"})
    assert (pkg / "leer").exists() and pkg.exists()
    # Pakete werden nie gelöscht, sondern verschoben
    copy = unt / "Briefe" / "Brief.pdf"
    copy.parent.mkdir()
    copy.write_bytes(b"%PDF")
    st, body = req(base, "POST", "/v1/delete", {"root": "inbox", "path": "sub/Brief.pages", "keep_copies": [
        {"root": "unterlagen", "path": "Briefe/Brief.pdf", "sha256": sha(b"%PDF")}]})
    assert st == 400 and pkg.exists()
    st, body = req(base, "POST", "/v1/move", {"root": "inbox", "path": "sub/Brief.pages",
                                               "dst_root": "unterlagen", "dst_path": "Briefe/Brief.pdf"})
    assert st == 400 and pkg.exists()  # Endung muss gleich bleiben
    st, body = req(base, "POST", "/v1/move", {"root": "inbox", "path": "sub/Brief.pages",
                                               "dst_root": "unterlagen", "dst_path": "Briefe/Brief.pages"})
    assert st == 200 and json.loads(body)["path"] == "Briefe/Brief.pages"
    assert not pkg.exists() and (unt / "Briefe" / "Brief.pages" / "Index.zip").exists()


def test_bridge_delete_requires_sha_and_distinct_file(server):  # noqa: F811
    base, unt, inbox, store = server
    (inbox / "scan.pdf").write_bytes(b"%PDF a")
    os.link(inbox / "scan.pdf", unt / "hard.pdf")
    st, _ = req(base, "POST", "/v1/delete", {"root": "inbox", "path": "scan.pdf", "keep_copies": [
        {"root": "unterlagen", "path": "hard.pdf"}]})
    assert st == 400
    st, _ = req(base, "POST", "/v1/delete", {"root": "inbox", "path": "scan.pdf", "keep_copies": [
        {"root": "unterlagen", "path": "hard.pdf", "sha256": sha(b"%PDF a")}]})
    assert st == 400 and (inbox / "scan.pdf").exists()


def test_bridge_list_fill_sha_only_on_request(server):  # noqa: F811
    base, unt, inbox, store = server
    (unt / "a.pdf").write_bytes(b"%PDF")
    req(base, "GET", "/v1/list?root=unterlagen&with_meta=1")
    assert not any(n == b.AB_PREFIX + "sha256" for (_, n) in store)
    st, body = req(base, "GET", "/v1/list?root=unterlagen&with_meta=1&fill_sha=1")
    assert json.loads(body)["files"][0]["xattrs"][b.AB_PREFIX + "sha256"] == sha(b"%PDF")


def test_bridge_write_sha_header_and_no_overwrite(server):  # noqa: F811
    base, unt, inbox, store = server
    url = "/v1/file?root=unterlagen&path=a.pdf"
    st, _ = req(base, "PUT", url, b"inhalt", {"X-Ablagebiber-SHA256": sha(b"anders")})
    assert st == 422 and not (unt / "a.pdf").exists()
    assert not [p for p in unt.iterdir() if p.name.startswith(".ab-")]
    st, body = req(base, "PUT", url, b"inhalt", {"X-Ablagebiber-SHA256": sha(b"inhalt")})
    assert st == 200 and json.loads(body)["path"] == "a.pdf"
    st, body = req(base, "PUT", url + "&overwrite=1", b"neu", {"X-Ablagebiber-SHA256": sha(b"neu")})
    assert json.loads(body)["path"] == "a (2).pdf" and (unt / "a.pdf").read_bytes() == b"inhalt"


def test_bridge_rejects_negative_content_length(server):  # noqa: F811
    base, *_ = server
    host, port = base.replace("http://", "").split(":")
    with socket.create_connection((host, int(port)), timeout=5) as s:
        s.sendall(b"POST /v1/tags HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer tok\r\n"
                  b"Content-Length: -5\r\n\r\n")
        resp = s.recv(1000)
    assert resp.startswith(b"HTTP/1.1 400")


# --- Klassifikation ----------------------------------------
BRIEF = ("Stadtwerke Musterstadt\nHerrn Max Mustermann\nMusterstr. 1\n\nRechnung\n"
         "Sehr geehrter Herr Mustermann, anbei Ihre Rechnung über 42,00 EUR.\n")


def _clf(tmp_path, answer):
    cfg, db, br, llm, pipe, idx = setup(tmp_path, answer=answer)
    return pipe.clf


def test_e2_no_date_in_text_drops_model_date_and_flags(tmp_path):
    clf = _clf(tmp_path, dict(ANSWER, dokumenttyp="Rechnung", periode="", dokumentdatum="2025-08-19",
                              institution="Stadtwerke Musterstadt", absender="Stadtwerke Musterstadt"))
    c = asyncio.run(clf.classify([BRIEF]))
    assert c.doc_date is None and "datum_ohne_beleg" in c.issues
    assert c.needs_review and "kein_datum" in c.review_reasons


def test_e5_future_date_rejected(tmp_path):
    from datetime import date, timedelta
    fut = date.today() + timedelta(days=60)
    clf = _clf(tmp_path, dict(ANSWER, dokumenttyp="Rechnung", periode="", dokumentdatum=fut.isoformat(),
                              institution="Stadtwerke Musterstadt", absender="Stadtwerke Musterstadt"))
    c = asyncio.run(clf.classify([BRIEF + f"Lieferung am {fut:%d.%m.%Y}\n"]))
    assert c.doc_date is None and "datum_zukunft" in c.issues and c.needs_review


def test_e4_person_needs_first_name_in_text(tmp_path):
    clf = _clf(tmp_path, dict(ANSWER, dokumenttyp="Rechnung", personen=["Max", "Erika"],
                              institution="Stadtwerke Musterstadt", absender="Stadtwerke Musterstadt"))
    clf.person_min_sources = 1
    c = asyncio.run(clf.classify([BRIEF + "Datum: 14.03.2026\n"]))
    assert c.personen == ["Max"]


def test_e6_keyword_boundaries():
    from ablagebiber.extract import extract
    assert "Rechnung" not in extract("Ihre Beitragsberechnung und Entgeltabrechnung").type_hints
    assert "Krankenkasse" not in extract("Die Redaktion des Magazins dankt").type_hints
    assert "Rezept" not in extract("gemäß Datenschutz-Grundverordnung").type_hints
    assert "Rechnung" in extract("Rechnung Nr. 4711").type_hints


def test_e3_stand_needs_word_boundary():
    from ablagebiber.extract import extract
    ex = extract("Abstand zum Nachbarn 3 m, Brief vom 23.09.2025")
    assert ex.dates and not ex.bad_dates
    assert extract("Stand 08.10.2018\nBrief vom 23.09.2025").bad_dates


def test_e7_contract_folder_reused(tmp_path):
    from ablagebiber.pipeline import reuse_contract_folder
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    idx.add("Verträge/Beispielschutz Digital GmbH/Police.pdf", {})
    assert reuse_contract_folder("Verträge/Beispielschutz Digital", "Beispielschutz Digital", idx, pipe.inst) \
        == "Verträge/Beispielschutz Digital GmbH"
    assert reuse_contract_folder("Verträge/Allianz", "Allianz", idx, pipe.inst) == "Verträge/Allianz"


@needs_tess
def test_l1_held_image_renamed_is_not_dropped_via_source_sha(tmp_path):
    """Bild ist nur Duplikat, wenn das Bild selbst abgelegt ist, nicht das daraus erzeugte PDF."""
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    br.fs["inbox"]["scan.jpg"] = jpeg_bytes(text_image(LETTER))
    br.fail_write = ".jpg"
    assert asyncio.run(pipe.process({"path": "scan.jpg", "size": 5})).outcome == "kept"
    br.fail_write = None
    br.fs["inbox"]["umbenannt.jpg"] = br.fs["inbox"].pop("scan.jpg")
    out = asyncio.run(pipe.process({"path": "umbenannt.jpg", "size": 5}))
    assert out.outcome != "duplicate"
    assert any(p.endswith(".jpg") for p in br.fs["unterlagen"])


def test_e8_compound_keywords_still_hint():
    from ablagebiber.extract import extract
    for text, t in (("Stromrechnung 2026", "Rechnung"), ("Jahreszeugnis Klasse 4", "Zeugnis"),
                    ("Laborbefund vom Labor", "Befund"), ("Kassenrezept", "Rezept"),
                    ("Mitarbeiterschulung", "Schulungsunterlagen"), ("Arztrechnung", "Rechnung")):
        assert t in extract(text).type_hints, text
    assert "Rechnung" not in extract("Beitragsberechnung").type_hints


def test_datum_schreibweisen_und_monat():
    """weitere Schreibweisen und Monat ohne Tag stützen das Modelldatum."""
    from datetime import date
    from ablagebiber.extract import extract
    assert extract("Datum 19/08/2025").dates == [date(2025, 8, 19)]
    assert extract("Musterdorf, 19.August 2025").dates == [date(2025, 8, 19)]
    ex = extract("geb. 09/09/1999 Datum 07-08-2023")
    assert date(1999, 9, 9) in ex.bad_dates and date(2023, 8, 7) not in ex.bad_dates
    assert extract("Zeugnis August 2016").months == {(2016, 8)}
    assert extract("Datum 19/08/2025").months == set()


def test_modelldatum_im_monat_bleibt(tmp_path):
    clf = _clf(tmp_path, dict(ANSWER, dokumenttyp="Zeugnis", periode="", dokumentdatum="2016-08-22",
                              institution="Stadtwerke Musterstadt", absender="Stadtwerke Musterstadt"))
    c = asyncio.run(clf.classify([BRIEF + "Zeugnis für das Schuljahr, August 2016\n"]))
    assert c.doc_date.isoformat() == "2016-08-22" and "datum_nur_monat" in c.issues and c.needs_review


@needs_tess
def test_dateiname_beeinflusst_einordnung_nicht(tmp_path):
    """Der Eingangsname darf nirgends einfließen. Gleiches Dokument, anderer Name,
    gleiche Prompts und gleiches Ergebnis."""
    img = jpeg_bytes(text_image(LETTER))
    results = []
    for name in ("scan.jpg", "Arztbrief Erika AOK 2016 - 19.08.2016.jpg"):
        cfg, db, br, llm, pipe, idx = setup(tmp_path / name.split(".")[0][:8])
        br.fs["inbox"][name] = img
        out = asyncio.run(pipe.process({"path": name}))
        prompts = [c["user"] for c in llm.calls]
        assert not any("Arztbrief" in p or "AOK" in p or "2016" in p for p in prompts)
        c = out.classification
        results.append((prompts, c["doc_type"], c["personen"], c["institution"], c["doc_date"],
                        out.target.rsplit("/", 1)[0]))
    assert results[0] == results[1]


def test_typregeln_bescheid_und_beendigung():
    from ablagebiber.classifier import type_rules
    assert type_rules("Bescheid", "Auskunft aus dem Register. Bitte reichen Sie Unterlagen nach.")[0] == "Behoerdenschreiben"
    assert type_rules("Bescheid", "Gegen diesen Bescheid kann Widerspruch eingelegt werden.")[0] == "Bescheid"
    assert type_rules("Bescheid", "Familienkasse Nord, Kindergeld")[0] == "Bescheid"
    assert type_rules("Versicherungsnachtrag", "Hiermit bestätigen wir die Beendigung Ihres Vertrags.")[0] == \
        "Kuendigungsbestaetigung"
    assert type_rules("Versicherungsnachtrag", "Beitragsanpassung. Sie haben ein Sonderkündigungsrecht.")[0] == \
        "Versicherungsnachtrag"


def test_formularstand_ist_kein_monatsbeleg():
    from ablagebiber.extract import find_months
    assert (2013, 9) not in find_months("Formular S123 Stand 09/2013")
    assert (2016, 8) in find_months("Musterdorf, im August 2016")


def test_beitragsrechnung_bleibt_beim_versicherer():
    from ablagebiber.classifier import type_rules
    t = "Muster Versicherung AG. Beitragsrechnung 2024 für Ihre Hausratversicherung."
    assert type_rules("Rechnung", t)[0] == "Versicherungsnachtrag"
    assert type_rules("Rechnung", "Elektro Müller, Rechnung Nr. 5")[0] == "Rechnung"


def test_nicht_dokument_an_seitengroesse():
    from ablagebiber.extract import looks_like_non_document
    txt = "Table 1 Values 12 12 12 13 13 14 " * 4
    assert looks_like_non_document(txt, [(38.0, 54.0)])
    assert not looks_like_non_document(txt, [(226.0, 600.0)])  # Kassenbon
    assert looks_like_non_document("  ", None)


def test_runde3_regeln():
    from ablagebiber.classifier import _is_service_provider, steuer_from_text
    assert _is_service_provider("Minijob-Zentrale", "Lohnschein")
    assert not _is_service_provider("Minijob-Zentrale", "Behoerdenschreiben")
    assert steuer_from_text("Kontoauszug", "Jahreskontoauszug Bausparvertrag. Steuerbescheinigung 2023")
    assert not steuer_from_text("Lohnschein", "Die Lohnsteuerbescheinigung erhalten Sie im Februar")
    assert not steuer_from_text("Kontoauszug", "Ihre Lohnsteuerbescheinigung")


def test_steuer_hausregeln():
    from ablagebiber.classifier import steuer_from_text
    assert steuer_from_text("Wertpapier", "Dividendengutschrift")
    assert steuer_from_text("Bescheid", "Familienkasse Nord. Bescheid über Kindergeld")
    assert steuer_from_text("Versicherungsnachtrag", "Muster Kfz-Versicherung Beitragsrechnung 2024")
    assert not steuer_from_text("Versicherungsnachtrag", "Hausrat Beitragsrechnung 2024")
    assert steuer_from_text("Befund", "Zahnarztpraxis. Rechnung nach GOZ. Rechnungsbetrag 987,65 EUR")
    assert not steuer_from_text("Befund", "Laborbefund Blutbild unauffällig")


def test_runde4_regeln():
    from ablagebiber.classifier import type_rules
    from ablagebiber.extract import repair_ocr, statement_date
    from datetime import date
    assert repair_ocr("Betrag EUR 22.08.20 13 Miete") == "Betrag EUR 22.08.2013 Miete"
    assert repair_ocr("vom 1 9.08.2013 bis") == "vom 19.08.2013 bis"
    assert repair_ocr("am 22.08.20 um 13,57 EUR") == "am 22.08.20 um 13,57 EUR"
    assert statement_date("Sparkasse Kontoauszug vom 23.08.2013 Seite 1") == date(2013, 8, 23)
    assert type_rules("Behoerdenschreiben", "Rechtsanwälte Müller & Partner, Ihr Zeichen")[0] == "Persoenliches"
    assert type_rules("Bescheid", "Ev.-Luth. Kirchgemeinde Musterdorf")[0] == "Sonstiges"
    assert type_rules("Schulungsunterlagen", "Urkunde für die Teilnahme")[0] == "Persoenliches"
    assert type_rules("Befund", "Anamnesebogen Praxis Dr. X")[0] == "Arztbrief"


def test_runde5_regeln():
    from ablagebiber.classifier import steuer_from_text, type_rules
    from ablagebiber.extract import repair_ocr
    assert repair_ocr("--- 09.09.20\xa0 19 Miete") == "--- 09.09.2019 Miete"
    assert type_rules("Rechnung", "Zahnarztpraxis Dr. med. dent. X, Rechnung nach GOZ")[0] == "Befund"
    assert type_rules("Rechnung", "Elektro Müller, Rechnung")[0] == "Rechnung"
    assert not steuer_from_text("Behoerdenschreiben", "Amtsgericht. Beschluss Kostenfestsetzung. " + "x " * 300 + "Kindergeld wird angerechnet")
    assert steuer_from_text("Behoerdenschreiben", "An das Finanzamt Musterstadt, Antrag")


def test_runde6_regeln():
    from ablagebiber.classifier import type_rules
    from ablagebiber.extract import repair_ocr
    assert repair_ocr("22.08.20\n13 26.09.") == "22.08.2013 26.09."
    assert type_rules("Mahnung", "Sparkasse Musterstadt. Rücklastschrift Versicherungsbeitrag Allianz Versicherung")[0] == "Mahnung"
    assert type_rules("Schulungsunterlagen", "Heilmittelverordnung Physiotherapie")[0] == "Rezept"


def test_runde7_regeln():
    from ablagebiber.classifier import steuer_from_text, type_rules
    assert type_rules("Schulungsunterlagen", "Name, Vorname des Versicherten Kostenträgerkennung ... Vertragsarzt Muster 64")[0] == "Rezept"
    assert type_rules("Persoenliches", "Fragebogen Selbstauskunft. Sehr geehrte/r Patient/in, Ihre Rehabilitationsmaßnahme")[0] == "Arztbrief"
    assert type_rules("Persoenliches", "Selbstauskunft für den Mietvertrag")[0] == "Persoenliches"
    assert type_rules("Befund", "Praxis. Sehr geehrte Frau Kollegin, wir berichten über unsere Patientin")[0] == "Arztbrief"
    assert type_rules("Behoerdenschreiben", "Antrag auf Befreiung von der Rentenversicherungspflicht SGB VI")[0] == "Sozialversicherung"
    assert type_rules("Behoerdenschreiben", "Muster GmbH. Ihr Antrag auf Elternzeit. Geschäftsführer: X, HRB 123")[0] == "Persoenliches"
    assert steuer_from_text("Steuererklaerung", "Gewinn - und Verlustrechnung 01.01.2013 - 31.12.2013")
    assert not steuer_from_text("Befund", "Kieferorthopädie Praxis. Kostenaufstellung des Behandlungsplans. Rechnung vierteljährlich")


def test_arzt_kostenplan_zu_gesundheit():
    from ablagebiber.classifier import type_rules
    assert type_rules("Rechnung", "Kieferorthopädische Praxis. Kostenaufstellung des Behandlungsplans")[0] == "Befund"


def test_riester_steuer():
    from ablagebiber.classifier import steuer_from_text
    assert steuer_from_text("Versicherungsvertrag", "Antrag auf Abschluss eines Riester-Rentenvertrags")


def test_abrechnungsstelle_und_online_dienst():
    from ablagebiber.classifier import _is_service_provider
    assert _is_service_provider("PVS Nord", "Befund")
    assert _is_service_provider("MusterFaktura GmbH", "Befund")
    assert not _is_service_provider("Zahnarztpraxis Dr. Muster", "Befund")


def test_praxis_aus_text():
    from ablagebiber.classifier import _praxis_aus_text
    t = "ZAB Zahnärztliche Abrechnungsgesellschaft mbH\nfür Ihre Behandlung\nZahnarztpraxis Dr. Muster\nHauptstr. 1"
    assert _praxis_aus_text(t) == "Zahnarztpraxis Dr. Muster"


def test_datum_reparatur_und_zeitraum():
    from ablagebiber.extract import extract, repair_ocr
    from datetime import date
    assert repair_ocr("am 1O.O6.2O24") == "am 10.06.2024"
    assert repair_ocr("Datum: 1 2.06.2024") == "Datum: 12.06.2024"
    assert repair_ocr("Tel 12.34.5678") == "Tel 12.34.5678"
    ex = extract("Datum: 21.08.2014\nAbrechnungszeitraum 01.07.2013 - 30.06.2014")
    assert date(2013, 7, 1) in ex.period_dates and ex.labeled_date == date(2014, 8, 21)


def test_datum_runde_t():
    from datetime import date
    from ablagebiber.extract import repair_ocr, statement_date, extract
    assert repair_ocr("Befunddatum: 09.082013") == "Befunddatum: 09.08.2013"
    assert repair_ocr("Konto 1234.2019") == "Konto 1234.2019"
    assert repair_ocr("Bezüge für August 2 01 3") == "Bezüge für August 2013"
    assert statement_date("Saldo der Vorabrechnung vom 18.08.2022\nKreditkartenabrechnung vom 18.09.2022") == date(2022, 9, 18)
    assert date(2009, 9, 9) in extract("Max, geborcn am 09.09.2009\nDatum 26.08.2013").bad_dates


def test_datum_runde_u():
    from datetime import date
    from ablagebiber.extract import find_dates
    assert find_dates("Bereitstellungszinsen ab dem 01.12.2013\nNeustadt, 29.08.2013")[1] == date(2013, 8, 29)
    assert find_dates("Bestätigung vom 12.09.2013\nMusterstadt, den 24.09.2013")[1] == date(2013, 9, 24)
    assert find_dates("eb. am: 09.09.2009\nDatum: 27.08.2013")[1] == date(2013, 8, 27)
    assert find_dates("Rechnung vom 28.08.2013\nBetrag 9.876,00, 25.09.2013")[1] == date(2013, 8, 28)


def test_depot_erwaehnt_steuerbescheinigung_nicht_steuerrelevant():
    from ablagebiber.classifier import steuer_from_text
    assert not steuer_from_text("Depot", "Depotauszug zum 30.09.2013\n" + "x" * 800 + "\nIhre Jahressteuerbescheinigung folgt.")


def test_datum_runde_v():
    from datetime import date
    from ablagebiber.extract import extract
    e = extract("Voraussichtlicher Übergabetermin 30.08.2013\nAltstadt, 22.08.2013")
    assert e.ortsdatum == date(2013, 8, 22) and date(2013, 8, 30) in e.bad_dates
    assert extract("Versicherungsablauf: 30.09.2016\nAusgestellt in Musterstadt am 21. August 2013").ortsdatum == date(2013, 8, 21)
    assert date(1980, 1, 1) in extract("Gburtsdatum: 01.01.1980").bad_dates
    assert date(2013, 9, 26) in extract("Rückgabe bis zum 26.09.2013").bad_dates


def test_datum_bildrueckfall_nimmt_nur_ausstellung_und_kein_geburtsdatum(monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from ablagebiber.classifier import Classifier, Classification

    class FakeLLM:
        async def chat_json(self, *a, **k):
            return SimpleNamespace(data={"daten": [{"datum": "2013-09-27", "art": "ausstellung"},
                                                   {"datum": "2022-08-23", "art": "stempel"},
                                                   {"datum": "2026-01-01", "art": "frist"}]})
    clf = Classifier.__new__(Classifier)
    clf.llm = FakeLLM()
    c = Classification(doc_type="Rezept", folder="Gesundheit", institution=None, institution_raw=None, doc_date=None,
                       periode=None, kurzname=None, personen=[], steuer=False, confidence=0.9, reason="", model="m")
    import ablagebiber.classifier as m
    from PIL import Image
    monkeypatch.setattr(m, "render_page", lambda *a: Image.new("RGB", (10, 10)))
    asyncio.run(clf._datum_fallback(b"%PDF", c, {date(2013, 9, 27)}))
    assert c.doc_date == date(2022, 8, 23) and "datum_aus_bild" in c.issues


def test_datum_runde_w():
    from datetime import date
    from ablagebiber.extract import extract, statement_date
    e = extract("Bedingungen Kraftfahrzeuge (Stand 09/2012).\n\nAltstadt, 22.08.2013")
    assert e.ortsdatum == date(2013, 8, 22) and not e.bad_dates
    assert extract("(VHB, Stand 09/2012).\n\nAusgestellt in Musterstadt am 21. August 2013").ortsdatum == date(2013, 8, 21)
    assert date(2013, 8, 20) in extract("Erstzulassung 20.08.2013").bad_dates
    assert extract("Merkblatt (ESIS) vom 26.08.2013").label_vom
    assert statement_date("Kontoauszug 9/2013\n26.09. Lastschrift Kreditkartenabrechnung vom 23.09.2013") is None


def test_buchungszeile_mit_datum_ist_kein_auszugskopf():
    from ablagebiber.extract import statement_date
    assert statement_date("Kontoauszug 8/2013\n27.08.   Abrechnung vom 22.08.2013 Kreditkarte") is None


def test_steuer_riester_nur_eigenes_dokument_und_angehaengte_bescheinigung():
    from ablagebiber.classifier import steuer_from_text
    assert not steuer_from_text("Kontoauszug", "Kontoauszug 9/2013\n26.09. Lastschrift Riester-Beitrag 98,76")
    assert not steuer_from_text("Behoerdenschreiben", "Stadt Musterdorf\nIhre Anfrage zur Altersvorsorgezulage")
    assert steuer_from_text("Versicherungsvertrag", "Riester-Rentenversicherung\nVertragsübersicht")
    assert steuer_from_text("Kontoauszug", "Kontoauszug 9/2013\n" + "x\n" * 400 + "Jahressteuerbescheinigung 2013\nKapitalerträge")
    assert not steuer_from_text("Depot", "Depotauszug\n" + "x" * 800 + "\nIhre Jahressteuerbescheinigung folgt.")


def test_bildrueckfall_schliesst_vom_und_unbeschriftete_textdaten_aus():
    from datetime import date
    from ablagebiber.extract import extract
    e = extract("Wir beziehen uns auf unser Gespräch vom 24.09.2025.\nSatzung vom 29.08.2013")
    assert e.vom_dates == {date(2025, 9, 24), date(2013, 8, 29)}


def test_rentenauskunft_braucht_beleg_im_kopf():
    from ablagebiber.classifier import type_rules
    assert type_rules("Rentenauskunft", "Stadt Neustadt\nIhre Anfrage zur Zulage")[0] == "Behoerdenschreiben"
    assert type_rules("Rentenauskunft", "Deutsche Rentenversicherung\nRenteninformation 2020")[0] == "Rentenauskunft"


def test_gemeinsame_vertraege_und_generischer_absender():
    from ablagebiber.classifier import Classifier, Classification, _absender_generisch
    clf = Classifier.__new__(Classifier)
    c = Classification(doc_type="Darlehensvertrag", folder="Verträge", institution="Sparkasse", institution_raw=None,
                       doc_date=None, periode=None, kurzname=None, personen=["Erika"], steuer=False, confidence=0.9,
                       reason="", model="m")
    clf._personen_gemeinsam("Darlehensvertrag\nDarlehensnehmer: Max Mustermann und Erika Mustermann", c)
    assert c.personen == ["Max", "Erika"] and "personen_gemeinsam" in c.issues
    c2 = Classification(doc_type="Kontoauszug", folder="Kontoauszüge", institution="Sparkasse", institution_raw=None,
                        doc_date=None, periode=None, kurzname=None, personen=["Erika"], steuer=False, confidence=0.9,
                        reason="", model="m")
    clf._personen_gemeinsam("Kontoinhaber Erika Mustermann\n" + "x\n" * 200 + "Überweisung Max", c2)
    assert c2.personen == ["Erika"]
    assert _absender_generisch("Facharzt für Kinder- und Jugendmedizin", "Rezept")
    assert _absender_generisch("AOK Nord", "Rezept") and not _absender_generisch("AOK Nord", "Krankenkasse")
    assert not _absender_generisch("Dr. med. Winter", "Rezept")


def test_runde_y_absender_personen_steuer():
    from ablagebiber.classifier import Classifier, Classification, _absender_generisch, steuer_from_text
    for n in ("Tätigkeitsschwerpunkt Parodontologie", "Kfz-Melsterbetrieb", "Kfz-Reparatur · Karosserie",
              "Meisterwerkstatt für Fahrräder", "Hcrrn Max Mustermann", "Vermieterin"):
        assert _absender_generisch(n, "Rechnung"), n
    assert _absender_generisch("KK plus", "Befund") and _absender_generisch("Techniker Krankenkasse", "Lohnschein")
    assert not _absender_generisch("Autohaus Muster GmbH", "Rechnung")
    clf = Classifier.__new__(Classifier)
    c = Classification(doc_type="Versicherungsvertrag", folder="Verträge", institution="X", institution_raw=None,
                       doc_date=None, periode=None, kurzname=None, personen=["Max", "Erika"], steuer=False,
                       confidence=0.9, reason="", model="m")
    clf._personen_nebenrolle("Versicherungsnehmer Max Mustermann\nBezugsberechtigt im Todesfall: Erika Mustermann", c)
    assert c.personen == ["Max"]


def test_runde_z_gemeinsam_und_nebenrolle():
    from ablagebiber.classifier import Classifier, Classification, _ist_gemeinsam, _absender_generisch
    assert not _ist_gemeinsam("kontoinhaberin: erika mustermann\nkontovollmacht: max mustermann")
    assert _ist_gemeinsam("darlehensnehmer 1: max mustermann")
    assert _ist_gemeinsam("kontoinhaber: max und erika mustermann")
    assert _absender_generisch("Hausärztliche Versorgung", "Befund")
    clf = Classifier.__new__(Classifier)
    c = Classification(doc_type="Versicherungsvertrag", folder="Verträge", institution="X", institution_raw=None,
                       doc_date=None, periode=None, kurzname=None, personen=["Max", "Erika"], steuer=False,
                       confidence=0.9, reason="", model="m")
    clf._personen_nebenrolle("Versicherungsnehmerin und Halterin: Erika Mustermann\nBezugsrecht im Todesfall: Ehemann Max", c)
    assert c.personen == ["Erika"]


def test_nebenrolle_nicht_bei_familienmitversicherung():
    from ablagebiber.classifier import Classifier, Classification
    clf = Classifier.__new__(Classifier)
    c = Classification(doc_type="Versicherungsvertrag", folder="Verträge", institution="X", institution_raw=None,
                       doc_date=None, periode=None, kurzname=None, personen=["Max", "Erika", "Ben"], steuer=False,
                       confidence=0.9, reason="", model="m")
    clf._personen_nebenrolle("Versicherungsnehmer Max Mustermann\nMitversicherte Personen: Lebenspartnerin Erika, Sohn Ben", c)
    assert c.personen == ["Max", "Erika", "Ben"]


def test_panel_ohne_inline_handler_und_mit_csp():
    import re
    from pathlib import Path
    st = Path(__file__).parents[1] / "ablagebiber/app/ablagebiber/static"
    html = (st / "index.html").read_text(encoding="utf-8")
    js = (st / "panel.js").read_text(encoding="utf-8")
    assert not re.search(r"\son[a-z]+=", html) and "onclick" not in js and "<script>" not in html
    assert "Content-Security-Policy" in (Path(__file__).parents[1] / "ablagebiber/app/ablagebiber/web.py").read_text()


