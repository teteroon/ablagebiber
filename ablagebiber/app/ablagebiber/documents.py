"""Eingeordnete Dokumente und gelernte Regeln (Tabellen ``documents`` und ``rules``).

``documents`` merkt sich je Dokument, was vorgeschlagen oder abgelegt wurde und ob es jemand
bestätigt oder korrigiert hat. Wahrheit über den Verbleib der Dateien bleibt die Ablage.

Eine Regel entsteht nur aus einer Korrektur im Panel: Erkennt das Modell wieder denselben
Absender mit demselben Typ, gelten die korrigierten Werte. Sie greift nach allen festen Regeln.
"""
from __future__ import annotations

import json
import time
from datetime import date

from . import household
from .classifier import Classification, steuer_from_text
from .db import DB
from .institutions import Institutions, norm
from .taxonomy import DOKUMENTTYPEN, display_type, folder_for, is_steuer

OPEN, OK, CORRECTED, UNDONE = "offen", "bestaetigt", "korrigiert", "zurueckgenommen"
FIELDS = ("doc_type", "institution", "personen", "doc_date", "periode", "kurzname", "steuer")
# Gründe für „Prüfen“, die sich erledigen, wenn eine Regel Typ oder Absender festlegt.
_TYPE_REASONS = {"sonstiges", "typ_uneinig", "typ_gegen_schluesselwoerter", "behoerde_unbelegt", "pruefer_ordner"}
_SENDER_REASONS = {"absender_unbekannt", "absender_aus_bild", "pruefer_absender"}


def _fields(c: Classification) -> dict:
    return {"doc_type": c.doc_type, "institution": c.institution, "personen": list(c.personen),
            "doc_date": c.doc_date.isoformat() if c.doc_date else None, "periode": c.periode,
            "kurzname": c.kurzname, "steuer": bool(c.steuer)}


class Documents:
    def __init__(self, db: DB, inst: Institutions, tax_tag: bool = True):
        self.db = db
        self.inst = inst
        self.tax_tag = tax_tag

    # -- Dokumente ---------------------------------------------------------
    @staticmethod
    def _load(row) -> dict:
        d = dict(row)
        for k in ("data", "recognized"):
            d[k] = json.loads(d[k] or "{}")
        d["reasons"] = json.loads(d["reasons"] or "[]")
        return d

    def get(self, doc_id: int) -> dict | None:
        rows = self.db.q("SELECT * FROM documents WHERE id=?", (doc_id,))
        return self._load(rows[0]) if rows else None

    def by_key(self, key: str | None) -> dict | None:
        rows = self.db.q("SELECT * FROM documents WHERE key=?", (key,)) if key else []
        return self._load(rows[0]) if rows else None

    def review(self, limit: int = 50) -> list[dict]:
        return [self._load(r) for r in self.db.q(
            "SELECT * FROM documents WHERE review=1 AND status=? ORDER BY ts DESC LIMIT ?", (OPEN, limit))]

    def review_count(self) -> int:
        return self.db.q("SELECT COUNT(*) c FROM documents WHERE review=1 AND status=?", (OPEN,))[0]["c"]

    def record(self, key: str, c: Classification, *, file: str, target: str, sha256: str | None,
               source_sha256: str | None, mode: str, outcome: str, package: bool = False,
               duplicate: bool = False, review: bool | None = None) -> int:
        """Ergebnis festhalten. Eine frühere Bestätigung oder Korrektur derselben Datei bleibt bestehen."""
        old = self.by_key(key)
        status = old["status"] if old and old["status"] in (OK, CORRECTED) else OPEN
        reasons = [*c.review_reasons, *(["duplikat"] if duplicate else [])]
        if review is None:
            review = bool(c.needs_review or duplicate)
        values = {"ts": time.time(), "file": file, "target": target, "sha256": sha256, "source_sha256": source_sha256,
                  "mode": mode, "outcome": outcome, "package": int(package), "status": status,
                  "review": int(review and status == OPEN), "confidence": c.confidence,
                  "reasons": json.dumps(reasons, ensure_ascii=False),
                  "data": json.dumps(_fields(c), ensure_ascii=False)}
        if status == OPEN:
            values["recognized"] = json.dumps(c.recognized or _fields(c), ensure_ascii=False)
        if c.rule_id:
            self.db.x("UPDATE rules SET hits=hits+1, last_used=? WHERE id=?", (time.time(), c.rule_id))
        if old:
            self.update(old["id"], **values)
            return old["id"]
        values["key"] = key
        return self.db.x(f"INSERT INTO documents({','.join(values)}) VALUES({','.join('?' * len(values))})",
                         tuple(values.values()))

    def update(self, doc_id: int, **values) -> None:
        for k in ("data", "recognized", "reasons"):
            if k in values and not isinstance(values[k], str):
                values[k] = json.dumps(values[k], ensure_ascii=False)
        self.db.x(f"UPDATE documents SET {', '.join(k + '=?' for k in values)} WHERE id=?",
                  (*values.values(), doc_id))

    def confirmed(self, key: str) -> Classification | None:
        """Schon bestätigte oder korrigierte Werte dieser Datei, etwa aus dem Schattenmodus."""
        d = self.by_key(key)
        if not d or d["status"] not in (OK, CORRECTED):
            return None
        v = d["data"]
        return Classification(
            doc_type=v["doc_type"], folder=folder_for(v["doc_type"]), institution=v.get("institution"),
            institution_raw=None, doc_date=date.fromisoformat(v["doc_date"]) if v.get("doc_date") else None,
            periode=v.get("periode"), kurzname=v.get("kurzname"),
            personen=[p for p in v.get("personen") or [] if p in household.PERSONEN],
            steuer=bool(v.get("steuer")) and self.tax_tag, confidence=1.0, reason="Im Panel bestätigt",
            model="bestätigt")

    # -- Regeln --------------------------------------------------------------
    def _key(self, sender: str | None) -> str:
        return norm(self.inst.exact(sender) or sender or "")

    def rules(self) -> list[dict]:
        out = []
        for r in self.db.q("SELECT * FROM rules ORDER BY created_at DESC"):
            d = dict(r)
            d["set_personen"] = json.loads(d["set_personen"] or "[]")
            out.append(d)
        return out

    def _find(self, sender: str | None, doc_type: str) -> dict | None:
        key = self._key(sender)
        return next((r for r in self.rules() if key and r["doc_type"] == doc_type
                     and self._key(r["sender"]) == key), None)

    def delta(self, recognized: dict, values: dict) -> dict | None:
        """Was sich aus einer Korrektur lernen lässt. None: nichts, was über dieses Dokument hinausgilt.

        Ohne erkannten Absender fehlt der Anhaltspunkt. Personen werden nur gelernt, wenn keine erkannt
        war: sonst landete Post für andere im Haushalt künftig bei der falschen Person."""
        sender = recognized.get("institution")
        if not self._key(sender):
            return None
        new = values.get("institution")
        d = {"sender": sender, "doc_type": recognized["doc_type"],
             "set_sender": new if new and self._key(new) != self._key(sender) else None,
             "set_type": values["doc_type"] if values["doc_type"] != recognized["doc_type"] else None,
             "set_personen": list(values.get("personen") or []) if not recognized.get("personen") else []}
        return d if d["set_sender"] or d["set_type"] or d["set_personen"] else None

    def learn(self, recognized: dict, values: dict) -> dict | None:
        """Regel anlegen oder ersetzen. Stimmt das Erkannte doch, verschwindet eine Regel dazu."""
        old = self._find(recognized.get("institution"), recognized.get("doc_type", ""))
        if old:
            self.forget(old["id"])
        d = self.delta(recognized, values)
        if d:
            d["id"] = self.db.x(
                "INSERT INTO rules(created_at,sender,doc_type,set_sender,set_type,set_personen) VALUES(?,?,?,?,?,?)",
                (time.time(), d["sender"], d["doc_type"], d["set_sender"], d["set_type"],
                 json.dumps(d["set_personen"], ensure_ascii=False)))
        return d

    def forget(self, rule_id: int) -> None:
        self.db.x("DELETE FROM rules WHERE id=?", (rule_id,))

    def rename_sender(self, old: str, new: str) -> None:
        """Umbenannten oder zusammengeführten Absender in Regeln und Dokumenten nachziehen.

        Sonst legte die nächste Korrektur den alten Namen wieder an."""
        if old == new:
            return
        for col in ("data", "recognized"):
            self.db.x(f"UPDATE documents SET {col}=json_set({col}, '$.institution', ?) "
                      f"WHERE json_extract({col}, '$.institution')=?", (new, old))
        self.db.x("UPDATE rules SET sender=? WHERE sender=?", (new, old))
        self.db.x("UPDATE rules SET set_sender=? WHERE set_sender=?", (new, old))

    def apply(self, c: Classification, text: str) -> None:
        """Gelernte Regel auf ein frisches Ergebnis anwenden (ändert ``c``)."""
        if c.recognized:
            return
        c.recognized = _fields(c)
        r = self._find(c.institution, c.doc_type)
        if not r:
            return
        settled: set[str] = set()
        used = False
        if r["set_type"] in DOKUMENTTYPEN:
            c.doc_type, c.folder = r["set_type"], folder_for(r["set_type"])
            c.kurzname = None  # benennt noch den falschen Typ
            c.steuer = self.tax_tag and (is_steuer(c.doc_type, False) or steuer_from_text(c.doc_type, text))
            settled |= _TYPE_REASONS
            used = True
        if r["set_sender"]:
            c.institution = self.inst.exact(r["set_sender"]) or r["set_sender"]
            c.institution_raw = None  # der falsche Name darf kein Alias des richtigen werden
            settled |= _SENDER_REASONS
            used = True
        people = [p for p in r["set_personen"] if p in household.PERSONEN]
        if people and not c.personen:
            c.personen = people
            used = True
        if not used:
            return
        c.rule_id = r["id"]
        c.issues = [*c.issues, "regel_gelernt"]
        if c.review_reasons:
            c.review_reasons = [x for x in c.review_reasons if x not in settled]
            c.needs_review = bool(c.review_reasons)


def describe(rule: dict) -> dict:
    """Regel in Worten, für das Panel."""
    then = []
    if rule.get("set_type"):
        then.append(f"Typ „{display_type(rule['set_type'])}“")
    if rule.get("set_sender"):
        then.append(f"Absender „{rule['set_sender']}“")
    if rule.get("set_personen"):
        then.append("Person " + " und ".join(rule["set_personen"]) + ", falls keine erkannt wird")
    return {"wenn": f"„{rule['sender']}“ mit Typ „{display_type(rule['doc_type'])}“ erkannt", "dann": ", ".join(then)}
