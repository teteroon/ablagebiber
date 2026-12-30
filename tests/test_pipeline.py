import asyncio
import shutil

import pytest

from ablagebiber.classifier import Classifier
from ablagebiber.config import Config
from ablagebiber.db import DB
from ablagebiber.institutions import Institutions
from ablagebiber.pipeline import Index, Pipeline
from fakes import FakeBridge, FakeLLM
from helpers import LETTER, jpeg_bytes, text_image

pytestmark = pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract fehlt")

ANSWER = {"begruendung": "Kontoauszug der Sparkasse", "dokumenttyp": "Kontoauszug",
          "absender": "Sparkasse Musterstadt",
          "dokumentdatum": "2026-03-14", "periode": "März 2026", "personen": ["Max"],
          "kurzname": "Kontoauszug März 2026", "institution": "Sparkasse Musterstadt",
          "steuerrelevant": False, "konfidenz": 0.93}


def setup(tmp_path, mode="live", answer=ANSWER, second=None):
    cfg = Config(mode=mode, ocr_languages="deu")
    db = DB(tmp_path / "d.db")
    inst = Institutions(db)
    llm = FakeLLM(answer, second)
    clf = Classifier(llm, inst)
    br = FakeBridge()
    idx = Index()
    return cfg, db, br, llm, Pipeline(cfg, db, br, clf, inst, idx), idx


def test_live_sorts_and_deletes_inbox(tmp_path):
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    br.fs["inbox"]["scan.jpg"] = jpeg_bytes(text_image(LETTER))
    out = asyncio.run(pipe.process({"path": "scan.jpg"}))
    assert out.outcome == "sorted", out.detail
    assert out.target == "Kontoauszüge/2026/Kontoauszug März 2026 Max Sparkasse Musterstadt - 14.03.2026.pdf"
    assert "scan.jpg" not in br.fs["inbox"]
    tags = br.tags_[("unterlagen", out.target)]
    assert "Max" in tags and "ablagebiber" in tags
    assert br.fs["unterlagen"][out.target].startswith(b"%PDF")
    # Lerneffekt Institution
    assert db.institutions()[0]["name"] == "Sparkasse Musterstadt"
    # Gleiche Datei erneut -> L1-Duplikat
    br.fs["inbox"]["scan2.jpg"] = jpeg_bytes(text_image(LETTER))
    raw = br.fs["inbox"]["scan2.jpg"]
    br.fs["inbox"]["again.jpg"] = br.fs["inbox"].pop("scan2.jpg")
    out2 = asyncio.run(pipe.process({"path": "again.jpg"}))
    assert out2.outcome in ("duplicate", "sorted")


def test_l1_duplicate_requires_existing_copy(tmp_path):
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    data = jpeg_bytes(text_image(LETTER))
    import hashlib
    sha = hashlib.sha256(data).hexdigest()
    idx.add("Kontoauszüge/alt.pdf", {"path": "Kontoauszüge/alt.pdf", "xattrs": {"app.ablagebiber.sha256": sha}})
    br.fs["inbox"]["x.jpg"] = data
    out = asyncio.run(pipe.process({"path": "x.jpg"}))
    # Kopie existiert im FS nicht -> nicht löschen, Index korrigieren
    assert out.outcome == "retry" and "x.jpg" in br.fs["inbox"]
    # Kopie existiert und hat nachweislich dieselbe Prüfsumme (z. B. Bild-Companion)
    br.fs["unterlagen"]["Kontoauszüge/alt.pdf"] = data
    idx.add("Kontoauszüge/alt.pdf", {"path": "Kontoauszüge/alt.pdf", "xattrs": {"app.ablagebiber.sha256": sha}})
    out = asyncio.run(pipe.process({"path": "x.jpg"}))
    assert out.outcome == "duplicate" and "x.jpg" not in br.fs["inbox"]


def test_shadow_writes_nothing(tmp_path):
    cfg, db, br, llm, pipe, idx = setup(tmp_path, mode="shadow")
    br.fs["inbox"]["scan.jpg"] = jpeg_bytes(text_image(LETTER))
    out = asyncio.run(pipe.process({"path": "scan.jpg"}))
    assert out.outcome == "proposed"
    assert br.fs["unterlagen"] == {} and "scan.jpg" in br.fs["inbox"]


def test_escalation_and_person_consensus(tmp_path):
    low = dict(ANSWER, konfidenz=0.5, dokumenttyp="Rechnung", personen=["Max", "Erika"])
    cfg, db, br, llm, pipe, idx = setup(tmp_path, answer=low, second=ANSWER)
    br.fs["inbox"]["scan.jpg"] = jpeg_bytes(text_image(LETTER))
    out = asyncio.run(pipe.process({"path": "scan.jpg"}))
    c = out.classification
    assert c["escalated"] and c["doc_type"] == "Kontoauszug"
    # Erika nur vom LLM genannt, Prüffrage verneint -> kein Tag
    assert c["personen"] == ["Max"]


def test_unsupported_format_tagged(tmp_path):
    cfg, db, br, llm, pipe, idx = setup(tmp_path)
    br.fs["inbox"]["notiz.txt"] = b"hallo"
    out = asyncio.run(pipe.process({"path": "notiz.txt"}))
    assert out.outcome == "unprocessable"
    assert "Nicht verarbeitbar" in br.tags_[("inbox", "notiz.txt")]


class TwoModelLLM(FakeLLM):
    """Primär- und Prüfmodell mit unterschiedlichen Antworten."""

    def __init__(self, primary, reviewer, judge=None):
        super().__init__(primary)
        self.reviewer, self.judge = reviewer, judge

    async def chat_json(self, system, user, schema, model=None, retries=2, num_ctx=None, **kw):
        from ablagebiber.llm import LLMResult
        self.calls.append({"model": model, "user": user, "schema": schema})
        if "dokumenttyp" in schema.get("properties", {}):
            if model == "pruefer:1":
                data = self.judge if ("uneinig" in user and self.judge) else self.reviewer
            else:
                data = self.answer
        elif "auswahl" in schema.get("properties", {}):
            data = {"auswahl": "neu"}
        else:
            data = {p: False for p in schema["properties"]}
        return LLMResult(data=dict(data), model=model or self.model, seconds=0.1, prompt_tokens=1, output_tokens=1)


def _clf(tmp_path, llm):
    from ablagebiber.classifier import Classifier
    from ablagebiber.db import DB
    from ablagebiber.institutions import Institutions
    return Classifier(llm, Institutions(DB(tmp_path / "r.db")), review_model="pruefer:1")


def test_review_agree(tmp_path):
    llm = TwoModelLLM(ANSWER, dict(ANSWER, konfidenz=0.8, personen=["Max", "Erika"]))
    c = asyncio.run(_clf(tmp_path, llm).classify(["Sparkasse Musterstadt Kontoauszug Datum: 14.03.2026 Herrn Max Mustermann"]))
    assert c.doc_type == "Kontoauszug" and not c.escalated and c.confidence >= 0.95
    assert "+pruefer:1" in c.model
    # Erika nur vom Prüfer, nicht im Text -> kein Konsens (Prüffrage verneint)
    assert c.personen == ["Max"]


def test_review_disagree_judge(tmp_path):
    judge = dict(ANSWER, konfidenz=0.9)
    llm = TwoModelLLM(dict(ANSWER, dokumenttyp="Rechnung"), ANSWER, judge)
    c = asyncio.run(_clf(tmp_path, llm).classify(["Sparkasse Musterstadt Kontoauszug Datum: 14.03.2026"]))
    assert c.escalated and c.doc_type == "Kontoauszug"
    assert any("uneinig" in x["user"] for x in llm.calls)


# --- Zurückstellung nach Sonstiges ---

def _clf_for(llm, tmp_path):
    from ablagebiber.classifier import Classifier
    from ablagebiber.db import DB
    from ablagebiber.institutions import Institutions
    return Classifier(llm, Institutions(DB(tmp_path / "t.db")), threshold=0.85, fallback_threshold=0.6)


_LOHN = {"begruendung": "Lohnabrechnung", "dokumenttyp": "Lohnschein", "absender": "Beispielwerke",
         "institution": "Beispielwerke", "kurzname": "Lohnabrechnung Januar 2023",
         "dokumentdatum": "2023-01-31", "periode": "Januar 2023", "personen": [],
         "steuerrelevant": False, "konfidenz": 0.7}
_TEXT = ["Beispielwerke Entgeltabrechnung Januar 2023 Lohn Brutto Netto Abrechnungsmonat"]


def test_eskalation_einig_bleibt_trotz_mittlerer_konfidenz(tmp_path):
    llm = FakeLLM(_LOHN)
    got = asyncio.run(_clf_for(llm, tmp_path).classify(_TEXT))
    assert got.escalated and got.doc_type == "Lohnschein" and got.type_suggested == "Lohnschein"


def test_eskalation_uneinig_und_unsicher_wird_sonstiges(tmp_path):
    second = dict(_LOHN, dokumenttyp="Gehaltsaenderung", konfidenz=0.7)
    llm = FakeLLM(_LOHN, second=second)
    got = asyncio.run(_clf_for(llm, tmp_path).classify(_TEXT))
    assert got.doc_type == "Sonstiges" and got.type_suggested == "Gehaltsaenderung"


def test_sehr_niedrige_konfidenz_wird_sonstiges(tmp_path):
    low = dict(_LOHN, konfidenz=0.3)
    got = asyncio.run(_clf_for(FakeLLM(low), tmp_path).classify(_TEXT))
    assert got.doc_type == "Sonstiges" and got.type_suggested == "Lohnschein"


# --- Ablage-Gedächtnis und Personen nur aus dem Kopf von Auszügen ---

def test_ablage_gedaechtnis_bevorzugt_belegten_arbeitgeber(tmp_path):
    from ablagebiber.memory import FilingMemory
    db = DB(tmp_path / "m.db")
    for n in ("Beispielwerke", "Minijob-Zentrale"):
        db.institution_upsert(n, [], [])
    inst = Institutions(db)
    mem = FilingMemory()
    paths = [f"Lohn und Steuer/2024/Lohnabrechnung Erika Beispielwerke {m} 2024 - 15.0{i}.2024.pdf"
             for i, m in enumerate(["Januar", "Februar", "März"], 1)]
    paths.append("Institutionen/2024/Schreiben Minijob-Zentrale - 04.03.2024.pdf")
    mem.build(paths, inst, exclude={paths[0]})
    assert mem.evidence("Lohn und Steuer", "Beispielwerke") == 2
    assert mem.prefer("Lohn und Steuer", "Minijob-Zentrale", ["Minijob-Zentrale", "Beispielwerke"]) == "Beispielwerke"
    assert mem.prefer("Lohn und Steuer", "Beispielwerke", ["Minijob-Zentrale"]) is None
    assert mem.prefer("Rechnungen und Nachweise", "Minijob-Zentrale", ["Beispielwerke"]) is None


def test_kontoauszug_personen_nur_aus_kopf(tmp_path):
    head = "Sparkasse Musterstadt Herrn Max Mustermann Hauptstr. 1 Kontoauszug 10/2025 Buchungstag Wert Vorgang "
    rows = "\n" + "\n".join(f"Buchung {i} Überweisung Taschengeld Mia Mustermann 10,00" for i in range(80))
    ans = dict(ANSWER, personen=["Max", "Mia"])
    clf = Classifier(FakeLLM(ans), Institutions(DB(tmp_path / "p.db")))
    got = asyncio.run(clf.classify([head + rows]))
    assert got.personen == ["Max"]


def test_bank_aus_iban_im_kopf():
    from ablagebiber.classifier import bank_from_header
    head = "Kontoauszug Nr. 10 IBAN DE12 1007 0000 0123 4567 00 Herrn Max Mustermann"
    assert bank_from_header(head, ["Beispiel Baubank", "Deutsche Bank"], "Beispiel Baubank") == "Deutsche Bank"
    assert bank_from_header(head, ["Deutsche Bank"], "Deutsche Bank") is None
    assert bank_from_header(head, ["Beispiel Baubank"], "Beispiel Baubank") is None  # Deutsche Bank nicht im Text
    spk = "IBAN DE12 1005 0000 0123 4567 00"
    assert bank_from_header(spk, ["Sparkasse Beispielland", "Deutsche Bank"], "Deutsche Bank") == "Sparkasse Beispielland"


def test_bank_aus_iban_registereintrag_wenn_name_nur_im_kleingedruckten():
    from ablagebiber.classifier import bank_from_header
    head = "IBAN DE12 1007 0000 0123 4567 00"
    assert bank_from_header(head, ["Beispiel Baubank"], "Beispiel Baubank", ["Beispiel Baubank", "Deutsche Bank"]) == "Deutsche Bank"
    assert bank_from_header(head, ["Beispiel Baubank"], "Beispiel Baubank", ["Beispiel Baubank"]) is None


# --- Kaskade lokal -> Cloud ---

class CascadeLLM(FakeLLM):
    def __init__(self, local, cloud, cloud_fails=False):
        super().__init__(local)
        self.cloud, self.cloud_fails = cloud, cloud_fails

    async def chat_json(self, system, user, schema, model=None, retries=2, num_ctx=None, **kw):
        if model and model.startswith("mistral/"):
            self.calls.append({"user": user, "schema": schema, "model": model})
            if self.cloud_fails:
                raise RuntimeError("offline")
            from ablagebiber.llm import LLMResult
            return LLMResult(data=dict(self.cloud), model=model, seconds=0.1, prompt_tokens=1, output_tokens=1)
        return await super().chat_json(system, user, schema, model, retries, num_ctx)


_SURE_TEXT = ["Sparkasse Musterstadt Herrn Max Mustermann Kontoauszug März 2026 vom 14.03.2026 Kontostand Buchungstag"]


def _casc(tmp_path, llm):
    db = DB(tmp_path / "c.db")
    db.institution_upsert("Sparkasse Musterstadt", [], [])
    return Classifier(llm, Institutions(db), cloud_model="mistral/mistral-small-latest")


def test_kaskade_sicher_bleibt_lokal(tmp_path):
    llm = CascadeLLM(dict(ANSWER, konfidenz=0.95), dict(ANSWER, dokumenttyp="Rechnung"))
    clf = _casc(tmp_path, llm)
    assert clf.sure_reasons(llm.answer, __import__("ablagebiber.extract", fromlist=["x"]).extract(_SURE_TEXT[0]), _SURE_TEXT[0]) == []
    got = asyncio.run(clf.classify(_SURE_TEXT))
    assert got.route == "lokal" and got.doc_type == "Kontoauszug"
    assert not any(c.get("model") for c in llm.calls)


def test_kaskade_unsicher_geht_in_die_cloud(tmp_path):
    local = dict(ANSWER, konfidenz=0.8)  # kleine Unsicherheit reicht
    cloud = dict(ANSWER, konfidenz=0.9)
    llm = CascadeLLM(local, cloud)
    got = asyncio.run(_casc(tmp_path, llm).classify(_SURE_TEXT))
    assert got.route == "cloud" and got.model == "mistral/mistral-small-latest"
    assert "lokal_konfidenz" in got.issues and not got.needs_review


def test_kaskade_unbekannter_absender_geht_in_die_cloud(tmp_path):
    local = dict(ANSWER, konfidenz=0.97, institution="Volksbank", absender="Volksbank")
    llm = CascadeLLM(local, ANSWER)
    got = asyncio.run(_casc(tmp_path, llm).classify(_SURE_TEXT))
    assert got.route == "cloud" and "lokal_absender_unbekannt" in got.issues


def test_kaskade_ohne_internet_bleibt_lokal_und_markiert(tmp_path):
    llm = CascadeLLM(dict(ANSWER, konfidenz=0.8), ANSWER, cloud_fails=True)
    got = asyncio.run(_casc(tmp_path, llm).classify(_SURE_TEXT))
    assert got.route == "lokal_ohne_cloud" and got.needs_review and got.doc_type == "Kontoauszug"


def test_kaskade_cloud_felder_brauchen_textbeleg(tmp_path):
    local = dict(ANSWER, konfidenz=0.8, steuerrelevant=False)
    cloud = dict(ANSWER, personen=["Max", "Erika"], steuerrelevant=True, institution="DATEV", absender="DATEV")
    llm = CascadeLLM(local, cloud)
    got = asyncio.run(_casc(tmp_path, llm).classify(_SURE_TEXT))
    assert got.route == "cloud"
    assert got.personen == ["Max"] and got.steuer is False and got.institution == "Sparkasse Musterstadt"


def test_ablage_gedaechtnis_deutlich_besser_belegt_gewinnt(tmp_path):
    from ablagebiber.memory import FilingMemory
    mem = FilingMemory()
    mem.counts[("Lohn und Steuer", "Beispielwerke")] = 40
    mem.counts[("Lohn und Steuer", "Minijob-Zentrale")] = 3
    assert mem.prefer("Lohn und Steuer", "Minijob-Zentrale", ["Minijob-Zentrale", "Beispielwerke"]) == "Beispielwerke"
    mem.counts[("Lohn und Steuer", "Minijob-Zentrale")] = 14
    assert mem.prefer("Lohn und Steuer", "Minijob-Zentrale", ["Minijob-Zentrale", "Beispielwerke"]) is None


def test_kontoauszug_name_nach_kontostand_im_kopf(tmp_path):
    text = ("Sparkasse Beispielland Kontoauszug 5/2021 Kontostand alt 100,00\nBlatt 1\n" + "x " * 200 +
            "\nHerrn\nMax Mustermann\nHauptstr. 1\n01.05.2021 Gutschrift Mia Mustermann 5,00\n17.05.2021 Lastschrift 3,00")
    ans = dict(ANSWER, personen=["Max", "Mia"], dokumentdatum="2021-05-12")
    clf = Classifier(FakeLLM(ans), Institutions(DB(tmp_path / "q.db")))
    got = asyncio.run(clf.classify([text]))
    assert got.personen == ["Max"] and got.doc_date.isoformat() == "2021-05-17"


def test_pruefer_setzt_nur_pruefen(tmp_path):
    """Prüfer-Modell ändert das Ergebnis nicht, markiert aber bei Widerspruch."""
    text = "Sparkasse Musterstadt Herrn Max Mustermann Kontoauszug 10/2025 vom 31.10.2025"
    other = dict(ANSWER, dokumenttyp="Rechnung", personen=["Max"])
    llm = FakeLLM(ANSWER, second=other)
    clf = Classifier(llm, Institutions(DB(tmp_path / "c.db")), check_model="pruefer:1", threshold=0.0)
    got = asyncio.run(clf.classify([text]))
    base = asyncio.run(Classifier(FakeLLM(ANSWER), Institutions(DB(tmp_path / "d.db")), threshold=0.0)
                       .classify([text]))
    assert (got.doc_type, got.folder, got.personen) == (base.doc_type, base.folder, base.personen)
    assert "pruefer_ordner" in got.review_reasons and got.needs_review


def test_mehrheitsentscheid(tmp_path):
    """Drei Durchläufe: der Typ mit Mehrheit gewinnt, Uneinigkeit setzt Prüfen."""
    text = "Sparkasse Musterstadt Herrn Max Mustermann Kontoauszug 10/2025 vom 31.10.2025"

    class Seq(FakeLLM):
        async def chat_json(self, system, user, schema, model=None, retries=2, num_ctx=None, seed=7, temperature=0, images=None, **kw):
            r = await super().chat_json(system, user, schema, model, retries, num_ctx)
            if "dokumenttyp" in schema.get("properties", {}) and seed == 8:
                r.data["dokumenttyp"] = "Rechnung"
            return r

    clf = Classifier(Seq(ANSWER), Institutions(DB(tmp_path / "v.db")), votes=3)
    got = asyncio.run(clf.classify([text]))
    assert got.doc_type == "Kontoauszug" and "typ_uneinig" in got.review_reasons


def test_person_aus_anrede(tmp_path):
    text = "Muster Versicherung AG\nHerrn\nMustermann\nHauptstr. 1\nSehr geehrter Herr Mustermann, anbei Ihr Angebot vom 03.03.2025"
    ans = dict(ANSWER, dokumenttyp="Versicherungsvertrag", personen=[], institution="Muster Versicherung")
    clf = Classifier(FakeLLM(ans), Institutions(DB(tmp_path / "a.db")))
    got = asyncio.run(clf.classify([text]))
    assert got.personen == ["Max"] and "person_aus_anrede" in got.review_reasons


def test_lohnschein_abrechnungsmonat(tmp_path):
    text = "Muster GmbH\nHerrn Max Mustermann\nAbrechnung 11.2020\nBrutto 1.000,00 Netto 800,00"
    ans = dict(ANSWER, dokumenttyp="Lohnschein", dokumentdatum="", personen=["Max"], institution="Muster GmbH")
    clf = Classifier(FakeLLM(ans), Institutions(DB(tmp_path / "l.db")))
    got = asyncio.run(clf.classify([text]))
    from datetime import date
    assert got.doc_date == date(2020, 11, 30) and got.personen == ["Max"]
