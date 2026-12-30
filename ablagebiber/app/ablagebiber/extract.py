"""Deterministische Vorauswertung des OCR-Texts.

Findet ohne LLM: Datumsangaben, Personen, IBAN, Beträge, Schlüsselwörter für
Dokumenttypen. Das Ergebnis geht als Hinweis in den Prompt und als unabhängige
Quelle in den Personen-Konsens.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from .household import FRUEHERE_NAMEN, PERSONEN, family_name

MONATE = {
    "januar": 1, "jan": 1, "februar": 2, "feb": 2, "märz": 3, "maerz": 3, "mär": 3, "mrz": 3,
    "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "oktober": 10, "okt": 10,
    "november": 11, "nov": 11, "dezember": 12, "dez": 12,
}

_DATE_NUM = re.compile(r"(?<!\d)(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4}|\d{2})(?!\d)")
_DATE_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DATE_TXT = re.compile(r"(?<!\d)(\d{1,2})\.?\s*(" + "|".join(sorted(MONATE, key=len, reverse=True)) + r")\.?\s*(\d{4})", re.I)
# Weitere Schreibweisen:
# 19/08/2025, 19-08-2025 (Tag zuerst) und 2025/08/19.
_DATE_SEP = re.compile(r"(?<![\d./-])(\d{1,2})[/-](\d{1,2})[/-](\d{4})(?![\d/-])")
_DATE_YMD_SLASH = re.compile(r"(?<!\d)(\d{4})/(\d{1,2})/(\d{1,2})(?!\d)")
# Monat + Jahr ohne Tag („August 2016“, „08/2016“, „08.2016“): stützt ein Modelldatum im selben Monat.
_MONTH_TXT = re.compile(r"\b(" + "|".join(sorted(MONATE, key=len, reverse=True)) + r")\.?\s*(\d{4})\b", re.I)
_MONTH_NUM = re.compile(r"(?<![\d./-])(\d{1,2})[./](\d{4})(?![\d./-])")
_IBAN = re.compile(r"\bDE\d{2}(?:\s?\d{4}){4}\s?\d{2}\b")
_AMOUNT = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})*,\d{2})\s?(?:€|EUR)|(?:€|EUR)\s?(\d{1,3}(?:\.\d{3})*,\d{2})")
_DATE_LABEL = re.compile(r"(datum|vom|ausgestellt|rechnungsdatum|bescheiddatum|erstellt am|den)\s*[:.,]?\s*$", re.I)
# Ortsdatum am Zeilenanfang: „Musterstadt, 29.08.2013“, „Bad Beispiel, den 21.08.2013“,
# „Ausgestellt in Musterstadt am 9. September 2019“.
_ORTSDATUM = re.compile(r"(?:(?:^|\n)[ \t]*[A-ZÄÖÜ][a-zäöüß]+(?:[-. ][A-ZÄÖÜ]?[a-zäöüß.]+){0,2},[ \t]*(?:den[ \t]*)?"
                        r"|[Aa]usgestellt in [A-ZÄÖÜ][\w.\- ]{1,30} am[ \t]*)\Z")
# Umgebungen, in denen ein Datum NICHT das Dokumentdatum ist:
# Geburtsdatum, Formularstand im Fuß, Ein-/Austritt, Gültigkeit, Zinsstichtag.
_DATE_BAD_CTX = re.compile(r"(g[eco]b\.|gebor[ce]n|geburt|rev\.|\brev\b|revision|\bstand\b|version|vordruck|formular|"
                           r"\beb\.\s*am|u?rts?\s*-?\s*datum|eintritt|austritt|gültig|basiszins|zinssatz|abgegeben|apotheke|seit dem|mitglied seit|"
                           r"beginn\b|\bab dem\b|bereitstellungszins|ablauf|fällig|\bbis zum\b|übergabe|eingetragen|erstzulassung|zulassung)[^\n]{0,45}\Z", re.I)
# Einzeln abschaltbare Regeln (Messung je Maßnahme); classifier.RULES_OFF ist dieselbe Menge.
RULES_OFF: set[str] = set()
_SPLIT_YEAR = re.compile(r"(?<![\d.])(\d{1,2}\.\d{1,2}\.)(19|20)\s{1,3}(\d{2})(?![\d,.])")
_SPLIT_DAY = re.compile(r"(?<![\d.])(\d)[ \t\xa0](\d\.\d{1,2}\.(?:19|20)\d{2})(?!\d)")


_PERIOD = re.compile(r"(\d{1,2}\.\d{1,2}\.\d{4})\s*(?:-|–|bis(?: zum)?)\s*(\d{1,2}\.\d{1,2}\.\d{4})")


def repair_ocr(text: str) -> str:
    """Von der Texterkennung getrennte Ziffern wieder zusammensetzen: „09.09.20 19“ → „09.09.2019“,
    „1 9.09.2019“ → „19.09.2019“."""
    if "ocr_ziffern" in RULES_OFF:
        return text
    text = _SPLIT_DAY.sub(r"\1\2", _SPLIT_YEAR.sub(r"\1\2\3", text))
    text = _DATE_CAND.sub(_fix_date, text)
    text = _NO_DOT_1.sub(lambda m: _join_if_date(m, m.group(2), m.group(3), m.group(4)), text)
    text = _NO_DOT_2.sub(lambda m: _join_if_date(m, m.group(2), m.group(3), m.group(4)), text)
    return _MONTH_YEAR_SPLIT.sub(lambda m: m.group(1) + " " + re.sub(r"\s", "", m.group(2)), text)


# Fehlender Punkt nach einer Beschriftung: „Datum: 09.092019“, „vom 0909.2019“.
_LBL = r"((?:datum|vom|den|am|ausgestellt|stand)\b[^\n\d]{0,15})"
_NO_DOT_1 = re.compile(_LBL + r"(\d{2})\.(\d{2})((?:19|20)\d{2})(?!\d)", re.I)
_NO_DOT_2 = re.compile(_LBL + r"(\d{2})(\d{2})\.((?:19|20)\d{2})(?!\d)", re.I)
_MONTH_YEAR_SPLIT = re.compile(r"\b(januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember)"
                               r"\s+((?:1|2)\s?\d\s?\d\s?\d)(?!\d)", re.I)


def _join_if_date(m: re.Match, d: str, mo: str, y: str) -> str:
    try:
        date(int(y), int(mo), int(d))
    except ValueError:
        return m.group(0)
    return f"{m.group(1)}{d}.{mo}.{y}"


# Datumsähnliche Folge mit OCR-Fehlern: einzelne Leerzeichen zwischen Ziffern, O/o statt 0, l/I statt 1.
_DATE_CAND = re.compile(r"(?<![\w.])([0-9OolI](?: ?[0-9OolI])?) ?\. ?([0-9OolI](?: ?[0-9OolI])?) ?\. ?"
                        r"((?:1 ?9|2 ?[0Oo])(?: ?[0-9OolI]){2})(?![\w])")
_OCR_DIGIT = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1"})


def _fix_date(m: re.Match) -> str:
    d, mo, y = (g.replace(" ", "").translate(_OCR_DIGIT) for g in m.groups())
    if not (d.isdigit() and mo.isdigit() and y.isdigit()):
        return m.group(0)
    try:
        date(int(y), int(mo), int(d))
    except ValueError:
        return m.group(0)
    return f"{d}.{mo}.{y}"


_STATEMENT_DATE = re.compile(r"(kontoauszug|auszug|kontoabschluss|rechnungsabschluss|abrechnung)[^\n]{0,40}?"
                             r"\b(vom|per|zum|am)\s*(\d{1,2})\.(\d{1,2})\.(\d{4})", re.I)


def statement_date(head: str) -> date | None:
    """Datum aus „Kontoauszug vom 09.09.2019“ im Kopf eines Auszugs."""
    if "auszug_vom" in RULES_OFF:
        return None
    for m in _STATEMENT_DATE.finditer(head):
        zeile = head[head.rfind("\n", 0, m.start()) + 1:m.start()]
        if len(zeile.strip()) > 15 or re.match(r"\s*\d{1,2}\.\d{1,2}\.", zeile):
            continue  # „Kreditkartenabrechnung vom …“ mitten in einer Buchungszeile ist kein Auszugskopf
        ctx = head[max(0, m.start() - 30):m.end()].lower()
        if re.search(r"vorabrechnung|vorherig|vorig|letzte[nr]? (abrechnung|auszug)|saldo", ctx):
            continue  # Bezug auf die vorige Abrechnung, nicht das eigene Datum
        try:
            return date(int(m.group(5)), int(m.group(4)), int(m.group(3)))
        except ValueError:
            continue
    return None


def looks_like_non_document(text: str, page_sizes: list[tuple[float, float]] | None = None) -> bool:
    """Foto, leere Fläche oder Vorschaubild mit erfundenem OCR-Text (winzige Seiten). Entscheidend ist die Seitengröße, nicht der Text: echte Belege sind
    mindestens so groß wie ein Kassenbon."""
    if "nichtdok" in RULES_OFF:
        return False
    if len((text or "").strip()) < 40:
        return True
    return bool(page_sizes) and all(max(w, h) < 300 for w, h in page_sizes)


# OCR bricht das Jahr gelegentlich um: „09.09.201⏎9“.
_BROKEN_YEAR = re.compile(r"(?<!\d)(\d{1,2}\.\d{1,2}\.\d{3})[ \t]*\n[ \t]*(\d)(?!\d)")

# Schlüsselwörter -> Typ. Nur Hinweise, die Entscheidung trifft das Modell.
TYPE_KEYWORDS: list[tuple[str, str]] = [
    (r"lohnsteuerbescheinigung", "Lohnsteuerbescheinigung"),
    (r"(entgelt|gehalts|lohn|bezüge)abrechnung|verdienstabrechnung", "Lohnschein"),
    (r"bescheid für \d{4} über (einkommensteuer|.*solidaritätszuschlag)|einkommensteuerbescheid", "Steuerbescheid"),
    (r"einkommensteuererklärung|\belster\b", "Steuererklaerung"),
    (r"renteninformation|rentenauskunft", "Rentenauskunft"),
    (r"kontoauszug|kontoabschluss|rechnungsabschluss", "Kontoauszug"),
    (r"kreditkartenabrechnung|kartenabrechnung|umsatzaufstellung", "Kreditkartenabrechnung"),
    (r"depotauszug|jahresdepot|depotübersicht|vermögensübersicht", "Depot"),
    (r"wertpapierabrechnung|dividendengutschrift|ertragsgutschrift|ausschüttung", "Wertpapier"),
    (r"versicherungsschein|police|versicherungsnummer.*beginn", "Versicherungsvertrag"),
    (r"nachtrag|beitragsanpassung", "Versicherungsnachtrag"),
    (r"kündigungsbestätigung|bestätigen (wir )?(ihre|die) kündigung", "Kuendigungsbestaetigung"),
    (r"arbeitsvertrag", "Arbeitsvertrag"),
    (r"darlehensvertrag|bauspar", "Darlehensvertrag"),
    (r"kreditvertrag|ratenkredit", "Kreditvertrag"),
    (r"mahnung|zahlungserinnerung", "Mahnung"),
    (r"(betriebs|neben|heiz)kostenabrechnung", "Nebenkostenabrechnung"),
    (r"lieferschein", "Lieferschein"),
    (r"quittung|kassenbon|bon-nr|zahlungsbeleg", "Quittung"),
    (r"(?<!be)(?<!ab)rechnung|\binvoice\b", "Rechnung"),
    (r"arbeitszeugnis|zwischenzeugnis", "Arbeitszeugnis"),
    (r"(?<!er)zeugnis", "Zeugnis"),
    (r"arztbrief|entlassungsbericht|entlassbrief|überweisungsschein", "Arztbrief"),
    (r"befund|laborwerte|diagnose", "Befund"),
    (r"rezept|heilmittelverordnung|arzneimittelverordnung|ärztliche verordnung", "Rezept"),
    (r"sozialversicherungsausweis|meldebescheinigung zur sozialversicherung", "Sozialversicherung"),
    (r"krankenkasse|krankenversicherung|\baok\b|\btk\b|\bbarmer\b|\bdak\b", "Krankenkasse"),
    (r"\bbescheid\b", "Bescheid"),
    (r"teilnahmebestätigung|zertifikat|(?<!ein)schulung", "Schulungsunterlagen"),
]
_TYPE_RES = [(re.compile(p, re.I), t) for p, t in TYPE_KEYWORDS]


@dataclass
class Extraction:
    dates: list[date] = field(default_factory=list)
    labeled_date: date | None = None
    ortsdatum: date | None = None
    label_vom: bool = False
    vom_dates: set = field(default_factory=set)
    personen: list[str] = field(default_factory=list)
    personen_strong: list[str] = field(default_factory=list)
    ibans: list[str] = field(default_factory=list)
    amounts: list[str] = field(default_factory=list)
    type_hints: list[str] = field(default_factory=list)
    bad_dates: set = field(default_factory=set)
    months: set = field(default_factory=set)  # (Jahr, Monat) ohne Tag
    period_dates: set = field(default_factory=set)  # Daten aus Zeiträumen („01.07.2013 – 30.06.2014“)
    line_start_dates: list = field(default_factory=list)  # Datum am Zeilenanfang (Buchungsspalte)  # nur als Geburtsdatum, Formularstand o. Ä. im Text
    chars: int = 0

    def first_good_date(self, within: list | None = None):
        for d in (within if within is not None else self.dates):
            if d not in self.bad_dates:
                return d
        return None

    def last_booking_date(self, today: date | None = None):
        today = today or date.today()
        good = [d for d in self.line_start_dates if d not in self.bad_dates and d <= today]
        return max(good) if good else None

    def latest_good_date(self, today: date | None = None):
        """Jüngstes unverdächtiges Datum, nicht in der Zukunft (Ersatz, wenn das Modelldatum nicht im
        Text steht; bei Auszügen das Auszugsende). Geburts- oder Eintrittsdaten aus Tabellen,
        deren Beschriftung weit weg steht, sind damit praktisch ausgeschlossen."""
        today = today or date.today()
        good = [d for d in self.dates if d not in self.bad_dates and d <= today]
        return max(good) if good else None

    def as_prompt(self) -> str:
        lines = []
        if self.labeled_date:
            lines.append(f"- Datum mit Beschriftung gefunden: {self.labeled_date:%d.%m.%Y}")
        if self.dates:
            lines.append("- Weitere Datumsangaben: " + ", ".join(f"{d:%d.%m.%Y}" for d in self.dates[:8]))
        if self.personen:
            lines.append("- Im Text genannte Haushaltsmitglieder: " + ", ".join(self.personen))
        if self.type_hints:
            lines.append("- Schlüsselwörter deuten auf: " + ", ".join(self.type_hints[:4]))
        if self.amounts:
            lines.append("- Beträge: " + ", ".join(self.amounts[:5]))
        return "\n".join(lines) if lines else "- keine"


def _mkdate(y: int, m: int, d: int) -> date | None:
    if y < 100:
        y += 2000 if y < 70 else 1900
    try:
        dt = date(y, m, d)
    except ValueError:
        return None
    if dt.year < 1950 or dt > date(date.today().year + 2, 12, 31):
        return None
    return dt


def _ctx_before(text: str, start: int) -> str:
    """Text vor einem Datum, höchstens 50 Zeichen und nur bis zum vorigen Datum. Steht vor dem Datum
    in derselben Zeile schon Text, zählt nur diese Zeile (Zeilenanfang bleibt als ⏎ erhalten), damit
    „(Stand 03/2018)⏎Musterstadt, 09.09.2019“ nicht als Formularstand gilt."""
    before = text[max(0, start - 50):start]
    cut = 0
    for rx in (_DATE_NUM, _DATE_SEP, _DATE_YMD_SLASH, _DATE_ISO):
        for m in rx.finditer(before):
            cut = max(cut, m.end())
    before = before[cut:]
    nl = before.rfind("\n")
    if nl >= 0 and len(re.findall(r"[A-Za-zÄÖÜäöüß]", before[nl + 1:])) >= 3:
        return "\n" + re.sub(r"[ \t]+", " ", before[nl + 1:])
    # Ein Zeilenumbruch zwischen Beschriftung und Datum („Geburtsdatum⏎: 01.01.1990“) zählt nicht.
    return re.sub(r"\s+", " ", before)


def find_dates(text: str, bad: set | None = None, ort: list | None = None, vom: list | None = None) -> tuple[list[date], date | None]:
    """Alle Datumsangaben (nach Position) und das erste beschriftete Briefdatum.
    ``bad`` sammelt Daten, die nur in Umgebungen wie „Geburtsdatum“ oder „Stand“ vorkommen."""
    text = _BROKEN_YEAR.sub(r"\1\2", text)
    found: list[tuple[int, date]] = []
    good: set[date] = set()
    seen_bad: set[date] = set()
    labeled = None
    ort_gesetzt = False
    for m in _DATE_NUM.finditer(text):
        dt = _mkdate(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if dt:
            found.append((m.start(), dt))
            before = _ctx_before(text, m.start())
            if _DATE_BAD_CTX.search(before):
                seen_bad.add(dt)
                continue
            good.add(dt)
            if _ORTSDATUM.search(before[-40:]) and not ort_gesetzt:
                labeled, ort_gesetzt = dt, True  # „Musterstadt, 29.08.2013“ ist das Briefdatum
                if ort is not None:
                    ort.append(dt)
            elif labeled is None and _DATE_LABEL.search(before[-30:]):
                labeled = dt
            if vom is not None and re.search(r"\bvom\s*$", before, re.I):
                vom.append(dt)  # „Antrag vom …“ verweist oft auf ein anderes Schreiben
    for rx, order in ((_DATE_SEP, "dmy"), (_DATE_YMD_SLASH, "ymd")):
        for m in rx.finditer(text):
            a, b, c = (int(x) for x in m.groups())
            dt = _mkdate(c, b, a) if order == "dmy" else _mkdate(a, b, c)
            if dt:
                found.append((m.start(), dt))
                if _DATE_BAD_CTX.search(_ctx_before(text, m.start())):
                    seen_bad.add(dt)
                    continue
                good.add(dt)
    for m in _DATE_ISO.finditer(text):
        dt = _mkdate(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if dt:
            found.append((m.start(), dt))
            if _DATE_BAD_CTX.search(_ctx_before(text, m.start())):
                seen_bad.add(dt)
                continue
            good.add(dt)
    for m in _DATE_TXT.finditer(text):
        dt = _mkdate(int(m.group(3)), MONATE[m.group(2).lower().rstrip(".")], int(m.group(1)))
        if dt:
            found.append((m.start(), dt))
            before = _ctx_before(text, m.start())
            if _DATE_BAD_CTX.search(before):
                seen_bad.add(dt)
                continue
            good.add(dt)
            if _ORTSDATUM.search(before[-40:]) and not ort_gesetzt:
                labeled, ort_gesetzt = dt, True  # „Musterstadt, 29.08.2013“ ist das Briefdatum
                if ort is not None:
                    ort.append(dt)
            elif labeled is None and _DATE_LABEL.search(before[-30:]):
                labeled = dt
            if vom is not None and re.search(r"\bvom\s*$", before, re.I):
                vom.append(dt)  # „Antrag vom …“ verweist oft auf ein anderes Schreiben
    if bad is not None:
        bad |= seen_bad - good
    found.sort()
    seen, out = set(), []
    for _, dt in found:
        if dt not in seen:
            seen.add(dt)
            out.append(dt)
    return out, labeled


def find_months(text: str) -> set[tuple[int, int]]:
    """(Jahr, Monat) aller Monatsangaben ohne Tag, z. B. „August 2016“ oder „08/2016“."""
    out = set()
    def bad(m) -> bool:
        # „Stand 09/2013“, „Formular 09.2012“: Formularstand ist kein Dokumentdatum.
        return "monat_stand" not in RULES_OFF and bool(_DATE_BAD_CTX.search(_ctx_before(text, m.start())))

    for m in _MONTH_TXT.finditer(text):
        if bad(m):
            continue
        y = int(m.group(2))
        if 1950 <= y <= date.today().year + 1:
            out.add((y, MONATE[m.group(1).lower()]))
    for m in _MONTH_NUM.finditer(text):
        if bad(m):
            continue
        mo, y = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12 and 1950 <= y <= date.today().year + 1:
            out.add((y, mo))
    return out


def find_personen(text: str) -> tuple[list[str], list[str]]:
    """Gibt (alle Vornamen-Treffer, starke Treffer) zurück.

    Stark = Vorname direkt neben aktuellem oder früherem Nachnamen
    („Erika Muster“, „Muster, Erika“). Ein starker Treffer setzt den Tag allein.
    """
    t = " " + re.sub(r"\s+", " ", (text or "").lower()) + " "
    hits, strong = [], []
    for p in PERSONEN:
        v = re.escape(p.lower())
        if re.search(rf"\b{v}\b", t):
            hits.append(p)
        for sn in [n for n in [family_name(), *FRUEHERE_NAMEN.get(p, [])] if n]:
            fam = re.escape(sn.lower())
            if re.search(rf"\b{v}[\s,]+{fam}\b", t) or re.search(rf"\b{fam}[\s,]+{v}\b", t):
                strong.append(p)
                break
    return hits, strong


_LINE_START_DATE = re.compile(r"^[ \t]*(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})?(?!\d)", re.M)


def extract(text: str) -> Extraction:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    ex = Extraction(chars=len(text))
    ort: list = []
    vom: list = []
    ex.dates, ex.labeled_date = find_dates(text, ex.bad_dates, ort, vom)
    ex.label_vom = ex.labeled_date in vom
    ex.vom_dates = set(vom)
    ex.ortsdatum = ort[0] if ort else None
    ex.months = find_months(text)
    for m in _PERIOD.finditer(text):
        for g in (m.group(1), m.group(2)):
            dd, mm, yy = (int(x) for x in g.split("."))
            try:
                ex.period_dates.add(date(yy, mm, dd))
            except ValueError:
                pass
    for m in _LINE_START_DATE.finditer(text):
        y = m.group(3)
        if not y:
            continue  # „19.08.“ ohne Jahr: Jahr unbekannt, lieber nicht raten
        dt = _mkdate(int(y), int(m.group(2)), int(m.group(1)))
        if dt:
            ex.line_start_dates.append(dt)
    ex.personen, ex.personen_strong = find_personen(text)
    ex.ibans = sorted(set(m.group(0).replace(" ", "") for m in _IBAN.finditer(text)))
    ex.amounts = [a or b for a, b in _AMOUNT.findall(text)][:10]
    head = text[:4000]
    for rx, t in _TYPE_RES:
        if rx.search(head) and t not in ex.type_hints:
            ex.type_hints.append(t)
    return ex
