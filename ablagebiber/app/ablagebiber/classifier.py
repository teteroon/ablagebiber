"""Klassifikation: deterministische Vorauswertung + Sprachmodell + Regeln.

Ablauf
1. Vorauswertung (extract.py) und bekannte Absender im Text.
2. Erster LLM-Aufruf mit gekürztem Text (Seite 1-2 + Ende der letzten Seite).
3. Code prüft: Typ gültig, Datum plausibel, Typ passt zu Schlüsselwörtern.
4. Eskalation bei Konfidenz < Schwelle, Sonstiges oder Prüffehler: zweiter Aufruf mit
   mehr Text und dem Erstvorschlag als Hinweis.
5. Personen-Konsens: >= 2 unabhängige Quellen.
6. Absender über den Abgleich mit bekannten Absendern, Graubereich per kurzer Auswahlfrage.
7. Feste Regeln für Typ, Datum, Absender und Steuer (``_finish``).
8. Bildrückfälle: Fehlt Person, Datum oder Absender, wird gezielt das Bild der ersten
   Seite befragt. Ein daraus übernommener Wert setzt immer „Prüfen“.

Einzelne Regeln lassen sich zum Messen über ``RULES_OFF`` abschalten.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from importlib import resources

from rapidfuzz import fuzz

from .extract import RULES_OFF as _RULES_OFF
from .extract import Extraction, extract, find_personen, looks_like_non_document, repair_ocr, statement_date
from . import household
from .institutions import Institutions
from .ocr import render_page, text_quality
from .llm import LLM
from .memory import FilingMemory
from .household import PERSONEN
from .taxonomy import DOKUMENTTYPEN, TYPE_HINTS, folder_for, folder_name, is_steuer

log = logging.getLogger(__name__)

PROMPT_VERSION = "1.0"

# Einzeln abschaltbare Regeln, damit jede Maßnahme getrennt gemessen werden kann.
RULES_OFF = _RULES_OFF

# Bescheid nur mit Rechtsbehelf; sonst ist es ein Behördenschreiben.
_RECHTSBEHELF = re.compile(r"rechtsbehelf|widerspruch|einspruch|klage (beim|vor dem|erheben)", re.I)
# Bestätigung einer Vertragsbeendigung (nicht: Hinweis auf ein Sonderkündigungsrecht).
_BEENDIGUNG = re.compile(
    r"bestätig\w*.{0,80}(kündigung|beendigung|aufhebung|vertragsende)"
    r"|(kündigung|beendigung|aufhebung)\w*.{0,80}bestätig"
    r"|(vertrag|versicherung)\w* (ist|wurde|wird|endet).{0,40}(beendet|aufgehoben|gekündigt|zum \d)", re.I | re.S)
# Regel im Prompt: Schreiben dieser Stellen sind immer Bescheid.
_BESCHEID_IMMER = re.compile(r"familienkasse|kindergeld|unterhaltsvorschuss|\buvg\b|wohngeld|bafög|"
                             r"kostenbeitrag|jobcenter", re.I)
_BEITRAG = re.compile(r"beitragsrechnung|beitragsmitteilung|prämienrechnung|beitragsübersicht|beitragsberechnung|"
                      r"neuer beitrag|ihr beitrag|jahresbeitrag|"
                      r"versicherungsbeitrag|beitrag für (ihre|den|die)", re.I)
_VERSICHERER = re.compile(r"versicherung|versicherer|\bversichert|police|versicherungsschein", re.I)
_VERTRAG_TYPES = {"Versicherungsnachtrag", "Versicherungsvertrag", "Vertrag"}
# Das Modell setzte „steuerrelevant“ trotz Prompt bei monatlichen Lohnscheinen; laut Regel nie.
NO_STEUER_TYPES = {"Lohnschein", "Gehaltsaenderung", "Kontoauszug", "Kreditkartenabrechnung", "Depot", "Arztbrief", "Befund",
                   "Vertrag", "Arbeitsvertrag", "Zeugnis", "Arbeitszeugnis", "Ausweis"}


# Eindeutig steuerrelevant, egal welcher Typ: Steuerbescheinigung einer Bank/Bausparkasse, Post vom Finanzamt.
_STEUER_BESCH = re.compile(r"(?<!lohn)steuerbescheinigung", re.I)
_FINANZAMT = re.compile(r"\bfinanzamt\b[^\n]{0,80}(steuernummer|steuer-nr|bescheid|erklärung)"
                        r"|steuernummer[^\n]{0,40}finanzamt", re.I)


_KINDERGELD = re.compile(r"kindergeld|familienkasse", re.I)
_KFZ = re.compile(r"\bkfz\b|kraftfahrt|kraftfahrzeug|fahrzeugversicherung|autoversicherung|kfz-", re.I)
_MEDIZIN = re.compile(r"praxis|dr\. ?med|zahnarzt|zahnärzt|physiotherap|krankengymnast|klinik|krankenhaus|"
                      r"apotheke|kieferorthop|\bgoä\b|\bgoz\b|heilpraktiker|ergotherap|logopäd", re.I)
_KOSTENPLAN = re.compile(r"kostenaufstellung|vorausschätzung|heil- und kostenplan|kostenplan|behandlungsvertrag|"
                         r"kostenvoranschlag", re.I)
_ARZTRECHNUNG = re.compile(r"\b(rechnung|liquidation|privatrechnung)\b[^\n]{0,200}|\bgoä\b|\bgoz\b|rechnungsbetrag|honorar", re.I)


def steuer_from_text(doc_type: str, full: str) -> bool:
    """Steuerrelevant sind auch Wertpapierabrechnungen und Erträge,
    Kindergeld, Kfz-Versicherungsbeiträge und Arzt-/Zahnarzt-/Physio-Rechnungen."""
    if "steuer_text" in RULES_OFF or doc_type == "Lohnschein":
        return False
    head = full[:4000]
    if doc_type == "Wertpapier":
        return True
    if (doc_type not in NO_STEUER_TYPES and doc_type != "Behoerdenschreiben"
            and re.search(r"riester|altersvorsorgevertrag|zulagenantrag|altersvorsorgezulage", head[:800], re.I)):
        # Nur wenn das Dokument selbst Riester betrifft, nicht eine Buchung oder Erwähnung.
        return True  # Riester ist steuerrelevant
    if re.search(r"gewinn\s*-?\s*und\s*-?\s*verlust|\bguv\b|einnahmen-?überschuss|\beür\b|anlage eür", head, re.I):
        return True
    if (doc_type in ("Bescheid", "Behoerdenschreiben") and "familienkasse" in head[:1500].lower()) or (
            re.search(r"kindergeld", head[:400], re.I) and re.search(r"bescheid", head, re.I)):
        return True
    if doc_type not in NO_STEUER_TYPES and re.search(r"\bfinanzamt\b", head[:600], re.I):
        return True
    if doc_type in ("Versicherungsnachtrag", "Versicherungsvertrag") and _KFZ.search(head) and _BEITRAG.search(head):
        return True
    if (doc_type in ("Befund", "Arztbrief", "Rezept", "Rechnung") and _MEDIZIN.search(head[:1500])
            and re.search(r"rechnung|liquidation", head[:400], re.I) and not _KOSTENPLAN.search(head[:1500])
            and _ARZTRECHNUNG.search(head)):
        return True
    # Depot-/Kontoauszüge erwähnen die Jahressteuerbescheinigung oft nur; zählen nur, wenn sie es selbst sind.
    if doc_type in NO_STEUER_TYPES:
        # Als Überschrift (Zeilenanfang) zählt sie auch auf einer angehängten Seite.
        return bool(_STEUER_BESCH.search(full[:600])) or bool(re.search(
            r"(?im)^[ \t]*(?:jahres)?steuerbescheinigung\b", full))
    return bool(_STEUER_BESCH.search(full)) or (doc_type not in NO_STEUER_TYPES and bool(_FINANZAMT.search(full[:4000])))


_BEHOERDE = re.compile(r"amt\b|ämter|behörde|gericht|verwaltung|kasse|versicherung|agentur|jobcenter|polizei|"
                       r"kammer|register|ministerium|bundes|landes|stadt|gemeinde|landkreis|kreis|freistaat|"
                       r"finanz|zoll|\bihk\b|\bhwk\b|rentenversicherung|staatsanwalt|bürgerbüro", re.I)


_GUV = re.compile(r"gewinn\s*-?\s*und\s*-?\s*verlust|\bguv\b|einnahmen-?überschuss|\beür\b", re.I)
_ZEITRAUM_KOPF = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\s*(?:-|–|bis)\s*(\d{1,2})\.(\d{1,2})\.(\d{4})")


# Anwalt schreibt in einer Behördensache (Jobcenter, Gericht, Amt): Behördenschreiben bleibt zulässig.
_BEHOERDE_KONTEXT = re.compile(r"jobcenter|gericht|landratsamt|jugendamt|sozialamt|ausländerbehörde|agentur für arbeit|"
                               r"finanzamt|rentenversicherung|widerspruch|bescheid", re.I)


_ABRECHNUNGSMONAT = re.compile(r"abrechnung(?:smonat|szeitraum)?\s*(?:für|:)?\s*(\d{1,2})[./](\d{4})(?!\d)", re.I)
_MONATE = {m: i for i, m in enumerate(("januar", "februar", "märz", "april", "mai", "juni", "juli", "august", "september",
                                        "oktober", "november", "dezember"), 1)}
_ABRECHNUNGSMONAT_TXT = re.compile(r"(?:abrechnung|bezüge|gehalt|lohn|entgelt)[^\n]{0,25}?(januar|februar|märz|april|mai|"
                                   r"juni|juli|august|september|oktober|november|dezember)\s+(\d{4})", re.I)


# Webhosting und Online-Dienste sind nicht steuerrelevant.
_ONLINE_DIENST = re.compile(r"webhosting|hosting|webspace|domain|\bserver\b|cloud-speicher|online-dienst|"
                            r"streaming|app store|google play|software-abo|lizenz", re.I)


_PRAXIS_ZEILE = re.compile(r"^[^\n]{0,20}((zahn)?arztpraxis|praxis für|gemeinschaftspraxis|kieferorthopädische praxis|"
                           r"(zahn)?ärztin|zahnarzt|dr\. ?med\.?( dent\.)?)[^\n]{0,60}", re.I | re.M)


_ARBEITGEBER_ZEILE = re.compile(r"(?im)^[ \t]*(?:arbeitgeber|firma|betrieb)[ \t]*:[ \t]*([^\n,]{3,70})")
_NEBENROLLE = re.compile(r"bezugsberecht|bezugsrecht|ehepartner|ehefrau|ehemann|lebenspartner|notfallkontakt|im notfall|vollmacht|bevollmächtig|begünstigt|"
                         r"weitere[rn]? fahrer|zusatzfahrer|mitversichert|begleitperson|begleitung|kontaktperson|"
                         r"ansprechpartner", re.I)
# Steuerrelevant sind nur bestimmte Rechnungen (Arzt, Kfz-Beitrag ...). Handwerker-
# leistungen im Haushalt (§ 35a) bleiben zulässig; Werkstatt-, Fahrrad-, Kauf-Rechnungen nicht.
_HAUSHALTSNAH = re.compile(r"35a|haushaltsnah|handwerkerleistung|arbeitskosten|lohnanteil|lohnkosten.{0,20}(netto|brutto)",
                           re.I)
JOINT_DOC_TYPES = {"Kreditvertrag", "Darlehensvertrag", "Vertrag", "Kontoauszug", "Depot", "Versicherungsvertrag",
                   "Kreditkartenabrechnung"}
_GEMEINSAM = re.compile(r"darlehensnehmer|kreditnehmer|gemeinschaftskonto|gemeinschaftsdepot|"
                        r"mitantragsteller|eheleute|gesamtschuldner")


def _namen_nah(low: str, names: list[str], same_sentence: bool = False) -> list[str]:
    """Erwachsene, deren Vornamen nah bei dem eines anderen Erwachsenen stehen."""
    gap = r"[^.\n]{0,90}" if same_sentence else r"[\s\S]{0,90}"
    out: list[str] = []
    for a in names:
        for b in names:
            if a != b and re.search(r"\b" + re.escape(a.lower()) + r"\b" + gap + r"\b" + re.escape(b.lower()) + r"\b", low):
                out += [a, b]
    return [n for n in names if n in out]


def _ist_gemeinsam(low: str) -> bool:
    """Gemeinsamer Vertrag/Konto: starkes Wort (Darlehensnehmer, Eheleute …) oder zwei Erwachsene
    in einem Satz. „Kontoinhaber“ allein reicht nicht (Einzelkonto mit Vollmacht)."""
    return bool(_GEMEINSAM.search(low)) or bool(_namen_nah(low, household.adults(), same_sentence=True))


_GENERISCH = re.compile(r"^(fach)?ärzt(in)?\b|^facharzt|^zahnärzt|^(praxis|arztpraxis|zahnarztpraxis)$|"
                        r"^(krankenkasse|apotheke|kostenträger|vermieter(in)?|arbeitgeber|empfänger)$|"
                        r"^tätigkeitsschwerpunkt|^hausärztlich|^allgemeinmedizin|versorgung$|^schwerpunkt|^(kfz|meister|fach)[-\w]*(betrieb|werkstatt)|"
                        r"^meisterwerkstatt|^(kfz-?)?reparatur|\s[·|•]\s|"
                        r"^(herrn?|frau|familie)\b", re.I)
_KASSE = re.compile(r"\b(aok|bkk|ikk|kk|hek|barmer|dak|techniker|knappschaft|krankenkasse|ersatzkasse|"
                    r"hkk|kkh|mobil oil|viactiv|audi bkk|sbk)\b", re.I)


def _absender_generisch(name: str, doc_type: str | None) -> bool:
    """Fachzeile statt Name („Facharzt für …“, „Kfz-Meisterbetrieb“), Empfänger statt Absender, oder eine
    Krankenkasse, die auf Rezept/Befund nur Kostenträger und auf Lohnunterlagen nur Einzugsstelle ist."""
    n = name.strip()
    if _GENERISCH.search(n) or household.mentions_surname(n):
        return True
    return doc_type in (MEDICAL_DOC_TYPES | EMPLOYER_DOC_TYPES) and bool(_KASSE.search(n))


def _praxis_aus_text(full: str) -> str | None:
    """Praxisname aus dem Text, wenn eine Abrechnungsstelle als Absender verworfen wurde."""
    for m in _PRAXIS_ZEILE.finditer(full[:3000]):
        line = " ".join(m.group(0).split()).strip(" ,;:-")
        if line and not re.search(r"abrechnung|faktura|factoring|verrechnung", line, re.I) and len(line) <= 70:
            return line
    return None


def type_rules(doc_type: str, full: str) -> tuple[str, list[str]]:
    """Deterministische Korrekturen am Typ, jeweils mit Kennzeichen in issues."""
    head = full[:1500].lower()
    if (doc_type == "Rentenauskunft" and "rentenauskunft_beleg" not in RULES_OFF
            and not re.search(r"renteninformation|rentenauskunft|versicherungsverlauf|rentenanwartschaft|"
                              r"rentenbescheid|regelaltersrente|säule|altersvorsorge-?information|"
                              r"standmitteilung|jährliche information|ihre spätere rente", head)):
        # Rentenauskunft nur mit Beleg im Kopf; sonst ein gewöhnliches Behördenschreiben.
        return "Behoerdenschreiben", ["rentenauskunft_ohne_beleg"]
    if "absenderart" not in RULES_OFF and doc_type in ("Behoerdenschreiben", "Bescheid"):
        # Absender-Art im Briefkopf schlägt das Modell (Prompt-Regel griff bei mistral-small nicht).
        if re.search(r"rechtsanw|anwaltskanzlei|\bkanzlei\b|notar", head[:600]) and not _BEHOERDE_KONTEXT.search(head):
            return "Persoenliches", ["keine_behoerde_anwalt"]
        if re.search(r"kirchgemeinde|kirchengemeinde|pfarramt|pfarrei|\bkirche\b", head):
            return "Sonstiges", ["keine_behoerde_kirche"]
        if (re.search(r"handelsregister|\bhrb\b|geschäftsführer", full[:3000], re.I)
                and re.search(r"elternzeit|arbeitsvertrag|gehalt|urlaub|arbeitszeit|beschäftigung", head)):
            return "Persoenliches", ["keine_behoerde_firma"]
        if (re.search(r"personalabteilung|arbeitsverhältnis|beschäftigungsverhältnis|ihr arbeitgeber", head)
                and not re.search(r"dienstanweisung|richtlinie", head)):
            return "Persoenliches", ["keine_behoerde_arbeitgeber"]
    if "titelwort" not in RULES_OFF:
        gesundheit = ("Befund", "Arztbrief", "Rezept", "Krankenkasse")
        if (re.search(r"\bmuster \d{1,2}\b|kostenträgerkennung", full, re.I) and re.search(r"vertragsarzt|\bebm\b", full, re.I)
                and doc_type not in gesundheit):
            return "Rezept", ["typ_aus_kassenformular"]
        if (re.search(r"fragebogen|selbstauskunft", head) and re.search(r"patient", head)
                and re.search(r"vorsorge|rehabilitation|\breha\b|klinik|kur\b", head) and doc_type not in gesundheit):
            return "Arztbrief", ["typ_aus_titel_patientenfragebogen"]
        if doc_type == "Befund" and re.search(r"(sehr geehrte|liebe)[^\n]{0,20}kolleg", head) and re.search(
                r"wir berichten|berichten (wir )?(ihnen )?über", head):
            return "Arztbrief", ["typ_aus_kollegenbrief"]
        if (doc_type == "Behoerdenschreiben" and re.search(r"antrag auf", head[:300])
                and re.search(r"rentenversicherung|sozialversicherung|\bsgb (iv|v|vi)\b", head[:600])):
            return "Sozialversicherung", ["typ_aus_titel_sv_antrag"]
    if "titelwort" not in RULES_OFF:
        if re.search(r"urkunde", head[:500]) and doc_type in ("Schulungsunterlagen", "Sonstiges"):
            return "Persoenliches", ["typ_aus_titel_urkunde"]
        if (re.search(r"anamnese|gesundheitsfragebogen|aufnahmebogen|patientenfragebogen|gesundheitsfragen", head)
                and doc_type in ("Befund", "Persoenliches", "Sonstiges")):
            return "Arztbrief", ["typ_aus_titel_gesundheitsbogen"]
        if doc_type == "Steuerbescheid" and not re.search(r"bescheid", full[:6000], re.I):
            return ("Steuererklaerung" if re.search(r"erklärung", full[:6000], re.I) else "Behoerdenschreiben",
                    ["steuerbescheid_ohne_bescheid"])
    if ("bescheid" not in RULES_OFF and doc_type == "Bescheid" and not _RECHTSBEHELF.search(full)
            and not _BESCHEID_IMMER.search(full)):
        return "Behoerdenschreiben", ["bescheid_ohne_rechtsbehelf"]
    if "beendigung" not in RULES_OFF and doc_type in _VERTRAG_TYPES and _BEENDIGUNG.search(full[:1200]):
        return "Kuendigungsbestaetigung", ["typ_aus_beendigung"]
    if "arztrechnung" not in RULES_OFF and doc_type == "Rechnung" and _MEDIZIN.search(head) and _KOSTENPLAN.search(head):
        # Kostenplan/Behandlungsvertrag einer Praxis: Gesundheit, aber keine Rechnung (nicht steuerrelevant).
        return "Befund", ["arzt_kostenplan_zu_gesundheit"]
    if ("arztrechnung" not in RULES_OFF and doc_type == "Rechnung" and _MEDIZIN.search(head)
            and not _KOSTENPLAN.search(head)):
        # Regel: Rechnungen von Arzt, Zahnarzt, Physio bleiben unter Gesundheit.
        return "Befund", ["arztrechnung_zu_gesundheit"]
    if ("titelwort" not in RULES_OFF and doc_type in ("Persoenliches", "Sonstiges")
            and re.search(r"einverständnis|einwilligung|aufklärung", head)
            and re.search(r"behandlung|eingriff|narkose|impfung|untersuchung|patient", head)):
        return "Arztbrief", ["typ_aus_titel_med_einwilligung"]
    if ("titelwort" not in RULES_OFF and doc_type in ("Persoenliches", "Sonstiges", "Schulungsunterlagen")
            and re.search(r"ärztliche verordnung|heilmittelverordnung|verordnung (von|für) (krankengymnastik|physio|ergo|logo)", head)):
        return "Rezept", ["typ_aus_titel_verordnung"]
    if ("beitrag" not in RULES_OFF and doc_type in ("Rechnung", "Mahnung") and _BEITRAG.search(full[:6000])
            and _VERSICHERER.search(head[:600]) and not re.search(r"\bbank\b|sparkasse|volksbank", head[:600])):
        # Beitragsrechnungen gehören zum Versicherer (Verträge), nicht zu Rechnungen.
        return "Versicherungsnachtrag", ["beitragsrechnung_zum_vertrag"]
    return doc_type, []

# Bei Auszügen zählen Personen nur aus Kopf und Anschrift, nicht aus Buchungszeilen.
HEADER_ONLY_TYPES = {"Kontoauszug", "Kreditkartenabrechnung", "Depot", "Wertpapier"}
HEADER_CHARS = 1500
_BOOKINGS_START = re.compile(r"buchungstag|buchungsdatum|alter (konto)?stand|alter saldo|saldo alt|kontostand alt|"
                             r"valuta|verwendungszweck|umsätze|buchungstext", re.I)


# 4. Stelle der Bankleitzahl = Institutsgruppe (Bundesbank-Systematik).
_BLZ_GROUP = {"4": "commerzbank", "8": "commerzbank", "7": "deutsche bank", "5": "sparkasse"}
_IBAN_RE = re.compile(r"\bDE\d{2}\s?(\d{4})\s?(\d{4})")


def bank_from_header(header: str, known_in_text: list[str], chosen: str | None,
                     registry: list[str] | None = None) -> str | None:
    """Kontoführende Bank aus der IBAN im Kopf eines Auszugs, falls das Modell eine andere
    Bank genommen hat (z. B. eine Filiale statt der Bank)."""
    m = _IBAN_RE.search(header)
    if not m:
        return None
    group = _BLZ_GROUP.get((m.group(1) + m.group(2))[3])
    if not group or (chosen and group in chosen.lower()):
        return None
    hits = [n for n in known_in_text if group in n.lower()]
    if len(hits) == 1:
        return hits[0]
    # Bankname steht oft erst im Kleingedruckten am Ende: eindeutiger Registereintrag genügt.
    reg = [n for n in (registry or []) if group in n.lower()]
    return reg[0] if not hits and len(reg) == 1 else None


_BOOKING_LINE = re.compile(r"\d{1,3}(?:\.\d{3})*,\d{2}|überweisung|gutschrift|lastschrift|dauerauftrag|"
                           r"verwendungszweck|kartenzahlung|einzahlung|auszahlung|\bsepa\b|\bref\b", re.I)


def statement_people_text(text: str) -> str:
    """Auszugstext ohne Buchungszeilen (Beträge, Überweisung, Verwendungszweck …): Namen dort
    sind Zahlungspartner oder Verwendungszwecke, keine Kontoinhaber."""
    return "\n".join(line for line in text[:6000].splitlines() if not _BOOKING_LINE.search(line))


def statement_header(text: str) -> str:
    """Kopf eines Auszugs bis zur ersten Buchungsüberschrift (höchstens HEADER_CHARS Zeichen)."""
    head = text[:HEADER_CHARS]
    m = _BOOKINGS_START.search(head)
    return head[:m.start()] if m and m.start() > 40 else head

def schema() -> dict:
    """Antwortschema der Klassifikation; die Personen kommen aus der Konfiguration."""
    persons = {"type": "array", "items": {"type": "string", "enum": list(PERSONEN)}} if PERSONEN \
        else {"type": "array", "items": {"type": "string"}, "maxItems": 0}
    return {
        "type": "object",
        "properties": {
            "begruendung": {"type": "string"},
            "dokumenttyp": {"type": "string", "enum": DOKUMENTTYPEN},
            "absender": {"type": "string"},
            "institution": {"type": "string"},
            "kurzname": {"type": "string"},
            "dokumentdatum": {"type": "string"},
            "periode": {"type": "string"},
            "personen": persons,
            "steuerrelevant": {"type": "boolean"},
            "konfidenz": {"type": "number"},
        },
        "required": ["begruendung", "dokumenttyp", "absender", "institution", "kurzname", "dokumentdatum",
                     "periode", "personen", "steuerrelevant", "konfidenz"],
    }


PICK_SCHEMA = {
    "type": "object",
    "properties": {"auswahl": {"type": "string"}},
    "required": ["auswahl"],
}

def person_schema() -> dict:
    return {
        "type": "object",
        "properties": {p: {"type": "boolean"} for p in PERSONEN},
        "required": list(PERSONEN),
    }


def system_prompt(extra_rules: str = "") -> str:
    tpl = resources.files("ablagebiber").joinpath("prompts/classification.txt").read_text(encoding="utf-8")
    type_list = "\n".join(f"- {t}: {TYPE_HINTS.get(t, '')}" for t in DOKUMENTTYPEN)
    text = tpl.replace("{household}", household.prompt_line()).replace("{type_list}", type_list).rstrip("\n") + "\n"
    if extra_rules.strip():
        text += "\nEigene Regeln des Haushalts (haben Vorrang):\n" + extra_rules.strip() + "\n"
    return text


def excerpt(page_texts: list[str], budget: int) -> str:
    """Seite 1 vollständig (bis Budget), dann Seite 2, dann Ende der letzten Seite."""
    pages = [" ".join(t.split()) for t in page_texts]
    if not pages:
        return ""
    out, used = [], 0
    for i, t in enumerate(pages):
        room = budget - used
        if room <= 200:
            break
        if i >= 2 and i != len(pages) - 1:
            continue
        chunk = t[:room] if i < 2 else t[-min(room, 1500):]
        out.append(f"[Seite {i + 1} von {len(pages)}]\n{chunk}")
        used += len(chunk)
    return "\n\n".join(out)


@dataclass
class Classification:
    doc_type: str
    folder: str
    institution: str | None
    institution_raw: str | None
    doc_date: date | None
    periode: str | None
    kurzname: str | None
    personen: list[str]
    steuer: bool
    confidence: float
    reason: str
    escalated: bool = False
    model: str = ""
    llm_seconds: float = 0.0
    issues: list[str] = field(default_factory=list)
    person_sources: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)
    type_suggested: str | None = None
    needs_review: bool = False  # unsicher: Finder-Tag „Prüfen“
    review_reasons: list[str] = field(default_factory=list)
    route: str = "lokal"  # lokal | cloud | lokal_ohne_cloud  # Typ des Modells vor einer evtl. Zurückstellung nach Sonstiges
    recognized: dict = field(default_factory=dict)  # Ergebnis vor einer gelernten Regel
    rule_id: int | None = None  # angewendete gelernte Regel


def parse_date(s: str | None) -> date | None:
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y-%m", "%d.%m.%y"):
        try:
            d = datetime.strptime(s.strip(), fmt).date()
            break
        except ValueError:
            d = None
    if d is None or d.year < 1950 or d > date(date.today().year + 1, 12, 31):
        return None
    return d


def sanity(data: dict, ex: Extraction) -> list[str]:
    issues = []
    if data.get("dokumenttyp") not in DOKUMENTTYPEN:
        issues.append("typ_ungueltig")
    d = parse_date(data.get("dokumentdatum"))
    if data.get("dokumentdatum") and d is None:
        issues.append("datum_unplausibel")
    if d and ex.dates and d not in ex.dates:
        issues.append("datum_nicht_im_text")
    inst = (data.get("institution") or "").strip()
    if inst and inst.split(" ")[0] in PERSONEN and household.mentions_surname(inst):
        issues.append("absender_ist_familie")
    if ex.type_hints and data.get("dokumenttyp") not in ex.type_hints and data.get("dokumenttyp") != "Sonstiges":
        issues.append("typ_weicht_von_schluesselwoertern_ab")
    return issues


def raw_confidence(value) -> float:
    """Konfidenz des Modells als 0..1. Fehlt sie (None) oder ist sie unlesbar: 0,5. Eine 0 bleibt 0."""
    if value is None or isinstance(value, bool):
        return 0.5
    try:
        c = float(value)
    except (TypeError, ValueError):
        return 0.5
    if c != c:  # NaN
        return 0.5
    return max(0.0, min(1.0, c if c <= 1 else c / 100))


def adjusted_confidence(data: dict, ex: Extraction, issues: list[str]) -> float:
    c = raw_confidence(data.get("konfidenz"))
    if data.get("dokumenttyp") in ex.type_hints[:2]:
        c = min(1.0, c + 0.05)
    if "typ_weicht_von_schluesselwoertern_ab" in issues:
        c = min(c, 0.75)
    if "typ_ungueltig" in issues or "absender_ist_familie" in issues:
        c = min(c, 0.4)
    if data.get("dokumenttyp") == "Sonstiges":
        c = min(c, 0.5)
    return c


# Quellen, die als eine gezählt werden (gleiches Modell, gleicher Text).
_SOURCE_GROUP = {"llm_eskalation": "llm"}


SERVICE_PROVIDERS = ("datev",)
# Meldestellen, die bei Arbeitgeber-Dokumenten nur erwähnt werden.
EMPLOYER_DOC_TYPES = {"Lohnschein", "Lohnsteuerbescheinigung", "Gehaltsaenderung", "Arbeitsvertrag", "Arbeitszeugnis"}
EMPLOYER_NOT_SENDER = ("minijob", "knappschaft-bahn-see", "bank", "sparkasse", "lohnbüro", "lohnservice", "payroll",
                       "lohnabrechnungs", "lohn- und gehalts", "steuerbüro", "steuerberat", "kanzlei")
# Abrechnungsstellen, die für Praxen abrechnen (PVS, ZAB, Factoring): fachlicher Absender ist die Praxis.
MEDICAL_DOC_TYPES = {"Befund", "Arztbrief", "Rezept"}
MEDICAL_NOT_SENDER = ("verrechnungsstelle", "abrechnungsgesellschaft", "abrechnungsstelle", "abrechnungszentrum",
                      "factoring", "dentalabrechnung", "zahnärztliche abrechnung", "pvs ", "zab ", "dzr")


def _is_service_provider(name: str, doc_type: str | None = None) -> bool:
    n = name.lower()
    if any(re.search(r"\b" + p + r"\b", n) for p in SERVICE_PROVIDERS):
        return True
    if doc_type in MEDICAL_DOC_TYPES and "abrechnungsstelle" not in RULES_OFF and (
            any(p in n + " " for p in MEDICAL_NOT_SENDER) or re.search(r"abrechnung|faktura|factoring", n)):
        return True
    return doc_type in EMPLOYER_DOC_TYPES and "minijob" not in RULES_OFF and any(p in n for p in EMPLOYER_NOT_SENDER)


def _first_name_in(person: str, low_text: str) -> bool:
    if re.search(r"\b" + re.escape(person.lower()) + r"\b", low_text):
        return True
    return bool(re.search(r"\b" + re.escape(person[0].lower()) + r"\.\s*(" + household.surname_pattern() + r")\b", low_text))


def _n_sources(votes: set[str]) -> int:
    return len({_SOURCE_GROUP.get(v, v) for v in votes})


class Classifier:
    """Ordnet den Seitentext eines Dokuments ein. Schreibt nichts, liefert eine ``Classification``."""

    def __init__(self, llm: LLM, institutions: Institutions, threshold: float = 0.85,
                 person_min_sources: int = 2, escalation_model: str | None = None,
                 review_model: str | None = None, fallback_threshold: float = 0.6,
                 cloud_model: str | None = None, local_sure: float = 0.9, check_model: str | None = None,
                 votes: int = 1, vision: bool = False, extra_rules: str = "", send_images: bool = True,
                 tax_tag: bool = True):
        self.llm = llm
        # Unter threshold wird eskaliert bzw. geprüft. Nach Sonstiges zurückgestellt wird nur, wenn
        # die Konfidenz danach unter fallback_threshold liegt oder sich die beiden Durchläufe
        # beim Typ widersprechen und die Konfidenz unter threshold bleibt.
        self.fallback_threshold = fallback_threshold
        # Kaskade: Das Ergebnis des ersten Modells gilt nur, wenn es nach harten Kriterien sicher ist,
        # sonst entscheidet das zweite (cloud_model).
        self.cloud_model = cloud_model or None
        self.local_sure = local_sure
        self.learned = None  # documents.Documents: im Panel gelernte Regeln
        self.memory = FilingMemory()  # wird vom Worker aus dem Bestand gefüllt
        self.inst = institutions
        self.threshold = threshold
        self.person_min_sources = person_min_sources
        self.escalation_model = escalation_model or None
        # Zweites, unabhängiges Modell als Prüfer (Vier-Augen-Prinzip). Leer = aus.
        self.review_model = review_model or None
        # Prüfer ohne Mitspracherecht: ändert nichts, setzt bei Widerspruch nur „Prüfen“.
        self.check_model = check_model or None
        # Mehrheitsentscheid aus mehreren Durchläufen desselben Modells. Uneinigkeit setzt „Prüfen“.
        self.votes = max(1, int(votes))
        self.vision = vision
        # False: nie Seitenbilder an das Modell schicken (Datenschutz oder Modell ohne Bildeingabe).
        self.send_images = send_images
        self.tax_tag = tax_tag
        self.system = system_prompt(extra_rules)

    def _user_prompt(self, text: str, ex: Extraction, known: list[str], hint: dict | None = None) -> str:
        parts = ["Vorauswertung (automatisch, kann unvollständig sein):", ex.as_prompt()]
        if known:
            parts.append("Bekannte Institutionen, die im Text vorkommen: " + "; ".join(known))
        if hint:
            parts.append(
                "Ein erster Durchgang schlug vor: "
                f"Typ={hint.get('dokumenttyp')}, Absender={hint.get('institution')}, "
                f"Datum={hint.get('dokumentdatum')} (Konfidenz {hint.get('konfidenz')}). "
                "Prüfe diesen Vorschlag kritisch anhand des vollständigeren Texts und korrigiere ihn, falls nötig.")
        parts.append("Dokumenttext:\n\"\"\"\n" + text + "\n\"\"\"")
        return "\n\n".join(parts)

    def _merge(self, a: dict, b: dict, ex: Extraction) -> dict:
        """Zwei Gutachten mit gleichem Typ zusammenführen: pro Feld das plausiblere."""
        out = dict(a)
        da, db = parse_date(a.get("dokumentdatum")), parse_date(b.get("dokumentdatum"))
        if da != db:
            # Datum, das im Text steht (bevorzugt beschriftet), gewinnt
            for d, src in ((db, b), (da, a)):
                if d and (d == ex.labeled_date):
                    out["dokumentdatum"] = src.get("dokumentdatum")
                    break
            else:
                if not da or (ex.dates and da not in ex.dates and db in ex.dates):
                    out["dokumentdatum"] = b.get("dokumentdatum")
        ia, ib = a.get("institution") or "", b.get("institution") or ""
        if ia != ib and ib and self.inst.match(ib).name and not self.inst.match(ia).name:
            out["institution"] = ib
        if not (a.get("periode") or "").strip():
            out["periode"] = b.get("periode", "")
        out["steuerrelevant"] = bool(a.get("steuerrelevant")) and bool(b.get("steuerrelevant"))
        return out

    async def _review(self, page_texts, ex, known, r1) -> tuple[dict, float, float, str, bool, dict]:
        """Prüfer-Modell klassifiziert unabhängig; bei Uneinigkeit entscheidet es mit beiden Vorschlägen."""
        first = r1.data
        r2 = await self.llm.chat_json(self.system, self._user_prompt(excerpt(page_texts, 5000), ex, known),
                                      schema(), model=self.review_model)
        seconds = r2.seconds
        second = r2.data
        c1 = adjusted_confidence(first, ex, sanity(first, ex))
        c2 = adjusted_confidence(second, ex, sanity(second, ex))
        if first.get("dokumenttyp") == second.get("dokumenttyp"):
            data = self._merge(first, second, ex)
            conf = min(1.0, max(c1, c2) + 0.1)
            return data, conf, seconds, f"{r1.model}+{r2.model}", False, second
        hint = (f"Zwei Gutachter sind uneinig. Gutachter A: Typ={first.get('dokumenttyp')}, "
                f"Absender={first.get('institution')}, Datum={first.get('dokumentdatum')}, "
                f"Begründung: {first.get('begruendung')}. Gutachter B: Typ={second.get('dokumenttyp')}, "
                f"Absender={second.get('institution')}, Datum={second.get('dokumentdatum')}, "
                f"Begründung: {second.get('begruendung')}. Entscheide anhand des vollständigeren Texts, "
                "welcher Typ zutrifft (oder ein dritter), und fülle alle Felder neu.")
        r3 = await self.llm.chat_json(
            self.system, self._user_prompt(excerpt(page_texts, 10000), ex, known) + "\n\n" + hint, schema(),
            model=self.review_model)
        seconds += r3.seconds
        data = r3.data
        conf = adjusted_confidence(data, ex, sanity(data, ex))
        if data.get("dokumenttyp") in (first.get("dokumenttyp"), second.get("dokumenttyp")):
            conf = min(1.0, conf + 0.05)
        return data, conf, seconds, f"{r1.model}+{r2.model}", True, second

    async def classify(self, page_texts: list[str], page_sizes: list | None = None,
                       pdf: bytes | None = None) -> Classification:
        """Einstieg: ``_classify`` auf dem Text, danach Nachbesserungen und Bildrückfälle.

        ``pdf`` wird nur für Bildrückfälle gebraucht; ohne PDF bleibt es beim Text."""
        page_texts = [repair_ocr(t) for t in page_texts]
        if looks_like_non_document("\n".join(page_texts), page_sizes):
            return Classification(
                doc_type="Sonstiges", folder=folder_for("Sonstiges"), institution=None, institution_raw=None,
                doc_date=None, periode=None, kurzname=None, personen=[], steuer=False, confidence=0.0,
                reason="Kein Dokument erkennbar (winzige Seite oder kaum Text)", model="regel",
                issues=["kein_dokument"], needs_review=True, review_reasons=["kein_dokument"])
        images = await self._page_images(page_texts, pdf)
        c = await self._classify(page_texts, images)
        if not self.send_images:
            pdf = None
        if images:
            c.issues = [*c.issues, "mit_seitenbild"]
        if not c.personen and c.doc_type != "Sonstiges":
            await self._personen_fallback(page_texts, pdf, c)
        self._personen_gemeinsam("\n".join(page_texts), c)
        self._personen_nebenrolle("\n".join(page_texts), c)
        if c.doc_type != "Sonstiges" and (not c.institution or _absender_generisch(c.institution, c.doc_type)):
            await self._absender_fallback(pdf, c)
            if (c.doc_type in EMPLOYER_DOC_TYPES and c.institution
                    and (_absender_generisch(c.institution, c.doc_type) or _is_service_provider(c.institution, c.doc_type))):
                am = _ARBEITGEBER_ZEILE.search("\n".join(page_texts)[:3000])
                if am:
                    c.institution_raw, c.institution = c.institution, " ".join(am.group(1).split()).strip(" ,;:-")
                    c.issues = [*c.issues, "absender_arbeitgeberzeile"]
        if (c.doc_date is None or "datum_ungestuetzt" in c.issues) and c.doc_type != "Sonstiges":
            ex_f = extract("\n".join(page_texts))
            # „Ihr Antrag vom …“ ist ein Bezugsdatum: im Bild nicht erneut als Ausstellungsdatum nehmen.
            # Bildkandidaten, die im Text unbeschriftet oder als „… vom“ stehen, sind keine Ausstellungsdaten.
            stark = {ex_f.ortsdatum} | (set() if ex_f.label_vom else {ex_f.labeled_date})
            await self._datum_fallback(pdf, c, ex_f.bad_dates | ex_f.vom_dates | (set(ex_f.dates) - stark))
            if (c.doc_type == "Lohnschein" and c.doc_date and c.doc_date.day == 1
                    and "lohn_monatsende" not in RULES_OFF):
                # Monatsende-Regel auch für das Bilddatum.
                d = c.doc_date
                c.doc_date = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if self.check_model:
            await self._check(page_texts, c)
        if self.learned:
            self.learned.apply(c, "\n".join(page_texts))
        return c

    async def _check(self, page_texts: list[str], c: Classification) -> None:
        full = "\n".join(page_texts)
        ex = extract(full)
        try:
            r = await self.llm.chat_json(self.system, self._user_prompt(excerpt(page_texts, 5000), ex,
                                                                        self.inst.find_in_text(full)),
                                         schema(), model=self.check_model)
        except Exception:  # noqa: BLE001  Prüfer ausgefallen: Ergebnis bleibt, kein Zusatzgrund
            return
        o = r.data
        why = []
        o_type, _ = type_rules(o.get("dokumenttyp") if o.get("dokumenttyp") in DOKUMENTTYPEN else "Sonstiges", full)
        if folder_for(o_type) != c.folder:
            why.append("pruefer_ordner")
        low = full.lower()
        o_pers = sorted(p for p in PERSONEN if o.get("personen") and p in o["personen"] and _first_name_in(p, low))
        if o_pers != sorted(c.personen):
            why.append("pruefer_personen")
        od = parse_date(o.get("dokumentdatum"))
        if od and od in ex.dates and od != c.doc_date:
            why.append("pruefer_datum")
        oi = (o.get("institution") or "").strip()
        if oi and c.institution:
            m = self.inst.match(oi).name or oi
            if m != c.institution and fuzz.token_set_ratio(m.lower(), c.institution.lower()) < 85:
                why.append("pruefer_absender")
        if why:
            c.review_reasons = [*c.review_reasons, *why]
            c.needs_review = True
        c.model = f"{c.model}+check:{r.model}"

    async def _datum_fallback(self, pdf: bytes | None, c: Classification, bad: set | None = None) -> None:
        """Kein (belegtes) Datum im Text: Briefdatum am Seitenbild ablesen (Handschrift, Stempel, Rand).
        Das Modell nennt alle Daten mit ihrer Art; genommen wird nur ein Ausstellungs- oder Stempeldatum,
        nie eines, das im Text als Geburts-, Frist- oder Beginndatum steht."""
        if not pdf or "datum_bild" in RULES_OFF:
            return
        try:
            img = await asyncio.to_thread(render_page, pdf, 0, 1.5)
            img.thumbnail((1400, 1400))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=80)
            r = await self.llm.chat_json(
                "Du liest Dokumente. Kein Raten. Antworte nur mit JSON.",
                "Liste alle Daten auf dieser Seite, auch handschriftliche und Stempel, jeweils mit ihrer Art: "
                "ausstellung (Brief-, Rechnungs-, Ausstellungsdatum, auch „Ort, Datum“ oder Datum neben der "
                "Unterschrift), stempel (Datums- oder Eingangsstempel), geburt, frist (fällig, bis zum, Ablauf), "
                "zeitraum (Beginn, Ende, Leistungszeitraum, seit), sonstig. Format JJJJ-MM-TT.",
                {"type": "object", "properties": {"daten": {"type": "array", "items": {
                    "type": "object", "properties": {"datum": {"type": "string"}, "art": {"type": "string"}},
                    "required": ["datum", "art"]}}}, "required": ["daten"]},
                images=[buf.getvalue()])
        except Exception:  # noqa: BLE001
            return
        kandidaten = {"ausstellung": [], "stempel": []}
        for e in r.data.get("daten") or []:
            if not isinstance(e, dict):
                continue
            d = parse_date(e.get("datum"))
            art = str(e.get("art") or "").lower()
            if d and art in kandidaten and date(1990, 1, 1) <= d <= date.today() and d not in (bad or set()):
                kandidaten[art].append(d)
        wahl = kandidaten["ausstellung"] or kandidaten["stempel"]
        if not wahl:
            return
        d = wahl[0]
        if d != c.doc_date:
            c.doc_date = d
            c.issues = [*c.issues, "datum_aus_bild"]
            c.review_reasons = [*c.review_reasons, "datum_aus_bild"]
            c.needs_review = True

    def _personen_gemeinsam(self, full: str, c: Classification) -> None:
        """Gemeinsame Verträge und Konten: beide Darlehensnehmer bzw. Kontoinhaber."""
        if "personen_gemeinsam" in RULES_OFF or c.doc_type not in JOINT_DOC_TYPES:
            return
        head = full[:3000].lower()
        if not _ist_gemeinsam(head):
            return
        # Beide Namen nah beieinander (eine Zeile bzw. Nachbarzeilen), nicht irgendwo in Buchungstexten.
        both = _namen_nah(head[:2000], household.adults())
        if both and not set(both) <= set(c.personen):
            c.personen = sorted(set(c.personen) | set(both), key=PERSONEN.index)
            c.issues = [*c.issues, "personen_gemeinsam"]

    def _personen_nebenrolle(self, full: str, c: Classification) -> None:
        """Partner nur als Bezugsberechtigte, Notfallkontakt, weitere Fahrerin o. ä. erwähnt: keine
        Person des Dokuments."""
        if "personen_nebenrolle" in RULES_OFF or len(c.personen) < 2:
            return
        adults = household.adults()
        if any(p not in adults for p in c.personen):
            return  # Familie mit Kindern (z. B. mitversicherte Personen): alle gleich behandeln
        low = full[:6000].lower()
        if _ist_gemeinsam(low[:3000]):
            return
        weg = []
        for p in c.personen:
            hits = [m.start() for m in re.finditer(r"\b" + re.escape(p.lower()) + r"\b", low)]
            if hits and all(_NEBENROLLE.search(low[max(0, h - 70):h]) for h in hits):
                weg.append(p)
        rest = [p for p in c.personen if p not in weg]
        if weg and rest:
            c.personen = rest
            c.issues = [*c.issues, "person_nur_nebenrolle"]

    async def _absender_fallback(self, pdf: bytes | None, c: Classification) -> None:
        """Absender fehlt oder ist nur eine Fachzeile („Facharzt für …“): am Seitenbild ablesen
        (Firmen-/Praxisstempel, Briefkopf)."""
        if not pdf or "absender_bild" in RULES_OFF:
            return
        try:
            img = await asyncio.to_thread(render_page, pdf, 0, 1.5)
            img.thumbnail((1400, 1400))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=80)
            r = await self.llm.chat_json(
                "Du liest Dokumente. Kein Raten. Antworte nur mit JSON.",
                "Wer hat dieses Dokument ausgestellt? Nenne den Namen der Firma, Praxis oder Behörde aus Briefkopf, "
                "Firmen- oder Praxisstempel (bei Ärzten den Praxis- oder Arztnamen, nicht die Fachrichtung). "
                + ("Nicht die Krankenkasse oder den Kostenträger, keine Apotheke (Abgabestempel), keine "
                   "Abrechnungsstelle. " if c.doc_type in MEDICAL_DOC_TYPES else "")
                + ("Kein Lohn-, Steuerbüro oder Kanzlei und keine Krankenkasse, sondern den Arbeitgeber. "
                   if c.doc_type in EMPLOYER_DOC_TYPES else "")
                + (f"Nicht Familie {household.family_name()}. " if household.family_name() else "Nicht der Empfänger. ")
                + "Leer, wenn nicht lesbar.",
                {"type": "object", "properties": {"absender": {"type": "string"}}, "required": ["absender"]},
                images=[buf.getvalue()])
        except Exception:  # noqa: BLE001
            return
        raw = " ".join(str(r.data.get("absender") or "").split()).strip(" ,;:-")
        if not raw or len(raw) > 80 or household.mentions_surname(raw) \
                or (c.doc_type in MEDICAL_DOC_TYPES and re.search(r"apothek", raw, re.I)) or _absender_generisch(raw, c.doc_type) \
                or _is_service_provider(raw, c.doc_type):
            return
        m = self.inst.match(raw)
        c.institution_raw = c.institution_raw or c.institution or raw
        c.institution = m.name or raw
        c.issues = [*c.issues, "absender_aus_bild"]
        c.review_reasons = [*c.review_reasons, "absender_aus_bild"]
        c.needs_review = True

    async def _personen_fallback(self, page_texts: list[str], pdf: bytes | None, c: Classification) -> None:
        """Keine Person gefunden, obwohl das Dokument an die Familie geht (Name nur in
        Anrede, Handschrift oder Bild)."""
        if "personen_fallback" in RULES_OFF or not PERSONEN:
            return
        full = "\n".join(page_texts)
        low = full.lower()
        family = household.family_name().lower()
        head = low[:2500]
        # „Sehr geehrter Herr Muster“ ohne Vornamen: die eine erwachsene Person mit dieser Anrede.
        found = []
        if family:
            fam = re.escape(family)
            herr, frau = household.by_salutation("herr"), household.by_salutation("frau")
            if herr and re.search(r"\b(herrn?|sehr geehrter herr)\s+" + fam + r"\b", head):
                found.append(herr)
            if frau and re.search(r"\b(frau|sehr geehrte frau)\s+(" + household.surname_pattern() + r")\b", head):
                found.append(frau)
        if found:
            c.personen = sorted(set(found), key=PERSONEN.index)
            c.issues = [*c.issues, "person_aus_anrede"]
            c.review_reasons = [*c.review_reasons, "person_aus_anrede"]
            c.needs_review = True
            return
        if not pdf or "personen_bild" in RULES_OFF:
            return
        try:
            img = await asyncio.to_thread(render_page, pdf, 0, 1.5)
            img.thumbnail((1400, 1400))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=80)
            r = await self.llm.chat_json(
                "Du prüfst Dokumente eines Haushalts. Kein Raten. Antworte nur mit JSON.",
                "Welche dieser Personen ist im Bild der ersten Seite als Empfänger, Patient, Versicherter, Kind oder "
                "Kontoinhaber ausdrücklich mit Vornamen genannt (auch handschriftlich)? " + ", ".join(PERSONEN)
                + ". Gemeint ist die Person, die das Dokument betrifft (bei Kita, Schule, Kinderarzt das Kind), "
                "nicht wer nur unterschreibt. Nur true, wenn der Vorname lesbar dasteht.", person_schema(),
                images=[buf.getvalue()])
        except Exception:  # noqa: BLE001
            return
        found = [p for p in PERSONEN if r.data.get(p) is True]
        if found and len(found) <= 2:
            c.personen = found
            c.issues = [*c.issues, "person_aus_bild"]
            c.review_reasons = [*c.review_reasons, "person_aus_bild"]
            c.needs_review = True

    async def _page_images(self, page_texts: list[str], pdf: bytes | None) -> list[bytes] | None:
        """Seitenbild mitschicken, wenn der Text allein nicht reicht (Namen und Daten
        stehen oft nur handschriftlich oder im Bild)."""
        if not pdf or not self.vision or not self.send_images or "seitenbild" in RULES_OFF:
            return None
        full = "\n".join(page_texts)
        ex = extract(full)
        hits, _strong = find_personen(full)
        if len(full.strip()) >= 500 and text_quality(full) >= 0.8 and ex.dates and (hits or not PERSONEN):
            return None
        try:
            img = await asyncio.to_thread(render_page, pdf, 0, 1.5)
            img.thumbnail((1400, 1400))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=80)
            return [buf.getvalue()]
        except Exception:  # noqa: BLE001
            return None

    async def _classify(self, page_texts: list[str], images: list[bytes] | None = None) -> Classification:
        """Erster Modellaufruf, bei Bedarf Eskalation (oder Mehrheit, Kaskade, Prüfer), dann ``_finish``."""
        page_texts = [t.replace("\r\n", "\n").replace("\r", "\n") for t in page_texts]
        full = "\n".join(page_texts)
        ex = extract(full)
        known = self.inst.find_in_text(full)
        r1 = await self.llm.chat_json(self.system, self._user_prompt(excerpt(page_texts, 5000), ex, known), schema(),
                                      images=images)
        if self.votes > 1 and not self.cloud_model and not self.review_model:
            return await self._vote(page_texts, full, ex, known, r1)
        if self.cloud_model:
            return await self._cascade(page_texts, full, ex, known, r1)
        if self.review_model:
            data, conf, sec2, model, escalated, second = await self._review(page_texts, ex, known, r1)
            issues = sanity(data, ex)
            agree = bool(second) and r1.data.get("dokumenttyp") == second.get("dokumenttyp")
            data = self._maybe_fallback(data, conf, agree)
            return await self._finish(full, ex, r1.data, second, True, data, conf, escalated, model,
                                      r1.seconds + sec2, issues)
        data, seconds, model = r1.data, r1.seconds, r1.model
        issues = sanity(data, ex)
        conf = adjusted_confidence(data, ex, issues)
        escalated = False
        first = data
        if conf < self.threshold or data.get("dokumenttyp") == "Sonstiges" or set(issues) & {
                "typ_ungueltig", "datum_unplausibel", "absender_ist_familie"}:
            escalated = True
            r2 = await self.llm.chat_json(
                self.system, self._user_prompt(excerpt(page_texts, 10000), ex, known, hint=first), schema(),
                model=self.escalation_model, images=images)
            seconds += r2.seconds
            model = r2.model
            data = r2.data
            issues = sanity(data, ex)
            conf = adjusted_confidence(data, ex, issues)
            if data.get("dokumenttyp") == first.get("dokumenttyp"):
                conf = min(1.0, max(conf, adjusted_confidence(first, ex, sanity(first, ex))) + 0.05)
            # Auch nach der Eskalation unsicher: nach Sonstiges, der Reprocess versucht es später erneut.
            data = self._maybe_fallback(data, conf, data.get("dokumenttyp") == first.get("dokumenttyp"))
        return await self._finish(full, ex, first, data if escalated else None, False, data, conf, escalated,
                                  model, seconds, issues)

    async def _vote(self, page_texts, full, ex, known, r1) -> Classification:
        user = self._user_prompt(excerpt(page_texts, 5000), ex, known)
        more = await asyncio.gather(*(self.llm.chat_json(self.system, user, schema(), seed=7 + i, temperature=0.4)
                                      for i in range(1, self.votes)), return_exceptions=True)
        runs = [r1, *[r for r in more if not isinstance(r, Exception)]]
        answers = [r.data for r in runs]

        def norm_type(a):
            t = a.get("dokumenttyp") if a.get("dokumenttyp") in DOKUMENTTYPEN else "Sonstiges"
            return type_rules(t, full)[0]

        types = [norm_type(a) for a in answers]
        best_type = max(set(types), key=lambda t: (types.count(t), -types.index(t)))
        pick = [a for a, t in zip(answers, types) if t == best_type]
        data = dict(pick[0])
        for key in ("dokumentdatum", "institution"):
            vals = [a.get(key) for a in pick if a.get(key)]
            if vals:
                data[key] = max(set(vals), key=lambda v: (vals.count(v), -vals.index(v)))
        sets = [tuple(sorted(a.get("personen") or [])) for a in answers]
        data["personen"] = list(max(set(sets), key=lambda v: (sets.count(v), -sets.index(v))))
        data["steuerrelevant"] = sum(bool(a.get("steuerrelevant")) for a in answers) * 2 > len(answers)
        issues = sanity(data, ex)
        conf = adjusted_confidence(data, ex, issues)
        dissent = next((a for a, t in zip(answers, types) if t != best_type), None)
        secs = sum(r.seconds for r in runs)
        c = await self._finish(full, ex, data, None, False, data, conf, False,
                               f"{r1.model}x{len(runs)}", secs, issues)
        if dissent is not None and "typ_uneinig" not in c.review_reasons:
            c.review_reasons = [*c.review_reasons, "typ_uneinig"]
            c.needs_review = True
        if len({tuple(sorted(x)) for x in sets}) > 1 and "personen_uneinig" not in c.review_reasons:
            c.review_reasons = [*c.review_reasons, "personen_uneinig"]
            c.needs_review = True
        return c

    def sure_reasons(self, data: dict, ex: Extraction, full: str) -> list[str]:
        """Gründe, warum das erste Ergebnis NICHT sicher genug ist (leer = sicher).

        Die Selbsteinschätzung des Modells allein sagt Fehler kaum voraus, deshalb
        müssen zusätzlich unabhängige Belege aus dem Text passen."""
        why = []
        typ = data.get("dokumenttyp")
        if typ == "Sonstiges" or typ not in DOKUMENTTYPEN:
            why.append("typ_unklar")
        if raw_confidence(data.get("konfidenz")) < self.local_sure:
            why.append("konfidenz")
        if sanity(data, ex):
            why.append("plausibilitaet")
        if typ not in ex.type_hints[:2]:
            why.append("keine_schluesselwoerter")
        inst = (data.get("institution") or data.get("absender") or "").strip()
        if not inst or not self.inst.exact(inst):
            why.append("absender_unbekannt")
        if not parse_date(data.get("dokumentdatum")):
            why.append("kein_datum")
        claimed = set(data.get("personen") or [])
        if claimed != set(ex.personen_strong) & set(PERSONEN):
            why.append("personen_unbelegt")
        return why

    async def _cascade(self, page_texts, full, ex, known, r1):
        local = r1.data
        why = self.sure_reasons(local, ex, full)
        if not why:
            issues = sanity(local, ex)
            conf = adjusted_confidence(local, ex, issues)
            res = await self._finish(full, ex, local, None, False, local, conf, False, r1.model, r1.seconds, issues)
            res.route = "lokal"
            return res
        try:
            r2 = await self.llm.chat_json(self.system, self._user_prompt(excerpt(page_texts, 10000), ex, known),
                                          schema(), model=self.cloud_model)
        except Exception as e:
            # Cloud nicht erreichbar: lokale Eskalation wie ohne Kaskade, Ergebnis wird markiert.
            log.warning("Cloud-Modell nicht erreichbar (%s), bleibe lokal", e)
            saved, self.cloud_model = self.cloud_model, None
            try:
                res = await self.classify(page_texts)
            finally:
                self.cloud_model = saved
            res.route = "lokal_ohne_cloud"
            res.needs_review = True
            return res
        data = self._merge_cloud(local, r2.data, ex)
        issues = sanity(data, ex)
        conf = adjusted_confidence(data, ex, issues)
        if data.get("dokumenttyp") == local.get("dokumenttyp"):
            conf = min(1.0, conf + 0.05)
        data = self._maybe_fallback(data, conf, True)  # die Cloud ist hier der Schiedsrichter
        res = await self._finish(full, ex, local, data, True, data, conf, True, r2.model,
                                 r1.seconds + r2.seconds, [*issues, *("lokal_" + w for w in why)])
        res.route = "cloud"
        return res

    def _merge_cloud(self, local: dict, cloud: dict, ex: Extraction) -> dict:
        """Das zweite Modell entscheidet den Typ, Felder mit Textbeleg bleiben beim ersten."""
        out = dict(cloud)
        # Steuer nur, wenn beide Modelle es sagen (Steuer-Typen setzt is_steuer ohnehin).
        out["steuerrelevant"] = bool(cloud.get("steuerrelevant")) and bool(local.get("steuerrelevant"))
        # Personen der Cloud nur, wenn der Vorname im Text vorkommt.
        out["personen"] = [p for p in (cloud.get("personen") or []) if p in ex.personen]
        # Absender: bekannter lokaler Absender schlägt unbekannten Cloud-Absender.
        li = (local.get("institution") or "").strip()
        ci = (cloud.get("institution") or "").strip()
        if li and self.inst.exact(li) and not self.inst.exact(ci):
            out["institution"], out["absender"] = li, local.get("absender") or li
        # Datum: das mit Textbeleg.
        ld, cd = parse_date(local.get("dokumentdatum")), parse_date(cloud.get("dokumentdatum"))
        if ld and ex.dates and ld in ex.dates and cd not in ex.dates:
            out["dokumentdatum"] = local.get("dokumentdatum")
        return out

    def _maybe_fallback(self, data: dict, conf: float, agree: bool) -> dict:
        typ = data.get("dokumenttyp")
        if typ == "Sonstiges" or typ not in DOKUMENTTYPEN:
            return data
        if conf < self.fallback_threshold or (not agree and conf < self.threshold):
            return dict(data, dokumenttyp="Sonstiges", _vorschlag=typ)
        return data

    async def _finish(self, full, ex, first, second, independent, data, conf, escalated, model, seconds, issues):
        """Aus der Modellantwort das Ergebnis bauen: Regeln für Typ, Datum, Personen, Absender,
        Steuer und die Gründe für „Prüfen“. Die Reihenfolge der Datumsregeln ist wichtig,
        spätere überschreiben frühere."""
        doc_type = data.get("dokumenttyp") if data.get("dokumenttyp") in DOKUMENTTYPEN else "Sonstiges"
        doc_type, more = type_rules(doc_type, full)
        issues = [*issues, *more]

        # Datum: LLM-Datum nur mit Textbeleg und nicht als Geburtsdatum/Formularstand; sonst das
        # beschriftete Briefdatum, sonst das erste unverdächtige Datum.
        d = parse_date(data.get("dokumentdatum"))
        if d and d in ex.bad_dates:
            issues = [*issues, "datum_ersetzt"]
            d = None
        elif d and d not in ex.dates:
            if (d.year, d.month) in ex.months and ex.labeled_date and "monat_beschriftet" not in RULES_OFF:
                # Beschriftetes Briefdatum schlägt ein Datum, das nur als Monat im Text steht.
                issues = [*issues, "datum_ersetzt"]
                d = None
            elif (d.year, d.month) in ex.months:
                # Nur Monat und Jahr im Text (z. B. Zeugnis „August 2016“): Modelldatum behalten,
                # aber als unsicher markieren.
                issues = [*issues, "datum_nur_monat"]
            elif not ex.dates:
                # Kein Datum im Text, also kein Beleg für das Modelldatum.
                issues = [*issues, "datum_ohne_beleg"]
                d = None
            else:
                issues = [*issues, "datum_ersetzt"]
                d = None
        if doc_type in ("Kontoauszug", "Kreditkartenabrechnung", "Depot"):
            # Auszüge: nie vor der letzten Buchung (Datum am Zeilenanfang). Daten aus Verwendungszwecken
            # (Erhebungszeitraum, Vertragslaufzeit, künftiger Einzug) zählen nicht.
            sd = statement_date(full[:HEADER_CHARS])
            last_booking = ex.last_booking_date()
            if sd:
                # „Kontoauszug vom …“ im Kopf gilt, auch wenn Buchungstexte spätere Daten nennen.
                if d != sd:
                    issues = [*issues, "datum_aus_auszugskopf"]
                d = sd
            elif last_booking and (d is None or d < last_booking):
                d = last_booking
        if (d and d in ex.period_dates and ex.labeled_date and ex.labeled_date not in ex.period_dates
                and doc_type not in ("Kontoauszug", "Kreditkartenabrechnung", "Depot", "Lohnschein")
                and "zeitraum_datum" not in RULES_OFF):
            # Datum aus einem Abrechnungszeitraum, obwohl ein beschriftetes Briefdatum dasteht.
            issues = [*issues, "datum_aus_zeitraum_ersetzt"]
            d = ex.labeled_date
        if (ex.ortsdatum and d != ex.ortsdatum and "ortsdatum" not in RULES_OFF
                and doc_type not in ("Kontoauszug", "Kreditkartenabrechnung", "Depot", "Lohnschein")):
            # „Musterstadt, 29.08.2013“ ist das Ausstellungsdatum, auch wenn das Modell ein anderes Textdatum wählt.
            issues = [*issues, "datum_aus_ortsdatum"]
            d = ex.ortsdatum
        if d is None and not ex.labeled_date and ex.latest_good_date() and "datum_bild_weich" not in RULES_OFF:
            # Nur ein unbeschriftetes Datum: am Seitenbild gegenprüfen (Stempel, Handschrift).
            issues = [*issues, "datum_ungestuetzt"]
        if (d is None or d == ex.labeled_date) and ex.label_vom and not ex.ortsdatum \
                and doc_type not in ("Kontoauszug", "Kreditkartenabrechnung", "Depot") and "datum_bild_weich" not in RULES_OFF:
            # Nur „… vom TT.MM.JJJJ“ beschriftet: oft ein Bezugsdatum, das echte Datum steht im Stempel/Handschrift.
            issues = [*issues, "datum_ungestuetzt"]
        d = d or ex.labeled_date or ex.latest_good_date()
        m = _ZEITRAUM_KOPF.search(full[:300])
        if m and "zeitraum_ende" not in RULES_OFF and _GUV.search(full[:300]):
            # Auswertungen über einen Zeitraum (GuV, EÜR): Dokumentdatum ist das Periodenende.
            try:
                end = date(int(m.group(6)), int(m.group(5)), int(m.group(4)))
                if end != d:
                    issues = [*issues, "datum_periodenende"]
                d = end
            except ValueError:
                pass
        am = _ABRECHNUNGSMONAT.search(full[:2000]) if doc_type == "Lohnschein" else None
        am_txt = _ABRECHNUNGSMONAT_TXT.search(full[:2000]) if doc_type == "Lohnschein" and not am else None
        if (am or am_txt) and "lohn_monatsende" not in RULES_OFF:
            # „Abrechnung 09.2022“ / „Bezüge für August 2022“: Dokumentdatum ist das Ende des Abrechnungsmonats.
            try:
                if am:
                    monat_erster = date(int(am.group(2)), int(am.group(1)), 1)
                else:
                    monat_erster = date(int(am_txt.group(2)), _MONATE[am_txt.group(1).lower()], 1)
                end = (monat_erster.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
                if d is None or (d.year, d.month) != (end.year, end.month) or d.day == 1:
                    if d != end:
                        issues = [*issues, "datum_abrechnungsmonat"]
                    d = end
            except ValueError:
                pass
        if doc_type == "Lohnschein" and d and d.day == 1 and "lohn_monatsende" not in RULES_OFF:
            # Lohnschein ohne Tagesdatum: Abrechnungsmonat, Dokumentdatum ist das Monatsende.
            d = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if d and d > date.today() + timedelta(days=7):
            # Datum in der Zukunft (Fälligkeit, Vertragsende) ist kein Dokumentdatum.
            issues = [*issues, "datum_zukunft"]
            d = None

        personen, sources = await self._personen(full, ex, first, second, independent, doc_type)
        institution, raw_inst = await self._institution(data, full)
        head_known = self.inst.find_in_text(full[:HEADER_CHARS], 3)
        if (institution and head_known and not self.inst.appears_in(institution, full)
                and not (raw_inst and self.inst.appears_in(raw_inst, full))):
            # Name steht so nirgends im Text (aus zwei Angaben zusammengesetzt):
            # der bekannte Absender aus dem Briefkopf gewinnt.
            issues = [*issues, "absender_aus_briefkopf"]
            raw_inst, institution = raw_inst or institution, head_known[0]
        in_text = self.inst.find_in_text(full, 10, max_chars=30000)
        if institution and _is_service_provider(institution, doc_type):
            # Dienstleister, die nur drucken oder abrechnen (DATEV bei Lohnscheinen), sind nicht der
            # fachliche Absender. Nächster bekannter Name im Text.
            other = [n for n in in_text if not _is_service_provider(n, doc_type)]
            if other:
                issues = [*issues, "absender_statt_dienstleister"]
                raw_inst, institution = raw_inst or institution, other[0]
            else:
                # Kein anderer bekannter Name: lieber ohne Absender (Prüfen) als den Dienstleister.
                alt_raw = (data.get("absender") or "").strip()
                issues = [*issues, "absender_statt_dienstleister"]
                raw_inst = raw_inst or institution
                institution = alt_raw if alt_raw and not _is_service_provider(alt_raw, doc_type) else None
                if institution is None and doc_type in MEDICAL_DOC_TYPES:
                    institution = _praxis_aus_text(full)
                if institution is None and doc_type in EMPLOYER_DOC_TYPES:
                    am = _ARBEITGEBER_ZEILE.search(full[:3000])
                    institution = " ".join(am.group(1).split()).strip(" ,;:-") if am else None
        alt = None
        if doc_type in ("Kontoauszug", "Depot"):
            alt = bank_from_header(statement_header(full), in_text, institution, self.inst.names())
            if alt:
                issues = [*issues, "bank_aus_iban"]
        alt = alt or self.memory.prefer(folder_for(doc_type), institution, in_text)
        if alt and _is_service_provider(alt, doc_type):
            alt = None  # Fehlablagen unter Abrechnungsdienstleistern zählen nicht als Gedächtnis
        if alt and "bank_aus_iban" not in issues:
            issues = [*issues, "absender_aus_ablage"]
        if alt:
            raw_inst = raw_inst or institution
            institution = alt
        periode = (data.get("periode") or "").strip() or None
        review = self.review_reasons(doc_type, first, second, issues, institution, d, periode)
        if institution and not self.inst.exact(institution):
            review.append("absender_unbekannt")
        if (doc_type in ("Behoerdenschreiben", "Bescheid") and "behoerde_beleg" not in RULES_OFF
                and not _BEHOERDE.search(full[:HEADER_CHARS])):
            review.append("behoerde_unbelegt")

        return Classification(
            doc_type=doc_type, folder=folder_for(doc_type), institution=institution,
            institution_raw=raw_inst, doc_date=d, periode=periode,
            kurzname=(data.get("kurzname") or "").strip() or None, personen=personen,
            steuer=self.tax_tag and is_steuer(doc_type, (data.get("steuerrelevant", False)
                                        and ("steuer" in RULES_OFF or doc_type not in NO_STEUER_TYPES)
                                        and ("steuer_rechnung" in RULES_OFF or doc_type not in ("Rechnung", "Quittung")
                                             or bool(_HAUSHALTSNAH.search(full[:4000]))
                                             or len(full.strip()) < 800 or bool(_MEDIZIN.search(full[:1500])))
                                        and not _ONLINE_DIENST.search(full[:2000]))
                             or steuer_from_text(doc_type, full) or "arztrechnung_zu_gesundheit" in issues),
            confidence=round(conf, 3),
            reason=data.get("begruendung", ""), escalated=escalated, model=model,
            llm_seconds=round(seconds, 2), issues=issues, person_sources=sources, raw=data,
            type_suggested=data.get("_vorschlag") or data.get("dokumenttyp"),
            needs_review=bool(review), review_reasons=review)

    def review_reasons(self, doc_type, first, second, issues, institution, d, periode) -> list[str]:
        """Harte Kriterien für das Tag „Prüfen“.

        Die Selbsteinschätzung des Modells sagt Fehler kaum voraus; deshalb nur prüfbare
        Widersprüche und Lücken."""
        why = []
        if doc_type == "Sonstiges":
            why.append("sonstiges")
        if second and first.get("dokumenttyp") != second.get("dokumenttyp"):
            why.append("typ_uneinig")
        if "typ_weicht_von_schluesselwoertern_ab" in issues and doc_type != "Sonstiges":
            why.append("typ_gegen_schluesselwoerter")
        if not institution:
            why.append("kein_absender")
        if d is None and not periode:
            why.append("kein_datum")
        elif {"datum_ersetzt", "datum_ohne_beleg", "datum_zukunft", "datum_nur_monat"} & set(issues):
            why.append("datum_unsicher")
        return why

    async def _personen(self, text: str, ex: Extraction, first: dict, second: dict | None,
                        independent: bool = False, doc_type: str | None = None):
        """Voller Name im Text setzt den Tag direkt, sonst Konsens
        aus Klassifikation und gezielter Prüffrage (>= person_min_sources Quellen).

        Erster Durchgang und Eskalation sind dasselbe Modell mit demselben Text und zählen
        deshalb zusammen als EINE Quelle. Die Prüffrage kommt immer, wenn eine vom LLM
        genannte Person keinen starken Treffer im Text hat."""
        votes: dict[str, set[str]] = {p: set() for p in PERSONEN}
        for p in first.get("personen") or []:
            if p in votes:
                votes[p].add("llm")
        if second:
            # Ein anderes Modell (Prüfer) ist eine unabhängige Quelle, die Eskalation desselben Modells nicht.
            label = "llm_pruefer" if independent else "llm_eskalation"
            for p in second.get("personen") or []:
                if p in votes:
                    votes[p].add(label)
        strong = set(ex.personen_strong)
        if doc_type in HEADER_ONLY_TYPES:
            # Auszüge: Namen in Buchungstexten (Verwendungszweck) sind keine Adressaten.
            # Es zählen nur Anschrift und Kopf der ersten Seite.
            text = statement_people_text(text)
            strong = set(find_personen(text)[1])
            for p in list(votes):
                if p not in strong and p.lower() not in text.lower():
                    votes[p] = set()
        for p in strong:
            votes[p].add("voller_name_im_text")
        unclear = [p for p, v in votes.items() if v and p not in strong and _n_sources(v) < self.person_min_sources]
        if unclear:
            former = "".join(f"Namensänderung: {p} hieß früher {p} {n}. "
                             for p, names in household.FRUEHERE_NAMEN.items() for n in names)
            q = ("Welche dieser Personen werden im Text erwähnt oder adressiert: "
                 + ", ".join(household.full_names()) + "? " + former
                 + "Achte auf Abkürzungen (Initiale + Nachname, „Herr/Frau Nachname“). Antworte je Person mit true "
                 "oder false; false, wenn die Person nicht im Text vorkommt.\n\n\"\"\"\n"
                 + " ".join(text.split())[:6000] + "\n\"\"\"")
            try:
                r = await self.llm.chat_json("Du prüfst Dokumente eines Haushalts. Kein Raten. Antworte nur mit JSON.",
                                             q, person_schema(), model=self.review_model)
                for p in unclear:
                    if r.data.get(p) is True:
                        votes[p].add("llm_pruefung")
            except Exception as e:  # Prüffrage ist optional
                log.warning("Personen-Prüfung fehlgeschlagen: %s", e)
        # Ohne Vornamen (oder Initiale + Nachname) im Text kein Personen-Tag.
        low = text.lower()
        chosen = [p for p in PERSONEN if p in strong or (
            _n_sources(votes[p]) >= self.person_min_sources and _first_name_in(p, low))]
        return sorted(chosen), {p: sorted(v) for p, v in votes.items() if v}

    async def _institution(self, data: dict, text: str) -> tuple[str | None, str | None]:
        raw = (data.get("institution") or data.get("absender") or "").strip() or None
        if not raw:
            known = self.inst.find_in_text(text, 1)
            return (known[0] if known else None), None
        m = self.inst.match(raw)
        if m.name:
            return m.name, raw
        if m.candidates:
            options = m.candidates[:3]
            q = (f"Der Absender eines Dokuments heißt „{raw}“ (voller Name: „{data.get('absender', '')}“). "
                 f"Ist das dieselbe Organisation wie einer dieser Einträge? {options}. "
                 "Antworte mit dem exakten Eintrag oder mit „neu“.")
            try:
                r = await self.llm.chat_json("Du ordnest Absender bekannten Institutionen zu. Antworte nur mit JSON.",
                                             q, {**PICK_SCHEMA, "properties": {"auswahl": {
                                                 "type": "string", "enum": options + ["neu"]}}},
                                             model=self.review_model or None)
                if r.data.get("auswahl") in options:
                    return r.data["auswahl"], raw
            except Exception as e:
                log.warning("Institutions-Auswahl fehlgeschlagen: %s", e)
        return raw, raw
