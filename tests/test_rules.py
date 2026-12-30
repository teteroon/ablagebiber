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
                                None, date(2025, 9, 23))
    assert n == "Kündigungsbestätigung Erika Max Beispielfunk GmbH Kabel - 23.09.2025.pdf"
    # Kurzname vorne, keine Doppelungen
    n = taxonomy.build_filename("Kontoauszug", ["Max"], "Sparkasse Beispielland", "August 2022",
                                date(2022, 9, 6), kurzname="Kontoauszug August 2022")
    assert n == "Kontoauszug August 2022 Max Sparkasse Beispielland - 06.09.2022.pdf"
    assert taxonomy.target_folder("Kontoauszug", [], None, date(2022, 9, 6), None) == "Kontoauszüge/2022"
    assert taxonomy.target_folder("Vertrag", [], "Musterfunk", None, None) == "Verträge/Musterfunk"
    assert taxonomy.target_folder("Zeugnis", ["Mia"], None, None, None) == "Persönliches/Mia"


def test_parse_filename_roundtrip():
    p = taxonomy.parse_filename("Steuerbescheid Erika Max Finanzamt Neustadt 2021 - 23.08.2022 (2).pdf")
    assert p["type"] == "Steuerbescheid" and p["personen"] == ["Erika", "Max"]
    assert p["date"] == date(2022, 8, 23) and p["rest"].startswith("Finanzamt")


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
    a = "Rechnung Nr 123 vom 24.09.2025 Betrag 100,00 EUR " * 20
    assert dedup.decide(a, a, "x.pdf", 0.97, True).duplicate
    assert not dedup.decide(a, a, "x.pdf", 0.97, False).duplicate
    assert not dedup.decide(a, a.replace("123", "999").replace("100", "250"), "x", 0.995, True).duplicate


def test_datum_geburtsdatum_formularstand_und_umbruch():
    from ablagebiber.extract import extract
    e = extract("Bezüge für August 2022\nGeb.-Datum 09.09.1999 Eintritt 01.08.2019\n23.08.202\n2 Blatt 1")
    assert e.first_good_date().isoformat() == "2022-08-23"
    e = extract("Geburtsdatum: 09.09.1999 Aufnahmedatum: 25.08.2022 Rev.Nr. 01 Freigabe 05.09.2021")
    assert e.labeled_date.isoformat() == "2022-08-25"
    assert {d.isoformat() for d in e.bad_dates} == {"1999-09-09", "2021-09-05"}
    assert extract("Musterstadt, den 24.08.2022").labeled_date.isoformat() == "2022-08-24"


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
    e = extract("Name Geburtsdatum\n: 09.09.1999 Aufnahmedatum: 25.08.2022")
    assert e.labeled_date == date(2022, 8, 25) and date(1999, 9, 9) in e.bad_dates
    e = extract("Pers.-Nr. Geburtsdatum Steuerklasse Konfession Eintrittsdatum xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\n"
                "00001 09.09.99 00 1 -- 01.08.2019 xxxxxxxxxxxxxxxxxxxxxxxx\n23.08.202\n2 Blatt 1")
    assert e.latest_good_date() == date(2022, 8, 23)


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
    e = extract("Geburtsdatum\r\n00001 09.09.99\r\n23.08.202\r\n2 Blatt 1")
    assert date(2022, 8, 23) in e.dates
    e = extract("Kontoauszug 8/2022\n02.08.2022 Lastschrift Kartenzahlung Zeitraum 03.09.2022-08.09.2022 76,54\n"
                "30.08.2022 Gutschrift 6,54\nEinzug am 06.10.2022")
    assert e.last_booking_date() == date(2022, 8, 30)
