"""Verarbeitung eines Eingangsdokuments von Anfang bis Ende.

Schreibende Schritte (Ablegen, Löschen) laufen nur im Modus ``live``. Im Modus
``shadow`` entsteht ein Vorschlag, der im Panel und in ``runs`` sichtbar ist.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import PurePosixPath

from . import dedup, ocr
from .storage import XATTR_PREFIX, StorageError
from .classifier import Classification, Classifier
from .config import Config
from .db import DB
from .documents import Documents
from .institutions import Institutions
from .taxonomy import build_filename, folder_name, parse_filename, target_folder

log = logging.getLogger(__name__)

X_SHA = XATTR_PREFIX + "sha256"
X_PHASH = XATTR_PREFIX + "phash"
X_META = XATTR_PREFIX + "meta"
STEUER_TAG = "Steuer"
DUP_TAG = "Duplikat?"
REVIEW_TAG = "Prüfen"  # unsichere Einordnung, bitte kurz prüfen (Tag entfernen = ok)


@dataclass
class Outcome:
    file: str
    outcome: str  # sorted | proposed | duplicate | unprocessable | retry | kept
    target: str | None = None
    detail: str = ""
    classification: dict | None = None
    timings: dict = field(default_factory=dict)
    doc_id: int | None = None  # Eintrag in documents, zum Korrigieren im Panel


OFFICE_MAX_ATTEMPTS = 4


class Held:
    """Dateien, die abgelegt wurden, deren Original aber nicht gesichert ist.

    Sie bleiben im Eingang und werden nicht erneut verarbeitet, bis sich die Datei ändert
    (andere Größe) oder der Eintrag im Panel freigegeben wird (POST /api/held/release,
    dann neue Verarbeitung; das schon abgelegte PDF bekommt dabei ggf. ein Duplikat-Tag).
    Auch vom Nutzer zurückgenommene Dokumente warten hier. Persistiert in ``meta``."""

    def __init__(self, db: DB) -> None:
        self.db = db
        self.items: dict[str, dict] = dict(db.meta_get("held", {}) or {})

    def key(self, path: str, size) -> str:
        return f"{path}|{size}"

    def add(self, path: str, size, reason: str) -> None:
        self.items[self.key(path, size)] = {"path": path, "reason": reason, "ts": time.time()}
        self.db.meta_set("held", self.items)

    def contains(self, path: str, size) -> bool:
        return self.key(path, size) in self.items

    def release(self, path: str) -> int:
        drop = [k for k, v in self.items.items() if v.get("path") == path]
        for k in drop:
            del self.items[k]
        self.db.meta_set("held", self.items)
        return len(drop)


class Index:
    """In-Memory-Index der Unterlagen (Quelle der Wahrheit bleibt das Filesystem)."""

    def __init__(self) -> None:
        self.files: dict[str, dict] = {}
        self.by_sha: dict[str, str] = {}
        self.by_content: dict[str, str] = {}  # nur exakte Dateiprüfsumme (kein source_sha256)
        self.built_at = 0.0

    def load(self, files: list[dict]) -> None:
        self.files = {}
        self.by_sha = {}
        self.by_content = {}
        for f in files:
            self.add(f["path"], f)
        self.built_at = time.time()

    def add(self, path: str, meta: dict) -> None:
        x = meta.get("xattrs") or {}
        entry = {"sha256": x.get(X_SHA) or meta.get("sha256"), "phash": x.get(X_PHASH),
                 "meta": x.get(X_META), "tags": meta.get("tags", []), "size": meta.get("size"),
                 "source_sha256": None, "package": bool(meta.get("package"))}
        if entry["meta"]:
            try:
                entry["source_sha256"] = json.loads(entry["meta"]).get("source_sha256")
            except Exception:
                pass
        self.files[path] = entry
        if entry["sha256"]:
            self.by_content[entry["sha256"]] = path
        for s in (entry["sha256"], entry["source_sha256"]):
            if s:
                self.by_sha[s] = path

    def remove(self, path: str) -> None:
        e = self.files.pop(path, None)
        if e:
            for s in (e.get("sha256"), e.get("source_sha256")):
                if s and self.by_sha.get(s) == path:
                    del self.by_sha[s]
            if e.get("sha256") and self.by_content.get(e["sha256"]) == path:
                del self.by_content[e["sha256"]]

    def unique_path(self, folder: str, filename: str) -> str:
        stem, ext = filename.rsplit(".", 1)
        cand = f"{folder}/{filename}"
        n = 2
        lower = {p.lower() for p in self.files}  # APFS ist case-insensitiv
        while cand.lower() in lower:
            cand = f"{folder}/{stem} ({n}).{ext}"
            n += 1
        return cand


def place(clf: Classification, index: "Index", inst: Institutions) -> str:
    """Freier Zielpfad für dieses Ergebnis."""
    folder = reuse_contract_folder(
        target_folder(clf.doc_type, clf.personen, clf.institution, clf.doc_date, clf.periode),
        clf.institution, index, inst)
    return index.unique_path(folder, build_filename(clf.doc_type, clf.personen, clf.institution, clf.periode,
                                                    clf.doc_date, kurzname=clf.kurzname))


def reuse_contract_folder(folder: str, institution: str | None, index: "Index", inst: Institutions) -> str:
    """Unter Verträge einen vorhandenen Ordner desselben Absenders wiederverwenden.

    Gleich ist ein Ordner, wenn sein Name im Register auf dieselbe Institution zeigt oder
    unscharf sehr ähnlich ist (>= 90). Sonst bleibt der neue Ordner."""
    contracts = folder_name("Verträge")
    if not folder.startswith(contracts + "/") or not institution:
        return folder
    sub = folder.split("/", 1)[1]
    existing = {p.split("/")[1] for p in index.files if p.startswith(contracts + "/") and p.count("/") >= 2}
    if sub in existing or not existing:
        return folder
    from .institutions import name_score, norm
    best, best_score = None, 0.0
    for e in sorted(existing):
        if inst.match(e).name == institution:
            return f"{contracts}/{e}"
        sc = name_score(norm(e), norm(institution))
        if sc > best_score:
            best, best_score = e, sc
    return f"{contracts}/{best}" if best and best_score >= 90 else folder


class Pipeline:
    def __init__(self, cfg: Config, db: DB, storage, classifier: Classifier,
                 institutions: Institutions, index: Index, docs: Documents | None = None):
        self.cfg = cfg
        self.db = db
        self.storage = storage
        self.clf = classifier
        self.inst = institutions
        self.index = index
        self.held = Held(db)
        self.docs = docs or Documents(db, institutions, cfg.tax_tag)
        classifier.learned = self.docs
        self.office_failures: dict[str, int] = {}

    # ------------------------------------------------------------------
    async def process(self, f: dict) -> Outcome:
        """Ein Dokument: lesen, Duplikat L1, wandeln, OCR, Duplikat L2, einordnen, ablegen.

        Reihenfolge im Live-Modus ist sicherheitsrelevant: erst schreiben und Prüfsumme
        vergleichen, dann (mit Nachweis der Kopie) die Eingangsdatei löschen."""
        path = f["path"]
        t0 = time.monotonic()
        ext = "." + path.rsplit(".", 1)[-1].lower() if "." in path else ""
        if ext not in ocr.SUPPORTED:
            return await self._unprocessable(path, f"Format {ext or '(ohne Endung)'} nicht unterstützt")
        package = bool(f.get("package"))
        companion: bytes | None = None
        src_ext = ext
        if package:
            # Paket bzw. Google-Dokument: nicht byteweise lesen, direkt als PDF exportieren.
            if ext not in ocr.OFFICE_EXT:
                return await self._unprocessable(path, "Ordner werden nicht verarbeitet")
            try:
                data = await self.storage.convert_office("inbox", path)
            except StorageError as e:
                if e.status == 409:
                    return Outcome(path, "retry", detail="Die Datei wird noch geladen")
                return await self._office_failed(path, e)
            ext = ".pdf"
            # Ein Paket hat keine Datei-Prüfsumme; der Export dient nur als Kennung (WAL).
            sha = dedup.sha256(data)
            # Das Paket selbst wird nach dem PDF per /v1/move daneben abgelegt .
        else:
            try:
                data = await self.storage.read("inbox", path)
            except StorageError as e:
                if e.status == 409:
                    return Outcome(path, "retry", detail="Die Datei wird noch geladen")
                raise
            sha = dedup.sha256(data)

            # L1: identische Datei schon abgelegt? Einziger Fall, in dem automatisch gelöscht wird.
            known = self.index.by_sha.get(sha)
            if known and ext not in ocr.PDF_EXT:
                # Bild/Office nur löschen, wenn das Original selbst (inhaltsgleich) abgelegt ist,
                # nicht schon, weil ein daraus erzeugtes PDF existiert.
                known = self.index.by_content.get(sha)
            if known and (self.index.files.get(known) or {}).get("sha256"):
                return await self._drop_duplicate(path, sha, known, "SHA-256 identisch")

            if ext in ocr.OFFICE_EXT:
                # Office: PDF-Export über die Ablage, das Original bleibt daneben liegen.
                try:
                    companion = data
                    data = await self.storage.convert_office("inbox", path)
                    ext = ".pdf"
                except StorageError as e:
                    return await self._office_failed(path, e)
            elif ext in ocr.IMAGE_EXT:
                # Bild: das Original bleibt als Companion neben dem PDF erhalten.
                companion = data

        t_ocr = time.monotonic()
        try:
            res = await ocr.process(data, ext, self.cfg.ocr_languages)
        except ocr.Unprocessable as e:
            return await self._unprocessable(path, str(e))
        ocr_s = time.monotonic() - t_ocr
        if len("".join(res.page_texts).strip()) < 15:
            return await self._unprocessable(path, "Kein Text erkennbar (leere oder unlesbare Seiten)")

        # L2: pHash-Vorfilter + Textvergleich. Nie automatisch löschen, nur markieren.
        img = await asyncio.to_thread(ocr.render_page, res.pdf, 0, 1.0)
        rotations = dedup.phash_rotations(img)
        dup = await self._phash_check(rotations, res.text)

        t_llm = time.monotonic()
        key = f"paket:{path}|{f.get('size')}|{f.get('mtime')}" if package else sha
        # Im Panel schon bestätigt oder korrigiert (Schattenmodus): diese Werte gelten, ohne Modell.
        confirmed = self.docs.confirmed(key)
        clf = confirmed or await self.clf.classify(
            res.page_texts, await asyncio.to_thread(ocr.page_sizes, res.pdf), pdf=res.pdf)
        llm_s = time.monotonic() - t_llm

        detail = ""
        if dup:
            cand_date = parse_filename(PurePosixPath(dup).name).get("date")
            same = " + Datum" if cand_date and clf.doc_date == cand_date else ""
            detail = f"Mögliches Duplikat von {dup} (pHash + Text{same}), Tag „{DUP_TAG}“ gesetzt"

        target = place(clf, self.index, self.inst)
        tags = list(clf.personen) + [self.cfg.finder_tag_version]
        if clf.steuer:
            tags.append(STEUER_TAG)
        if dup:
            tags.append(DUP_TAG)
        if clf.needs_review:
            tags.append(REVIEW_TAG)
        meta = {
            "processed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "konfidenz": clf.confidence, "model_used": clf.model, "route": clf.route, "attempts": 2 if clf.escalated else 1,
            "source_sha256": None if package else sha, "source_name": PurePosixPath(path).name,
            "personen": clf.personen, "doc_type": clf.doc_type, "prompt": self.clf_prompt_version(),
            "pipeline": "ablagebiber",
        }
        if dup:
            meta["duplikat_von"] = dup
        if confirmed:
            meta["bestaetigt"] = meta["processed_at"]
        stored_sha = dedup.sha256(res.pdf)
        xattrs = {X_SHA: stored_sha, X_PHASH: rotations[0], X_META: json.dumps(meta, ensure_ascii=False)}
        timings = {"ocr_s": round(ocr_s, 2), "llm_s": round(llm_s, 2), "total_s": round(time.monotonic() - t0, 2)}
        cdict = _cdict(clf)

        def done(outcome: str, final: str, detail: str) -> Outcome:
            doc_id = self.docs.record(key, clf, file=path, target=final, sha256=stored_sha,
                                      source_sha256=None if package else sha, mode=self.cfg.mode, outcome=outcome,
                                      package=package, duplicate=bool(dup))
            self.db.run(file=path, target=final, doc_type=clf.doc_type, folder=clf.folder,
                        institution=clf.institution, personen=clf.personen, confidence=clf.confidence,
                        escalated=int(clf.escalated), model=clf.model, ocr_s=ocr_s, llm_s=llm_s,
                        total_s=timings["total_s"], mode=self.cfg.mode, outcome=outcome, doc_id=doc_id)
            return Outcome(path, outcome, final, detail, cdict, timings, doc_id)

        if not self.cfg.live:
            return done("proposed", target, "; ".join(
                x for x in ("Schattenmodus: nichts geschrieben", detail) if x))

        # --- live: ablegen, prüfen, dann Eingang löschen ---------------
        self.db.wal_begin(sha, path, "write", target)
        written = await self.storage.write("unterlagen", target, res.pdf, tags, xattrs)
        final = written.get("path", target)
        if written.get("sha256") != stored_sha:
            raise RuntimeError(f"Prüfsumme nach dem Schreiben weicht ab: {final}")
        if not written.get("tags_ok", False):
            self.db.error(final, "TagReadBack", "Finder-Tags nach dem Schreiben nicht bestätigt")
        self.index.add(final, {"path": final, "xattrs": xattrs, "tags": tags, "size": len(res.pdf)})
        comp_path = final.rsplit(".", 1)[0] + src_ext
        comp_x = {X_SHA: sha, X_META: json.dumps(meta, ensure_ascii=False)}
        hold_reason = ""
        if package:
            try:
                mv = await self.storage.move("inbox", path, "unterlagen", comp_path, tags,
                                            {X_META: comp_x[X_META]})
                self.index.add(mv["path"], {"path": mv["path"], "xattrs": {X_META: comp_x[X_META]},
                                            "tags": tags, "package": True})
            except Exception as e:
                hold_reason = f"iWork-Paket nicht neben dem PDF abgelegt: {e}"
        elif companion is not None:
            try:
                cw = await self.storage.write("unterlagen", comp_path, companion, tags, comp_x)
                if cw.get("sha256") != sha:
                    hold_reason = f"Prüfsumme des Originals weicht ab: {cw.get('path', comp_path)}"
                else:
                    self.index.add(cw["path"], {"path": cw["path"], "xattrs": comp_x, "tags": tags,
                                                "size": len(companion)})
            except Exception as e:
                hold_reason = f"Original nicht neben dem PDF abgelegt: {e}"
        if hold_reason or package:
            if hold_reason:
                # Ohne gesichertes Original bleibt der Eingang unangetastet.
                self.db.error(path, "Companion", hold_reason)
                self.held.add(path, f.get("size"), hold_reason)
                outcome, detail = "kept", "; ".join(
                    x for x in (f"Abgelegt als {final}, Original bleibt im Eingang: {hold_reason}", detail) if x)
            else:
                outcome = "sorted"
            if clf.institution:
                self.inst.learn(clf.institution, clf.institution_raw)
            return done(outcome, final, detail)
        # WAL: tatsächlicher Ablagepfad und seine Prüfsumme für eine sichere Wiederaufnahme
        self.db.wal_begin(sha, path, "delete", final, stored_sha)
        res_del = await self.storage.delete("inbox", path, expect_sha256=sha,
                                           keep_copies=[{"root": "unterlagen", "path": final, "sha256": stored_sha}])
        self.db.wal_end(sha)
        if clf.institution:
            self.inst.learn(clf.institution, clf.institution_raw)
        outcome = "sorted"
        if not res_del.get("deleted"):
            outcome = "kept"
            why = res_del.get("reason") or "unbekannt"
            self.db.error(path, "DeleteRefused", f"Eingang nicht gelöscht ({why}); abgelegt als {final}")
            detail = "; ".join(x for x in (f"Abgelegt, Eingang aber nicht gelöscht: {why}", detail) if x)
        return done(outcome, final, detail)

    def clf_prompt_version(self) -> str:
        from .classifier import PROMPT_VERSION
        return PROMPT_VERSION

    # ------------------------------------------------------------------
    async def _phash_check(self, rotations: list[str], text: str) -> str | None:
        cands = dedup.phash_candidates(rotations, self.index.files, self.cfg.dedup_phash_max_distance)
        for _, cpath in cands:
            try:
                cdata = await self.storage.read("unterlagen", cpath)
                ctext = "\n\n".join(f"--- Seite {i + 1} ---\n{t.strip()}"
                                    for i, t in enumerate(await asyncio.to_thread(ocr.page_texts, cdata)))
            except Exception as e:
                log.info("Dedup-Kandidat nicht lesbar: %s", type(e).__name__)
                continue
            if dedup.text_similarity(text, ctext) >= self.cfg.dedup_text_similarity:
                return cpath
        return None

    async def _drop_duplicate(self, path: str, sha: str, known: str, why: str) -> Outcome:
        if not self.cfg.live:
            self.db.run(file=path, target=known, mode="shadow", outcome="duplicate")
            return Outcome(path, "duplicate", known, f"Schattenmodus, würde löschen: {why}")
        known_sha = (self.index.files.get(known) or {}).get("sha256")
        res = await self.storage.delete("inbox", path, expect_sha256=sha,
                                       keep_copies=[{"root": "unterlagen", "path": known, "sha256": known_sha}])
        if not res.get("deleted"):
            why = res.get("reason") or "unbekannt"
            if "Kopie fehlt" in why or "Prüfsumme der Kopie" in why:
                # Index veraltet -> Eintrag entfernen, beim nächsten Lauf normal weiterverarbeiten
                self.index.remove(known)
                return Outcome(path, "retry", known, f"Bekannte Kopie nicht bestätigt ({why}), Index korrigiert")
            return Outcome(path, "retry", known, f"Duplikat nicht gelöscht: {why}")
        self.db.run(file=path, target=known, mode="live", outcome="duplicate")
        return Outcome(path, "duplicate", known, why)

    async def _office_failed(self, path: str, e: StorageError) -> Outcome:
        """Zeitüberschreitung/Serverfehler beim Office-Export sind meist vorübergehend."""
        n = self.office_failures.get(path, 0) + 1
        self.office_failures[path] = n
        if (e.status >= 500 or e.status in (408, 429)) and n < OFFICE_MAX_ATTEMPTS:
            return Outcome(path, "retry", detail=f"Office-Export fehlgeschlagen (Versuch {n}): {e}")
        self.office_failures.pop(path, None)
        return await self._unprocessable(path, f"Office-Export fehlgeschlagen: {e}")

    async def _unprocessable(self, path: str, why: str) -> Outcome:
        self.db.error(path, "Unprocessable", why)
        if self.cfg.live:
            try:
                await self.storage.tags("inbox", path, add=[self.cfg.unprocessable_tag])
            except StorageError as e:
                log.warning("Tag „%s“ nicht gesetzt: %s", self.cfg.unprocessable_tag, e)
        self.db.run(file=path, mode=self.cfg.mode, outcome="unprocessable")
        return Outcome(path, "unprocessable", None, why)


def _cdict(c: Classification) -> dict:
    d = asdict(c)
    d["doc_date"] = c.doc_date.isoformat() if c.doc_date else None
    return d
