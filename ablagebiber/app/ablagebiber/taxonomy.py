"""Feste Fachregeln: Dokumenttypen, Zielordner, Anzeigenamen, Namensschema.

Alles hier ist deterministisch. Das LLM wählt nur einen Typ aus der festen Liste,
Ordner, Dateiname und Steuer-Tag entstehen per Code.
"""
from __future__ import annotations

import re
from datetime import date

from .household import PERSONEN

DOKUMENTTYP_TO_FOLDER: dict[str, str] = {
    "Versicherungsvertrag": "Verträge", "Versicherungsnachtrag": "Verträge",
    "Vertrag": "Verträge", "Kreditvertrag": "Verträge", "Darlehensvertrag": "Verträge",
    "Kuendigungsbestaetigung": "Verträge", "Arbeitsvertrag": "Verträge",
    "Kontoauszug": "Kontoauszüge", "Kreditkartenabrechnung": "Kontoauszüge",
    "Depot": "Kontoauszüge", "Wertpapier": "Kontoauszüge",
    "Lohnschein": "Lohn und Steuer", "Steuerbescheid": "Lohn und Steuer",
    "Steuererklaerung": "Lohn und Steuer", "Rentenauskunft": "Lohn und Steuer",
    "Lohnsteuerbescheinigung": "Lohn und Steuer", "Gehaltsaenderung": "Lohn und Steuer",
    "Rechnung": "Rechnungen und Nachweise", "Quittung": "Rechnungen und Nachweise",
    "Mahnung": "Rechnungen und Nachweise", "Nebenkostenabrechnung": "Rechnungen und Nachweise",
    "Lieferschein": "Rechnungen und Nachweise", "Gutschrift": "Rechnungen und Nachweise",
    "Behoerdenschreiben": "Institutionen", "Bescheid": "Institutionen",
    "Sozialversicherung": "Institutionen",
    "Arztbrief": "Gesundheit", "Befund": "Gesundheit", "Rezept": "Gesundheit",
    "Krankenkasse": "Gesundheit",
    "Persoenliches": "Persönliches", "Zeugnis": "Persönliches",
    "Arbeitszeugnis": "Persönliches", "Ausweis": "Persönliches",
    "Schulungsunterlagen": "Persönliches",
    "Sonstiges": "Sonstiges",
}

DOKUMENTTYPEN: list[str] = list(DOKUMENTTYP_TO_FOLDER)

# Anzeigeform im Dateinamen (Umlaute bleiben).
TYPE_DISPLAY: dict[str, str] = {
    "Kuendigungsbestaetigung": "Kündigungsbestätigung",
    "Steuererklaerung": "Steuererklärung",
    "Gehaltsaenderung": "Gehaltsänderung",
    "Behoerdenschreiben": "Behördenschreiben",
    "Persoenliches": "Persönliches",
}
DISPLAY_TO_TYPE = {v: k for k, v in TYPE_DISPLAY.items()}

# Kurzbeschreibung je Typ für den Prompt (hilft kleinen Modellen bei Abgrenzungen).
TYPE_HINTS: dict[str, str] = {
    "Versicherungsvertrag": "Police, Versicherungsschein, Antrag einer Versicherung",
    "Versicherungsnachtrag": "Nachtrag, Beitragsanpassung, Beitragsrechnung einer bestehenden Versicherung",
    "Vertrag": "sonstiger Vertrag (Miete, Mobilfunk, Strom, Abo), Auftragsbestätigung eines Vertrags",
    "Kreditvertrag": "Ratenkredit, Kreditkarte-Vertrag",
    "Darlehensvertrag": "Immobilien- oder Bauspardarlehen",
    "Kuendigungsbestaetigung": "Bestätigung einer Kündigung",
    "Arbeitsvertrag": "Arbeitsvertrag oder Änderungsvertrag zum Arbeitsverhältnis",
    "Kontoauszug": "Kontoauszug Girokonto, Tagesgeld, Kontoabschluss",
    "Kreditkartenabrechnung": "Monatsabrechnung einer Kreditkarte",
    "Depot": "Depotauszug, Jahresdepotauszug, Vermögensübersicht",
    "Wertpapier": "Wertpapierabrechnung Kauf/Verkauf, Dividende, Ertragsabrechnung",
    "Lohnschein": "Gehaltsabrechnung, Entgeltabrechnung, Lohnabrechnung",
    "Steuerbescheid": "Bescheid des Finanzamts über Einkommensteuer o. ä.",
    "Steuererklaerung": "Steuererklärung, ELSTER-Ausdruck, Anlage",
    "Rentenauskunft": "Renteninformation, Rentenauskunft der Rentenversicherung",
    "Lohnsteuerbescheinigung": "Ausdruck der elektronischen Lohnsteuerbescheinigung",
    "Gehaltsaenderung": "Gehaltserhöhung, Prämien-/Bonusvereinbarung",
    "Rechnung": "Rechnung, Abschlagsrechnung (nicht Arzt/Versicherung)",
    "Quittung": "Kassenbon, Quittung, Zahlungsbestätigung",
    "Mahnung": "Zahlungserinnerung, Mahnung",
    "Nebenkostenabrechnung": "Betriebskosten-, Heizkosten-, Nebenkostenabrechnung",
    "Lieferschein": "Lieferschein, Versandbestätigung, Auftragsbestätigung",
    "Gutschrift": "Gutschrift, Erstattung, Rückzahlung eines Händlers oder Dienstleisters",
    "Behoerdenschreiben": "allgemeines Schreiben einer Behörde, Stadt, Schule, Gericht",
    "Bescheid": "Bescheid einer Behörde (nicht Finanzamt), z. B. Elterngeld, Kindergeld, Gebühren",
    "Sozialversicherung": "Meldebescheinigung zur Sozialversicherung, SV-Ausweis",
    "Arztbrief": "Arztbrief, Entlassbrief, Überweisung",
    "Befund": "Laborbefund, Röntgen-/MRT-Befund, Arztrechnung, Impf-/Testnachweis",
    "Rezept": "Rezept, Verordnung",
    "Krankenkasse": "Schreiben der Krankenkasse (Beitrag, Leistung, Bonus, Mitgliedsantrag)",
    "Persoenliches": "Urkunde, persönliches Schreiben, Familiendokument",
    "Zeugnis": "Schulzeugnis, Kita-Bericht",
    "Arbeitszeugnis": "Arbeitszeugnis, Zwischenzeugnis",
    "Ausweis": "Ausweis, Pass, Führerschein, Karte",
    "Schulungsunterlagen": "Zertifikat, Teilnahmebestätigung, Kursunterlagen",
    "Sonstiges": "nur wenn wirklich nichts passt",
}

# Typen, die per Regel steuerrelevant sind (das LLM darf zusätzlich markieren).
STEUER_TYPES = {
    "Lohnsteuerbescheinigung", "Steuerbescheid", "Steuererklaerung",
    "Nebenkostenabrechnung", "Rentenauskunft",
}

FOLDERS = sorted(set(DOKUMENTTYP_TO_FOLDER.values()))

# Eigene Ordnernamen aus der Konfiguration: Standardname -> gewünschter Name.
_FOLDER_NAMES: dict[str, str] = {}


def set_folder_names(names: dict[str, str]) -> None:
    _FOLDER_NAMES.clear()
    for key, value in names.items():
        if key in FOLDERS and sanitize_readable(value):
            _FOLDER_NAMES[key] = sanitize_foldername(value)


def folder_name(default: str) -> str:
    return _FOLDER_NAMES.get(default, default)


def all_folder_names() -> set[str]:
    return {folder_name(f) for f in FOLDERS}

_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_SPACES = re.compile(r"\s+")


def folder_for(doc_type: str) -> str:
    return folder_name(DOKUMENTTYP_TO_FOLDER.get(doc_type, "Sonstiges"))


def display_type(doc_type: str) -> str:
    return TYPE_DISPLAY.get(doc_type, doc_type)


def is_steuer(doc_type: str, llm_flag: bool) -> bool:
    return doc_type in STEUER_TYPES or bool(llm_flag)


def clean_part(text: str | None, max_len: int = 60) -> str:
    """Bereinigt einen Namensbestandteil: keine Pfadzeichen, keine Mehrfach-Leerzeichen,
    kein führender Unterstrich oder Punkt."""
    if not text:
        return ""
    text = _ILLEGAL.sub(" ", str(text))
    text = _SPACES.sub(" ", text).strip(" .-_")
    return text[:max_len].strip()


_BAD_KURZNAMEN = {"dokument", "scan", "datei", "pdf", "dok", "file", "unbekannt"}
_FS_ILLEGAL = re.compile(r'[/\\:*?"<>|]')


_CONTROL = re.compile("[\x00-\x1f\u202a-\u202e\u2066-\u2069]")


def _cut(text: str, max_bytes: int) -> str:
    """Kürzt nach Bytes: Dateisysteme begrenzen Namen auf 255 Byte, Umlaute zählen doppelt."""
    return text.encode("utf-8")[:max_bytes].decode("utf-8", "ignore").strip()


def sanitize_readable(s: str | None) -> str:
    if not s:
        return ""
    s = _FS_ILLEGAL.sub("", _CONTROL.sub("", str(s)))
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def sanitize_foldername(s: str | None) -> str:
    s = _cut(_FS_ILLEGAL.sub("", _CONTROL.sub("", s or "")).strip().lstrip("._"), 100)  # kein Unterstrich vorne
    return s or "Unbekannt"


def year_for(doc_date: date | None, periode: str | None) -> str:
    if doc_date:
        return str(doc_date.year)
    if periode:
        m = re.search(r"(20\d{2}|19\d{2})", periode)
        if m:
            return m.group(1)
    return str(date.today().year)


def target_folder(doc_type: str, personen: list[str], institution: str | None,
                  doc_date: date | None, periode: str | None) -> str:
    """Verträge/{Institution} · Persönliches/{Person} · sonst {Ordner}/{Jahr}."""
    top = folder_for(doc_type)
    if top == folder_name("Verträge"):
        sub = sanitize_foldername(institution) if institution else "Sonstige"
    elif top == folder_name("Persönliches"):
        sub = sanitize_foldername(personen[0]) if personen else "Sonstige"
    else:
        sub = year_for(doc_date, periode)
    return f"{top}/{sub}"


def build_filename(doc_type: str, personen: list[str], institution: str | None,
                   periode: str | None, doc_date: date | None, ext: str = ".pdf",
                   kurzname: str | None = None) -> str:
    """Namensschema:
    ``{Kurzname|Typ} {Personen} {Institution} {Periode} - DD.MM.YYYY.pdf``.

    Kurzname statt Typ, wenn vorhanden und nicht generisch. Bestandteile, die schon im
    Namen stehen, werden nicht doppelt angehängt. Personen alphabetisch.
    """
    k = sanitize_readable(kurzname)
    parts = [k] if k and k.lower() not in _BAD_KURZNAMEN else [sanitize_readable(display_type(doc_type))]

    def already(token: str) -> bool:
        return f" {token.lower()} " in f" {' '.join(parts)} ".lower()

    neue = [p for p in sorted(set(personen or [])) if not already(p)]
    if neue:
        parts.append(" ".join(neue))
    inst = sanitize_readable(institution)[:60].strip()
    if inst and not already(inst):
        parts.append(inst)
    prd = sanitize_readable(periode)
    if prd and not already(prd):
        parts.append(prd)
    day = f" - {doc_date:%d.%m.%Y}" if doc_date else ""
    # Gekürzt wird vor dem Datum, damit es im Namen erhalten bleibt.
    stem = " ".join(p for p in parts if p).lstrip("._ ")[:200 - len(day)]
    stem = _cut(stem, 220 - len(day)) or sanitize_readable(doc_type) or "Dokument"
    return stem + day + ext


_NAME_RE = re.compile(r"^(?P<body>.+?)(?: - (?P<d>\d{2})\.(?P<m>\d{2})\.(?P<y>\d{4}))?(?: \(\d+\))?$")


def parse_filename(name: str) -> dict:
    """Zerlegt einen Ablagenamen grob (für das Ablage-Gedächtnis).

    Gibt type, personen, rest (Institution + Periode zusammen) und date zurück.
    """
    stem = name.rsplit(".", 1)[0]
    m = _NAME_RE.match(stem)
    if not m:
        return {}
    body = m.group("body")
    d = None
    if m.group("y"):
        try:
            d = date(int(m.group("y")), int(m.group("m")), int(m.group("d")))
        except ValueError:
            d = None
    tokens = body.split(" ")
    doc_type = None
    # Typ kann aus einem Wort bestehen (Anzeigeform oder Schlüssel).
    first = tokens[0] if tokens else ""
    if first in DISPLAY_TO_TYPE:
        doc_type = DISPLAY_TO_TYPE[first]
    elif first in DOKUMENTTYP_TO_FOLDER:
        doc_type = first
    rest = tokens[1:] if doc_type else tokens
    personen = []
    while rest and rest[0] in PERSONEN:
        personen.append(rest.pop(0))
    return {"type": doc_type, "personen": personen, "rest": " ".join(rest), "date": d}
