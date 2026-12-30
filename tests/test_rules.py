from datetime import date

from ablagebiber import taxonomy
from ablagebiber.extract import extract
from ablagebiber.institutions import Institutions, norm
from ablagebiber.db import DB
from ablagebiber import dedup


def test_folder_mapping_complete():
    assert taxonomy.folder_for("Lohnschein") == "Lohn und Steuer"
    assert taxonomy.folder_for("Unbekannt") == "Sonstiges"
    assert len(taxonomy.DOKUMENTTYPEN) >= 35


def test_build_filename_order_and_cleaning():
    n = taxonomy.build_filename("Kuendigungsbestaetigung", ["Max", "Erika"], "Beispielfunk GmbH / Kabel",
                                None, date(2026, 5, 12))
    assert n == "Kündigungsbestätigung Erika Max Beispielfunk GmbH Kabel - 12.05.2026.pdf"
    # Kurzname vorne, keine Doppelungen
    n = taxonomy.build_filename("Kontoauszug", ["Max"], "Sparkasse Beispielland", "Oktober 2017",
                                date(2017, 11, 1), kurzname="Kontoauszug Oktober 2017")
    assert n == "Kontoauszug Oktober 2017 Max Sparkasse Beispielland - 01.11.2017.pdf"
    assert taxonomy.target_folder("Kontoauszug", [], None, date(2017, 11, 1), None) == "Kontoauszüge/2017"
    assert taxonomy.target_folder("Vertrag", [], "Musterfunk", None, None) == "Verträge/Musterfunk"
    assert taxonomy.target_folder("Zeugnis", ["Mia"], None, None, None) == "Persönliches/Mia"


def test_parse_filename_roundtrip():
    p = taxonomy.parse_filename("Steuerbescheid Erika Max Finanzamt Neustadt 2024 - 03.04.2025 (2).pdf")
    assert p["type"] == "Steuerbescheid" and p["personen"] == ["Erika", "Max"]
    assert p["date"] == date(2025, 4, 3) and p["rest"].startswith("Finanzamt")


def test_extract_dates_persons():
    t = "Sparkasse\nDatum: 14.03.2026\nHerrn Max Mustermann\nIBAN DE12 3456 7890 1234 5678 90\nBetrag 1.234,56 €\nKontoauszug"
    ex = extract(t)
    assert ex.labeled_date == date(2026, 3, 14)
    assert "Max" in ex.personen_strong
    assert ex.ibans and ex.amounts == ["1.234,56"]
    assert "Kontoauszug" in ex.type_hints


def test_extract_former_name():
    ex = extract("Frau Erika Beispiel, Hauptstr. 1")
    assert ex.personen_strong == ["Erika"]
    assert extract("Versicherte: Mustermann, Ben").personen_strong == ["Ben"]


def test_weak_person_not_strong():
    ex = extract("Ihr Ansprechpartner: Max Meier")
    assert ex.personen == ["Max"] and ex.personen_strong == []


def test_institutions_match(tmp_path):
    db = DB(tmp_path / "t.db")
    db.institution_upsert("AOK Nord", ["AOK Nord Die Gesundheitskasse für Nord und Süd"], ["Krankenkasse"])
    db.institution_upsert("Sparkasse Musterstadt", [], [])
    inst = Institutions(db)
    assert inst.match("AOK Nord – Die Gesundheitskasse für Nord und Süd").name == "AOK Nord"
    assert inst.match("Sparkasse Musterstadt AG").name == "Sparkasse Musterstadt"
    assert inst.match("Beispielfunk").method == "new"
    assert inst.find_in_text("Ihre AOK Nord informiert") == ["AOK Nord"]
    inst.learn("Sparkasse Musterstadt", "Spk Musterstadt")
    assert inst.match("Spk Musterstadt").method == "exact"
    assert norm("Müller GmbH & Co. KG") == "mueller"


def test_merge(tmp_path):
    db = DB(tmp_path / "t.db")
    a = db.institution_upsert("Musterfunk", [], ["Mobilfunk"])
    b = db.institution_upsert("Deutsche Musterfunk", ["DTAG"], ["Festnetz"])
    db.institution_merge(a, b)
    (only,) = db.institutions()
    assert only["name"] == "Musterfunk" and set(only["aliases"]) == {"Deutsche Musterfunk", "DTAG"}
    assert set(only["roles"]) == {"Mobilfunk", "Festnetz"}


def test_dedup_decision():
    a = "Rechnung Nr 123 vom 01.02.2026 Betrag 100,00 EUR " * 20
    assert dedup.decide(a, a, "x.pdf", 0.97, True).duplicate
    assert not dedup.decide(a, a, "x.pdf", 0.97, False).duplicate
    assert not dedup.decide(a, a.replace("123", "999").replace("100", "250"), "x", 0.995, True).duplicate


def test_datum_geburtsdatum_formularstand_und_umbruch():
    from ablagebiber.extract import extract
    e = extract("Bezüge für Januar 2023\nGeb.-Datum 02.02.1980 Eintritt 01.01.2010\n17.02.202\n3 Blatt 1")
    assert e.first_good_date().isoformat() == "2023-02-17"
    e = extract("Geburtsdatum: 02.02.1975 Aufnahmedatum: 15.03.2023 Rev.Nr. 01 Freigabe 01.04.2022")
    assert e.labeled_date.isoformat() == "2023-03-15"
    assert {d.isoformat() for d in e.bad_dates} == {"1975-02-02", "2022-04-01"}
    assert extract("Musterstadt, den 05.03.2024").labeled_date.isoformat() == "2024-03-05"


def test_institution_mit_angeklebtem_folgetext(tmp_path):
    from ablagebiber.db import DB
    from ablagebiber.institutions import Institutions
    db = DB(tmp_path / "i.db")
    db.institution_upsert("Beispielwerke Musterstadt GmbH", ["Beispielwerke Musterstad"], [])
    inst = Institutions(db)
    assert inst.find_in_text("Abrechnung xx Beispielwerke MusterstadRingweg 5") == [
        "Beispielwerke Musterstadt GmbH"]


def test_datum_umbruch_nach_beschriftung_und_tabellen_geburtsdatum():
    from datetime import date
    from ablagebiber.extract import extract
    e = extract("Name Geburtsdatum\n: 01.01.1990 Aufnahmedatum: 15.03.2023")
    assert e.labeled_date == date(2023, 3, 15) and date(1990, 1, 1) in e.bad_dates
    e = extract("Pers.-Nr. Geburtsdatum Steuerklasse Konfession Eintrittsdatum xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\n"
                "00001 01.01.90 00 1 -- 01.01.2010 xxxxxxxxxxxxxxxxxxxxxxxx\n17.02.202\n3 Blatt 1")
    assert e.latest_good_date() == date(2023, 2, 17)


def test_appears_in_mit_alias(tmp_path):
    from ablagebiber.db import DB
    from ablagebiber.institutions import Institutions
    db = DB(tmp_path / "a.db")
    db.institution_upsert("Amtsgericht Neustadt", [], [])
    db.institution_upsert("Landratsamt Neustadt", ["LRA Neustadt"], [])
    inst = Institutions(db)
    text = "LRA Neustadt Jugendamt ... Beschluss des AG Altstadt vom"
    assert not inst.appears_in("Amtsgericht Neustadt", text)
    assert inst.appears_in("Landratsamt Neustadt", text)


def test_crlf_und_auszugsdatum():
    from datetime import date
    from ablagebiber.extract import extract
    e = extract("Geburtsdatum\r\n00001 01.01.90\r\n17.02.202\r\n3 Blatt 1")
    assert date(2023, 2, 17) in e.dates
    e = extract("Kontoauszug 10/2025\n01.10.2025 Lastschrift Kartenzahlung Zeitraum 01.11.2025-05.11.2025 12,00\n"
                "30.10.2025 Gutschrift 5,00\nEinzug am 04.12.2025")
    assert e.last_booking_date() == date(2025, 10, 30)
