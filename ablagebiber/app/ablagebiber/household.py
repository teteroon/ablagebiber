"""Haushalt aus der App-Konfiguration: Personen, frühere Namen, Familienname.

Nichts davon steht im Code. ``configure`` wird beim Start einmal aufgerufen und füllt
die Listen an Ort und Stelle, damit andere Module sie direkt verwenden können.
Ohne konfigurierte Personen vergibt Ablagebiber keine Personen-Tags.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Vornamen in der Reihenfolge der Konfiguration (wird an Ort und Stelle geändert).
PERSONEN: list[str] = []
FRUEHERE_NAMEN: dict[str, list[str]] = {}


@dataclass(frozen=True)
class Person:
    name: str
    former_names: tuple[str, ...] = ()
    role: str = "erwachsen"  # erwachsen | kind
    salutation: str = ""  # herr | frau | leer


MEMBERS: list[Person] = []
_family_name = ""


def configure(family_name: str = "", members: list[dict] | None = None) -> None:
    global _family_name
    _family_name = (family_name or "").strip()
    MEMBERS.clear()
    PERSONEN.clear()
    FRUEHERE_NAMEN.clear()
    for m in members or []:
        if not isinstance(m, dict):
            continue
        name = " ".join(str(m.get("name") or "").split())
        if not name or name in PERSONEN:
            continue
        former = tuple(x.strip() for x in str(m.get("former_names") or "").split(",") if x.strip())
        role = m.get("role") if m.get("role") in ("erwachsen", "kind") else "erwachsen"
        salutation = m.get("salutation") if m.get("salutation") in ("herr", "frau") else ""
        MEMBERS.append(Person(name, former, role, salutation))
        PERSONEN.append(name)
        if former:
            FRUEHERE_NAMEN[name] = list(former)


def family_name() -> str:
    return _family_name


def surnames() -> list[str]:
    """Aktueller und frühere Familiennamen, klein geschrieben."""
    out = [_family_name] if _family_name else []
    for names in FRUEHERE_NAMEN.values():
        out += names
    return list(dict.fromkeys(n.lower() for n in out))


def surname_pattern() -> str:
    """Regex-Alternative aller Familiennamen; ohne Namen ein Muster, das nie passt."""
    names = surnames()
    return "|".join(re.escape(n) for n in names) if names else r"(?!x)x"


def mentions_surname(text: str) -> bool:
    return bool(re.search(r"\b(?:" + surname_pattern() + r")\b", text or "", re.I))


def adults() -> list[str]:
    return [m.name for m in MEMBERS if m.role == "erwachsen"]


def by_salutation(salutation: str) -> str | None:
    """Die eine erwachsene Person mit dieser Anrede; None, wenn nicht eindeutig."""
    hits = [m.name for m in MEMBERS if m.role == "erwachsen" and m.salutation == salutation]
    return hits[0] if len(hits) == 1 else None


def full_names() -> list[str]:
    return [f"{p} {_family_name}".strip() for p in PERSONEN]


def prompt_line() -> str:
    """Haushaltsbeschreibung für das Sprachmodell."""
    if not MEMBERS:
        return "Zum Haushalt sind keine Personen hinterlegt; das Feld personen bleibt leer."
    parts = []
    for m in MEMBERS:
        full = f"{m.name} {_family_name}".strip()
        if m.former_names:
            full += " (früher: " + ", ".join(f"{m.name} {n}" for n in m.former_names) + ")"
        if m.role == "kind":
            full += " [Kind]"
        parts.append(full)
    return "Haushalt: " + ", ".join(parts) + "."
