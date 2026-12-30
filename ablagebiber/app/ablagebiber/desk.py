"""Eingriffe aus dem Panel: bestätigen, korrigieren, zurücknehmen, hochladen, Einrichtung prüfen.

Es gelten dieselben Regeln wie für den Worker: erst schreiben und Prüfsumme vergleichen, dann in
den Papierkorb, nie überschreiben. Im Schattenmodus ändert sich an abgelegten Dateien nichts.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import time
from datetime import date, datetime, timezone
from pathlib import PurePosixPath

from . import dedup, household, ocr, taxonomy
from .classifier import Classification
from .documents import CORRECTED, OK, OPEN, UNDONE, describe
from .institutions import norm
from .pipeline import DUP_TAG, REVIEW_TAG, STEUER_TAG, X_META, X_PHASH, X_SHA, Index, place
from .storage import StorageError

log = logging.getLogger(__name__)

MAX_UPLOAD = 50 * 1024 * 1024
_ODD = re.compile(r"[\x00-\x1f\u202a-\u202e\u2066-\u2069]")


class DeskError(Exception):
    """Meldung für den Nutzer; an den Dateien wurde nichts geändert, wenn nicht anders gesagt."""


def _text(value, limit: int) -> str | None:
    return " ".join(_ODD.sub(" ", str(value or "")).split())[:limit].strip() or None


def clean_fields(raw: dict) -> dict:
    """Eingaben aus dem Formular prüfen."""
    if raw.get("doc_type") not in taxonomy.DOKUMENTTYPEN:
        raise DeskError("Bitte einen Typ auswählen")
    day = None
    if raw.get("doc_date"):
        try:
            day = date.fromisoformat(str(raw["doc_date"]))
        except ValueError:
            raise DeskError("Das Datum ist ungültig") from None
        if not 1900 <= day.year <= date.today().year + 1:
            raise DeskError("Das Datum liegt zu weit weg")
    people = raw.get("personen") or []
    if not isinstance(people, list):
        raise DeskError("Personen sind ungültig")
    return {"doc_type": raw["doc_type"], "institution": _text(raw.get("institution"), 80),
            "personen": [p for p in household.PERSONEN if p in people], "doc_date": day.isoformat() if day else None,
            "periode": _text(raw.get("periode"), 40), "kurzname": _text(raw.get("kurzname"), 80),
            "steuer": bool(raw.get("steuer"))}


def _as_result(v: dict) -> Classification:
    return Classification(
        doc_type=v["doc_type"], folder=taxonomy.folder_for(v["doc_type"]), institution=v["institution"],
        institution_raw=None, doc_date=date.fromisoformat(v["doc_date"]) if v["doc_date"] else None,
        periode=v["periode"], kurzname=v["kurzname"], personen=v["personen"], steuer=v["steuer"], confidence=1.0,
        reason="")


class Desk:
    def __init__(self, worker) -> None:
        self.w = worker
        self.docs = worker.docs
        self._render = asyncio.Semaphore(1)

    # -- Nachsehen ----------------------------------------------------------
    def view(self, d: dict) -> dict:
        """Eintrag für das Panel."""
        return {"id": d["id"], "ts": d["ts"], "file": d["file"], "target": d["target"], "filed": self._filed(d),
                "status": d["status"], "review": bool(d["review"]) and d["status"] == OPEN,
                "confidence": d["confidence"], "reasons": d["reasons"], "fields": d["data"],
                "can_undo": self._filed(d) and d["outcome"] == "sorted" and not d["package"]
                and d["status"] != UNDONE and self.w.cfg.live}

    @staticmethod
    def _filed(d: dict) -> bool:
        return d["mode"] == "live"

    def _get(self, doc_id) -> dict:
        d = self.docs.get(int(doc_id)) if str(doc_id).isdigit() else None
        if not d:
            raise DeskError("Dieses Dokument ist nicht mehr bekannt")
        if d["status"] == UNDONE:
            raise DeskError("Dieses Dokument wurde schon zurückgenommen")
        return d

    def locate(self, d: dict) -> str | None:
        """Aktueller Pfad in der Ablage, auch nach Verschieben von Hand. Nie eine andere Datei gleichen Namens."""
        e = self.w.index.files.get(d["target"])
        if e and (e.get("sha256") == d["sha256"]
                  or (d["source_sha256"] and e.get("source_sha256") == d["source_sha256"])):
            return d["target"]
        return self.w.index.by_content.get(d["sha256"])

    def _need_path(self, d: dict) -> str:
        path = self.locate(d)
        if not path:
            raise DeskError("Die Datei liegt nicht mehr an ihrem Platz. Wurde sie von Hand geändert oder verschoben, "
                            "hilft unter „Werkzeuge“ der Knopf „Ablage neu einlesen“.")
        return path

    async def preview(self, doc_id) -> bytes:
        """Erste Seite als JPEG."""
        d = self._get(doc_id)
        if self._filed(d):
            path = self._need_path(d)
            data = await self.w.storage.read("unterlagen", path)
        else:
            path = d["file"]
            if d["package"] or PurePosixPath(path).suffix.lower() in ocr.OFFICE_EXT:
                raise DeskError("Für Office-Dateien gibt es vor dem Ablegen keine Vorschau")
            data = await self.w.storage.read("inbox", path)
            if dedup.sha256(data) != d["source_sha256"]:
                raise DeskError("Im Eingang liegt inzwischen eine andere Datei")

        def run() -> bytes:
            pdf = data if path.lower().endswith(".pdf") else ocr.image_to_pdf(data)
            img = ocr.render_page(pdf, 0, 1.7)
            img.thumbnail((1200, 1700))
            out = io.BytesIO()
            img.convert("RGB").save(out, "JPEG", quality=75)
            return out.getvalue()
        async with self._render:
            try:
                return await asyncio.to_thread(run)
            except ocr.Unprocessable as e:
                raise DeskError(str(e)) from None

    # -- Bestätigen und korrigieren --------------------------------------------
    def _sender(self, name: str | None, wrong: str | None, commit: bool) -> str | None:
        """Eingegebener Absender in der Schreibweise des Registers.

        Unterscheidet er sich vom bisherigen nur in der Schreibweise, gilt die neue. War er bisher als
        Alias dem falschen Absender zugeordnet, wird er davon gelöst."""
        if not name:
            return None
        inst = self.w.inst
        if name in inst.names():
            return name
        key, wrong_name = norm(name), inst.exact(wrong) or wrong
        for it in inst.items:
            if norm(it["name"]) != key:
                continue
            if it["name"] == wrong_name and it["name"] != name:
                if commit:
                    self.w.db.institution_update(it["id"], name, it["aliases"], it["roles"])
                    self.docs.rename_sender(it["name"], name)
                    inst.reload()
                return name
            return it["name"]
        owner = inst.exact(name)
        if owner and owner != wrong_name:
            return owner
        if commit:
            for it in inst.items if owner else []:
                if it["name"] == owner:
                    self.w.db.institution_update(it["id"], owner, [a for a in it["aliases"] if norm(a) != key],
                                                 it["roles"])
            self.w.db.institution_upsert(name, source="manual")
            inst.reload()
        return name

    def _target(self, d: dict, values: dict, path: str | None) -> str:
        """Zielpfad, ohne dass sich das Dokument selbst im Weg steht."""
        others = Index()
        stem = path.rsplit(".", 1)[0] if path else None
        others.files = {p: e for p, e in self.w.index.files.items() if not stem or p.rsplit(".", 1)[0] != stem}
        return place(_as_result(values), others, self.w.inst)

    def plan(self, doc_id, raw: dict) -> dict:
        """Was eine Korrektur bewirken würde. Ändert nichts."""
        d = self._get(doc_id)
        v = clean_fields(raw)
        v["institution"] = self._sender(v["institution"], d["data"].get("institution"), commit=False)
        rule = self.docs.delta(d["recognized"], v)
        return {"target": self._target(d, v, self.locate(d) if self._filed(d) else None),
                "rule": describe(rule) if rule else None}

    def _writable(self, d: dict) -> None:
        if self._filed(d) and not self.w.cfg.live:
            raise DeskError("Dieses Dokument ist schon abgelegt. Im Schattenmodus ändert der Ablagebiber daran nichts.")

    async def confirm(self, doc_id) -> dict:
        async with self.w.file_lock:
            d = self._get(doc_id)  # erst mit der Sperre: vorher kann es zurückgenommen worden sein
            self._writable(d)
            path = self.locate(d) if self._filed(d) else None
            if path:
                await self.w.storage.tags("unterlagen", path, remove=[REVIEW_TAG, DUP_TAG])
                await self._save_meta(path, {"bestaetigt": _now()})
                e = self.w.index.files[path]
                e["tags"] = [t for t in e.get("tags", []) if t.split("\n")[0] not in (REVIEW_TAG, DUP_TAG)]
        if not self._filed(d) and d["data"].get("institution"):
            self._sender(d["data"]["institution"], None, commit=True)
        self.docs.update(d["id"], status=CORRECTED if d["status"] == CORRECTED else OK, review=0,
                         target=path or d["target"])
        return self.view(self.docs.get(d["id"]))

    async def _save_meta(self, path: str, extra: dict) -> None:
        e = self.w.index.files[path]
        meta = json.dumps(_meta(e) | extra, ensure_ascii=False)
        await self.w.storage.set_xattrs("unterlagen", path, {X_META: meta})
        e["meta"] = meta

    async def correct(self, doc_id, raw: dict, learn: bool = True) -> dict:
        """Werte übernehmen, abgelegte Datei umziehen und auf Wunsch eine Regel lernen."""
        v = clean_fields(raw)
        async with self.w.file_lock:
            d = self._get(doc_id)
            self._writable(d)
            before = d["data"].get("institution")
            path = self._need_path(d) if self._filed(d) else None
            v["institution"] = self._sender(v["institution"], before, commit=False)
            target = self._target(d, v, path)
            changes = {}
            if path:
                target, sha = await self._refile(path, target, v)
                changes["sha256"] = sha
            # Erst wenn die Datei umgezogen ist, lernt das Register und zählt die Korrektur.
            self._sender(v["institution"], before, commit=True)
            if path and v["institution"] != before:
                if v["institution"]:
                    self.w.db.institution_bump(v["institution"])
                if before:
                    self.w.db.institution_unbump(before)
                self.w.inst.reload()
            rule = self.docs.learn(d["recognized"], v) if learn else None
            self.docs.update(d["id"], data=v, target=target, status=CORRECTED, review=0, **changes)
        self.w.db.x("UPDATE runs SET target=?, doc_type=?, folder=?, institution=?, personen=? WHERE doc_id=?",
                    (target, v["doc_type"], taxonomy.folder_for(v["doc_type"]), v["institution"],
                     json.dumps(v["personen"], ensure_ascii=False), d["id"]))
        return self.view(self.docs.get(d["id"])) | {"rule": describe(rule) if rule else None}

    async def _refile(self, path: str, target: str, v: dict) -> tuple[str, str]:
        data = await self.w.storage.read("unterlagen", path)
        sha = dedup.sha256(data)
        e = self.w.index.files[path]
        # Tags frisch lesen: von Hand gesetzte bleiben erhalten.
        tags = await self.w.storage.tags("unterlagen", path)
        managed = {*household.PERSONEN, STEUER_TAG, REVIEW_TAG, DUP_TAG}
        new = [*v["personen"], *([STEUER_TAG] if v["steuer"] and self.w.cfg.tax_tag else []),
               *(t for t in tags if t.split("\n")[0] not in managed)]
        extra = {"bestaetigt": _now(), "doc_type": v["doc_type"], "personen": v["personen"]}
        if target == path:
            await self.w.storage.tags("unterlagen", path, add=[t for t in new if t not in tags],
                                      remove=[t for t in tags if t not in new])
            await self._save_meta(path, extra)
            e["tags"] = new
            return path, sha
        xattrs = {X_SHA: sha, X_META: json.dumps(_meta(e) | extra, ensure_ascii=False)}
        if e.get("phash"):
            xattrs[X_PHASH] = e["phash"]
        return await self.w.refile(path, target, data, new, xattrs), sha

    # -- Zurücknehmen ------------------------------------------------------------
    async def undo(self, doc_id) -> dict:
        """Abgelegtes Dokument zurück in den Eingang; es wartet dort, bis es freigegeben wird.

        Fotos und Office-Dateien kommen als Original zurück. Bei PDFs ist es die abgelegte, durchsuchbare
        Fassung; das ursprüngliche PDF liegt weiter im Papierkorb."""
        st = self.w.storage
        async with self.w.file_lock:
            d = self._get(doc_id)
            self._writable(d)
            if not self.view(d)["can_undo"]:
                raise DeskError("Das lässt sich hier nicht zurücknehmen. Bitte die Datei von Hand verschieben.")
            pdf_path = self._need_path(d)
            pdf = await st.read("unterlagen", pdf_path)
            pdf_sha = dedup.sha256(pdf)
            back, comp, xattrs = pdf, None, {}
            ext = PurePosixPath(d["file"]).suffix
            if ext.lower() != ".pdf":
                comp = pdf_path.rsplit(".", 1)[0] + ext.lower()
                if comp not in self.w.index.files:
                    raise DeskError("Das Original liegt nicht mehr neben dem PDF")
                back = await st.read("unterlagen", comp)
                if dedup.sha256(back) != d["source_sha256"]:
                    raise DeskError("Das Original neben dem PDF wurde verändert")
                if pdf_sha != d["sha256"]:
                    raise DeskError("Das PDF wurde nach dem Ablegen verändert. Die Änderungen gingen verloren.")
                # Das PDF ist aus genau diesem Original entstanden. Der Verweis hält das Paar zusammen und
                # ist der Nachweis, den die Ablage vor dem Papierkorb verlangt.
                xattrs = {X_META: json.dumps({"source_sha256": pdf_sha})}
            back_sha = dedup.sha256(back)
            w = await st.write("inbox", d["file"], back, [], xattrs)
            final = w["path"]
            self.w.pipe.held.add(final, len(back), "Von dir zurückgenommen")
            if w.get("sha256") != back_sha:
                raise DeskError("Die Kopie im Eingang ist fehlerhaft. Die Ablage blieb unverändert.")
            keep = [{"root": "inbox", "path": final, "sha256": back_sha}]
            gone = await st.delete("unterlagen", pdf_path, expect_sha256=pdf_sha, keep_copies=keep)
            if not gone.get("deleted"):
                raise DeskError(f"Im Eingang liegt jetzt eine Kopie, die Ablage blieb unverändert: {gone.get('reason')}")
            self.w.index.remove(pdf_path)
            if comp:
                gone = await st.delete("unterlagen", comp, expect_sha256=back_sha, keep_copies=keep)
                if gone.get("deleted"):
                    self.w.index.remove(comp)
                else:
                    self.w.db.error(comp, "Companion", f"Original blieb in der Ablage: {gone.get('reason')}")
            self.docs.update(d["id"], status=UNDONE, review=0)
            if d["data"].get("institution"):
                self.w.db.institution_unbump(d["data"]["institution"])
                self.w.inst.reload()
        return self.view(self.docs.get(d["id"])) | {"inbox": final}

    # -- Hochladen ---------------------------------------------------------------
    async def upload(self, name: str, data: bytes) -> dict:
        name = taxonomy.sanitize_readable(PurePosixPath(str(name or "").replace("\\", "/")).name).lstrip("._ ")
        p = PurePosixPath(name)
        ext = p.suffix.lower()
        if not data:
            raise DeskError("Die Datei ist leer")
        if ext not in ocr.SUPPORTED or not p.stem:
            raise DeskError("Dieses Format wird nicht unterstützt")
        if ext in ocr.OFFICE_EXT and self.w.cfg.storage == "local":
            raise DeskError("Office-Dateien gehen nicht mit dem lokalen Ordner. Bitte als PDF speichern.")
        stem = p.stem.encode("utf-8")[:180].decode("utf-8", "ignore").strip() or "Upload"
        w = await self.w.storage.write("inbox", stem + ext, data, [], {})
        if w.get("sha256") != dedup.sha256(data):
            raise DeskError("Die Übertragung ist fehlgeschlagen, bitte noch einmal versuchen")
        self.w.tick_now.set()
        return {"path": w["path"]}

    # -- Einrichtung prüfen --------------------------------------------------------
    async def check(self) -> list[dict]:
        """Ablage und Sprachmodell wirklich ansprechen. Die Probefrage enthält keine Dokumente."""
        out = []

        def add(name: str, ok: bool, text: str, hint: str = "") -> None:
            out.append({"name": name, "ok": ok, "text": text, "hint": "" if ok else hint})

        try:
            await self.w.storage.health()
            n = len(await self.w.storage.list("inbox", with_meta=False))
            add("Ablage", True, f"Verbunden. Im Eingang: {n}")
        except Exception as e:
            add("Ablage", False, str(e)[:200], {
                "local": "Prüfe local_inbox und local_archive. Beide müssen unter /share oder /media liegen.",
                "google_drive": "Verbinde Google Drive weiter unten auf dieser Seite.",
                "onedrive": "Verbinde OneDrive weiter unten auf dieser Seite.",
                "mac_bridge": "Prüfe bridge_url und bridge_token und ob der Mac läuft.",
                "windows_bridge": "Prüfe bridge_url und bridge_token und ob der PC läuft."}[self.w.cfg.storage])
        t0 = time.monotonic()
        try:
            await asyncio.wait_for(self.w.llm.chat_json(
                "Antworte nur mit JSON.", "Verbindungstest: Setze bereit auf true.",
                {"type": "object", "properties": {"bereit": {"type": "boolean"}}, "required": ["bereit"]}, retries=0), 55)
            add("Sprachmodell", True, f"{self.w.cfg.llm_model} antwortet in {time.monotonic() - t0:.1f} s")
        except asyncio.TimeoutError:
            add("Sprachmodell", False, "Keine Antwort nach 55 Sekunden",
                "Lokale Modelle laden beim ersten Mal lange. Versuche es gleich noch einmal.")
        except Exception as e:
            t = str(e)
            hint = "Prüfe llm_base_url, llm_model und die Internetverbindung."
            if "HTTP 401" in t or "HTTP 403" in t:
                hint = "Der Anbieter lehnt den Schlüssel ab. Prüfe llm_api_key."
            elif "HTTP 404" in t:
                hint = "Prüfe den Modellnamen (llm_model) und die Adresse (llm_base_url)."
            elif "HTTP 429" in t:
                hint = "Beim Anbieter ist das Kontingent erschöpft oder kein Guthaben hinterlegt."
            elif "Token-Grenze" in t:
                hint = "Erhöhe llm_monthly_token_limit oder warte auf den nächsten Monat."
            add("Sprachmodell", False, t[:200], hint)
        n = len(household.PERSONEN)
        add("Haushalt", n > 0, f"Personen: {n}" if n else "Keine Personen eingetragen",
            "Ohne Personen vergibt der Ablagebiber keine Personen-Tags. Trage sie unter household ein.")
        if out[0]["ok"] and out[1]["ok"]:
            self.w.recheck()
        return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _meta(entry: dict) -> dict:
    try:
        m = json.loads(entry.get("meta") or "{}")
        return m if isinstance(m, dict) else {}
    except ValueError:
        return {}
