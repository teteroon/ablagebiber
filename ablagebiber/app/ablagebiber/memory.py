"""Ablage-Gedächtnis: lernt aus dem Bestand, welche Absender in welchem Ordner vorkommen.

Quelle ist allein der Ablageordner: Dateiname (Typ + Absender) und der Unterordner der
Verträge. Wird eine Ablage von Hand korrigiert (umbenannt, verschoben), fließt das beim
nächsten Index-Aufbau ein.

Zweck: Das Modell nimmt manchmal den Briefkopf eines Dritten als Absender, etwa die
Minijob-Zentrale statt des Arbeitgebers oder eine fremde Bank auf einem Kontoauszug. Kommt
im Text ein bekannter Absender vor, der im Bestand für diesen Ordner belegt ist, und ist der
vom Modell gewählte Absender dort NICHT belegt, gewinnt der belegte.
"""
from __future__ import annotations

from collections import Counter

from .institutions import Institutions, norm
from .taxonomy import folder_name, parse_filename

MIN_EVIDENCE = 2  # so oft muss die Kombination Ordner + Absender im Bestand vorkommen
# Nur Ordner, in denen der Absender fachlich feststeht (Bank bzw. Arbeitgeber).
FOLDERS = {"Kontoauszüge", "Lohn und Steuer"}


class FilingMemory:
    def __init__(self) -> None:
        self.counts: Counter[tuple[str, str]] = Counter()

    def build(self, paths, inst: Institutions, exclude: set[str] | frozenset = frozenset()) -> int:
        self.counts = Counter()
        for path in paths:
            if path in exclude:
                continue
            self.add(path, inst)
        return sum(self.counts.values())

    def add(self, path: str, inst: Institutions) -> None:
        name = path.rsplit("/", 1)[-1]
        info = parse_filename(name)
        parts = path.split("/")
        folder = parts[0] if len(parts) > 1 else None
        if not folder or folder == folder_name("Sonstiges"):
            return
        found = None
        if len(parts) >= 3 and parts[0] == folder_name("Verträge") and parts[1] != "Sonstige":
            found = inst.exact(parts[1])
        if not found and info.get("rest"):
            found = _longest_known(info["rest"], inst)
        if found:
            self.counts[(folder, found)] += 1

    def evidence(self, folder: str, institution: str | None) -> int:
        return self.counts.get((folder, institution), 0) if institution else 0

    def prefer(self, folder: str, chosen: str | None, in_text: list[str]) -> str | None:
        """Gibt einen besser belegten Absender aus dem Text zurück oder None (= Wahl behalten)."""
        if folder not in {folder_name(x) for x in FOLDERS}:
            return None
        have = self.evidence(folder, chosen)
        best = max(in_text, key=lambda n: self.evidence(folder, n), default=None)
        # Gewinnt nur, wenn deutlich besser belegt.
        if best and best != chosen and self.evidence(folder, best) >= max(MIN_EVIDENCE, 5 * have):
            return best
        return None


def _longest_known(rest: str, inst: Institutions) -> str | None:
    """Längster bekannter Name/Alias, der als Wortfolge im Namensrest steht."""
    words = rest.split(" ")
    for size in range(min(len(words), 8), 0, -1):
        for i in range(0, len(words) - size + 1):
            cand = " ".join(words[i:i + size])
            if len(norm(cand)) >= 3 and (name := inst.exact(cand)):
                return name
    return None
