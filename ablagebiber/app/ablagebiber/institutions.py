"""Absender-Abgleich ohne LLM-Zwang.

1. Exakter Treffer auf Name oder Alias (normalisiert).
2. Unscharfer Treffer (rapidfuzz) ab ``STRONG``: wird übernommen, Rohname als Alias.
3. Graubereich: die besten Kandidaten gehen als Auswahlliste zurück; der Aufrufer
   kann das LLM fragen. Sonst neue Institution.
Die Institutionsliste wird zusätzlich im Text gesucht (Alias im OCR-Text = starkes Signal).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz, process

from .db import DB

STRONG = 92
GREY = 80

# Gattungsbegriffe: allein sind sie kein Name (es gibt viele Finanzämter, Sparkassen ...).
# Ein einzelnes solches Wort wird nie als Alias gelernt und nie unscharf zugeordnet.
GENERIC = {
    "finanzamt", "versicherung", "stadt", "sparkasse", "krankenkasse", "bank", "schule", "arzt",
    "aerztin", "praxis", "gemeinde", "landratsamt", "kita", "kindergarten", "hort", "amt", "behoerde",
    "verwaltung", "stadtverwaltung", "gemeindeverwaltung", "rathaus", "kasse", "versicherungen",
    "krankenhaus", "klinik", "klinikum", "apotheke", "zahnarzt", "zahnarztpraxis", "volksbank",
    "raiffeisenbank", "bausparkasse", "jobcenter", "agentur", "arbeitsagentur", "familienkasse",
    "rentenversicherung", "gericht", "amtsgericht", "polizei", "post", "verein", "kirche",
    "kirchgemeinde", "pfarramt", "universitaet", "hochschule", "gymnasium", "grundschule",
    "oberschule", "berufsschule", "steuerberater", "notar", "rechtsanwalt", "kanzlei", "vermieter",
    "hausverwaltung", "arbeitgeber", "firma", "unternehmen", "shop", "online", "service",
}

_LEGAL = re.compile(r"\b(gmbh|ag|se|kg|mbh|co|e\.?\s?v|kgaa|ohg|ug|haftungsbeschränkt|& co|deutschland|germany)\b\.?", re.I)


def norm(name: str) -> str:
    s = unicodedata.normalize("NFKC", name or "").lower()
    s = s.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    s = _LEGAL.sub(" ", s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def is_generic(key: str) -> bool:
    """True für einen (normalisierten) Namen aus genau einem Gattungsbegriff."""
    toks = key.split()
    return len(toks) == 1 and toks[0] in GENERIC


def name_score(a: str, b: str, **_kw) -> float:
    """Ähnlichkeit zweier normalisierter Namen.

    token_sort_ratio statt token_set_ratio: „Sparkasse“ passt nicht automatisch zu
    „Sparkasse Musterstadt“. Teilmengen zählen nur, wenn der kürzere Name mindestens zwei
    Wörter hat („AOK Nord“ in „AOK Nord Geschäftsstelle“).
    """
    s = fuzz.token_sort_ratio(a, b)
    ta, tb = set(a.split()), set(b.split())
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(short) >= 2 and short < long_:
        s = max(s, 95.0)
    return s


@dataclass
class Match:
    name: str | None
    score: float
    method: str  # exact | fuzzy | text | new | none
    candidates: list[str]


class Institutions:
    def __init__(self, db: DB):
        self.db = db
        self.reload()

    def reload(self) -> None:
        self.items = self.db.institutions()
        self._keys: dict[str, str] = {}
        for it in self.items:
            for i, n in enumerate([it["name"], *it["aliases"]]):
                k = norm(n)
                # Aliase aus nur einem Gattungsbegriff (Altbestand) werden ignoriert.
                if k and not (i > 0 and is_generic(k)):
                    self._keys.setdefault(k, it["name"])

    def names(self) -> list[str]:
        return [it["name"] for it in self.items]

    def find_in_text(self, text: str, limit: int = 5, max_chars: int = 6000) -> list[str]:
        """Bekannte Institutionen, deren Name/Alias (≥ 4 Zeichen) im Text vorkommt.
        Sortiert nach erster Fundstelle; die Briefkopf-Nähe zählt."""
        t = " " + norm(text[:max_chars]) + " "
        found: list[tuple[int, str]] = []
        for key, name in self._keys.items():
            if len(key) < 4 or is_generic(key):
                continue
            pos = t.find(" " + key + " ")
            if pos < 0 and len(key) >= 15:
                # OCR klebt den Folgetext oft an (z. B. „…MusterstadtHauptstraße“).
                pos = t.find(" " + key)
            if pos >= 0:
                found.append((pos, name))
        found.sort()
        out: list[str] = []
        for _, n in found:
            if n not in out:
                out.append(n)
        return out[:limit]

    def appears_in(self, name: str, text: str) -> bool:
        """Steht der Name (oder ein Alias der registrierten Institution) im Text?"""
        t = " " + norm(text) + " "
        canon = self.exact(name)
        keys = {norm(name)}
        if canon:
            keys |= {k for k, v in self._keys.items() if v == canon}
        return any(k and (" " + k + " " in t or (len(k) >= 15 and " " + k in t)) for k in keys)

    def exact(self, raw: str | None) -> str | None:
        """Nur exakter Name-/Alias-Treffer, ohne unscharfe Suche (schnell, für Massenabgleich)."""
        return self._keys.get(norm(raw)) if raw else None

    def match(self, raw: str | None) -> Match:
        if not raw or not raw.strip():
            return Match(None, 0, "none", [])
        k = norm(raw)
        if k in self._keys:
            return Match(self._keys[k], 100, "exact", [])
        if not self._keys or is_generic(k):
            return Match(None, 0, "new", [])
        keys = [x for x in self._keys if not is_generic(x)]
        if not keys:
            return Match(None, 0, "new", [])
        res = process.extract(k, keys, scorer=name_score, limit=5)
        cands: list[str] = []
        for key, score, _ in res:
            n = self._keys[key]
            if n not in cands and score >= GREY:
                cands.append(n)
        best_key, best_score, _ = res[0]
        # Sehr kurze Namen nie unscharf zuordnen.
        if best_score >= STRONG and min(len(k), len(best_key)) >= 4:
            return Match(self._keys[best_key], best_score, "fuzzy", cands)
        return Match(None, best_score, "new", cands)

    def learn(self, canonical: str, raw: str | None, roles: list[str] | None = None) -> None:
        """Merkt sich die Zuordnung (Auto-Merge): Rohname wird Alias der Institution."""
        aliases = [raw] if raw and raw != canonical and norm(raw) and not is_generic(norm(raw)) else []
        self.db.institution_upsert(canonical, aliases, roles)
        self.db.institution_bump(canonical)
        self.reload()
