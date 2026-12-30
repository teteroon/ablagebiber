"""Worker-Schleife: ein Prozess, ein Tick alle ``poll_interval_s`` Sekunden.

Phasen je Tick
A) Eingang: stabile Dateien nacheinander verarbeiten
B) Sonstiges-Reprocess (höchstens 2 je Tick, Cooldown über das meta-Attribut)
C) Status an HA (Sensoren) und ins Panel
D) Index-Pflege: fehlende pHashes nachtragen (höchstens 10 je Tick)
E) Leere Ordner im Eingang aufräumen (nur live)

Verhalten bei Ausfall
- Ablage nicht erreichbar: Tick überspringen, Status „offline“, nach 15 min Meldung.
- Sprachmodell nicht erreichbar oder Token-Grenze erreicht: Datei bleibt im Eingang.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from datetime import datetime, timezone

from . import ocr
from . import storage
from .storage import XATTR_PREFIX, StorageError
from .classifier import Classifier, PROMPT_VERSION
from .config import DATA_DIR, Config
from .db import DB
from .desk import Desk
from .documents import CORRECTED, OK, OPEN, Documents
from .institutions import Institutions
from .llm import LLM, LLMError, TokenBudget
from .pipeline import DUP_TAG, REVIEW_TAG, X_META, X_PHASH, X_SHA, Index, Pipeline, place
from . import dedup, household, taxonomy
from .ha import HA

log = logging.getLogger(__name__)
VERSION = "1.2.1"
MAX_ATTEMPTS = 5  # danach bleibt die Datei liegen, bis sie im Panel freigegeben wird
MAX_CRASHES = 2


class Worker:
    def __init__(self, cfg: Config, db: DB):
        self.cfg = cfg
        self.db = db
        household.configure(cfg.family_name, cfg.household)
        taxonomy.set_folder_names(cfg.folder_names())
        self.storage = storage.create(cfg, DATA_DIR)
        self.budget = TokenBudget(db, cfg.llm_monthly_token_limit)
        self.llm = LLM(cfg.llm_provider, cfg.llm_api_key, cfg.llm_model, cfg.llm_base_url, cfg.llm_num_ctx,
                       cfg.llm_timeout_s, on_usage=self.budget.add, blocked=self.budget.exhausted)
        self.inst = Institutions(db)
        self.clf = Classifier(self.llm, self.inst, cfg.confidence_threshold, cfg.person_min_sources,
                              cfg.llm_escalation_model, cfg.llm_review_model, cfg.sonstiges_threshold,
                              extra_rules=cfg.extra_rules, send_images=cfg.send_images, tax_tag=cfg.tax_tag)
        self.index = Index()
        self.docs = Documents(db, self.inst, cfg.tax_tag)
        self.pipe = Pipeline(cfg, db, self.storage, self.clf, self.inst, self.index, self.docs)
        # Wer Dateien in der Ablage umzieht oder den Index neu aufbaut, hält diese Sperre.
        self.file_lock = asyncio.Lock()
        self.desk = Desk(self)
        self.ha = HA(cfg.sensors, cfg.notify_service)
        self.paused = bool(db.meta_get("paused", False))
        self.tick_now = asyncio.Event()
        self.state = "start"
        self.current: str | None = None
        self.queue: list[str] = []
        self.last_tick: float = 0
        self.offline_since: float | None = None
        self.storage_ok = False
        self.llm_ok = False
        self.recent: list[dict] = []
        self.mqtt = None
        self._sizes: dict[str, tuple[int, float]] = {}
        self._attempts: dict[str, tuple[int, float]] = {}
        self._llm_waits: dict[str, tuple[int, float]] = {}  # Ausfälle des Modells, zählen nicht als Fehlversuch
        self._shadow_seen: set[str] = set(db.meta_get("shadow_seen", []))
        self._placeholder_since: dict[str, float] = {}
        self.last_error = ""
        self._count_crash()
        self._llm_checked = 0.0
        self._cleaned = 0.0
        # Nach geänderten Regeln, Personen, Ordnern oder Modell im Schattenmodus neu bewerten.
        fingerprint = hashlib.sha256(json.dumps(
            [cfg.family_name, cfg.household, cfg.extra_rules, cfg.folder_names(), cfg.llm_model, PROMPT_VERSION],
            sort_keys=True, default=str).encode()).hexdigest()
        if db.meta_get("shadow_fingerprint") != fingerprint:
            self._shadow_seen.clear()
            db.meta_set("shadow_seen", [])
            db.meta_set("shadow_fingerprint", fingerprint)

    # ------------------------------------------------------------------
    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        try:
            from .mqtt import MQTT
            self.mqtt = MQTT(self.handle_command)
            if not await self.mqtt.start():
                self.mqtt = None
                log.info("MQTT nicht verfügbar, Sensoren über die REST-API")
        except Exception as e:
            self.mqtt = None
            log.warning("MQTT-Start fehlgeschlagen: %s", e)
        log.info("Ablagebiber %s startet (Modus %s, Ablage %s, Modell %s)", VERSION, self.cfg.mode,
                 self.cfg.storage, self.cfg.llm_model)
        while True:
            try:
                await self.tick()
            except Exception as e:  # nie sterben
                log.exception("Tick-Fehler: %s", e)
                self.db.error("", type(e).__name__, str(e))
            try:
                await asyncio.wait_for(self.tick_now.wait(), timeout=self.cfg.poll_interval_s)
            except asyncio.TimeoutError:
                pass
            self.tick_now.clear()

    async def tick(self) -> None:
        """Ein Durchlauf. Die Sperren (Ablage, Pause, LLM) kommen
        vor jeder Verarbeitung; ist eine aktiv, bleibt der Eingang unangetastet."""
        self.last_tick = time.time()
        if not await self._check_backends():
            await self._publish()
            return
        if not self.index.files or time.time() - self.index.built_at > 6 * 3600:
            await self._build_index()
            self._wal_pending = True
        if self.paused:
            self.state = "pausiert"
            await self._publish()
            return
        if getattr(self, "_wal_pending", False):
            # Erst nach der Pause-Sperre wiederaufnehmen.
            await self._recover_wal()
            self._wal_pending = False
        if not self.llm_ok:
            # Ohne LLM nichts anfassen: Dokumente bleiben im Eingang
            self.state = "Token-Grenze erreicht" if self.budget.exhausted() else "LLM nicht bereit"
            await self.ha.notify("llm_offline", "Ablagebiber", f"{self.state}. Dokumente warten im Eingang.", 6 * 3600)
            await self._publish()
            return
        busy = await self._phase_inbox()
        await self._phase_sonstiges()
        await self._phase_index_maintenance()
        if self.cfg.live and (busy or time.time() - self._cleaned > 600):
            self._cleaned = time.time()
            try:
                await self.storage.cleanup("inbox")
            except StorageError as e:
                log.debug("Cleanup: %s", e)
        self.state = "bereit"
        await self._publish()

    # ------------------------------------------------------------------
    async def _check_backends(self) -> bool:
        """Ablage und Sprachmodell unabhängig prüfen; der letzte Fehler steht im Panel."""
        problems = []
        try:
            await self.storage.health()
            self.storage_ok = True
            self.offline_since = None
        except Exception as e:
            self.storage_ok = False
            self.offline_since = self.offline_since or time.time()
            self.state = "Ablage nicht erreichbar"
            problems.append(f"Ablage: {e}")
            log.warning("Ablage nicht erreichbar: %s", e)
            if time.time() - self.offline_since > 900:
                await self.ha.notify("storage_offline", "Ablagebiber",
                                     "Die Ablage ist seit über 15 Minuten nicht erreichbar.", 6 * 3600)
        if self.budget.exhausted():
            self.llm_ok, self._llm_checked = False, 0.0
        elif not (self.llm_ok and time.time() - self._llm_checked < 600):
            try:
                models = [str(m) for m in await self.llm.available_models()]
                name = self.cfg.llm_model
                # Manche Dienste melden Namen mit Vorsilbe („models/…“) oder Tag („:latest“).
                self.llm_ok = not models or any(name in (m, m.split(":")[0], m.split("/")[-1]) for m in models)
                self._llm_checked = time.time()
                if not self.llm_ok:
                    log.warning("Modell %s wird vom Anbieter nicht angeboten", name)
                    problems.append(f"Modell „{name}“ wird vom Anbieter nicht angeboten")
            except Exception as e:
                self.llm_ok = False
                problems.append(f"Sprachmodell: {e}")
                log.warning("LLM nicht erreichbar: %s", e)
        error = " · ".join(problems)[:300]
        if error and error != self.last_error:
            self.db.error("", "Verbindung", error)
        if error or not self.llm_ok or not self.storage_ok:
            self.last_error = error or self.last_error
        else:
            self.last_error = ""
        return self.storage_ok

    async def _build_index(self) -> None:
        async with self.file_lock:
            await self._read_archive()
            self._sync_review()

    def _sync_review(self) -> None:
        """„Prüfen“ von Hand in der Ablage entfernt: gilt als bestätigt. Verschobene Dateien nachführen."""
        if not self.cfg.live:
            return
        for d in self.docs.review(limit=100000):
            path = self.desk.locate(d) if d["mode"] == "live" else None
            if not path:
                continue
            tags = {t.split("\n")[0] for t in self.index.files[path].get("tags") or []}
            done = not tags & {REVIEW_TAG, DUP_TAG}
            self.docs.update(d["id"], target=path, status=OK if done else OPEN, review=int(not done))

    async def _read_archive(self) -> None:
        # Fehlende Prüfsummen nur im Live-Modus nachtragen lassen (Schattenmodus schreibt nichts).
        files = await self.storage.list("unterlagen", with_meta=True, fill_sha=self.cfg.live)
        self.index.load([f for f in files if f["path"].lower().endswith(tuple(ocr.SUPPORTED))])
        log.info("Index: %s Dateien in Unterlagen", len(self.index.files))
        n = self.clf.memory.build(self.index.files.keys(), self.inst)
        log.info("Ablage-Gedächtnis: %s Zuordnungen Ordner/Absender", n)

    async def _recover_wal(self) -> None:
        """Abgebrochene Verarbeitung abschließen, nur im Live-Modus.

        Gelöscht wird nur bei Stufe ``delete`` und nur, wenn die Ablage unter dem gespeicherten
        Pfad mit genau der gespeicherten Prüfsumme existiert. Alles andere: Eintrag verwerfen,
        die Datei bleibt im Eingang und wird normal neu verarbeitet (L1 erkennt eine schon
        geschriebene Ablage über ``source_sha256``).
        """
        if not self.cfg.live:
            return
        for row in self.db.wal_pending():
            target, path, sha = row["target"], row["file"], row["sha256"]
            keep_sha = row["keep_sha256"]
            entry = self.index.files.get(target) if target else None
            if row["stage"] == "delete" and keep_sha and entry and entry.get("sha256") == keep_sha:
                try:
                    res = await self.storage.delete("inbox", path, expect_sha256=sha, keep_copies=[
                        {"root": "unterlagen", "path": target, "sha256": keep_sha}])
                    log.info("WAL-Recovery: %s", res)
                except StorageError as e:
                    log.info("WAL-Recovery: %s (neuer Versuch später)", type(e).__name__)
                    continue
            else:
                log.info("WAL-Eintrag verworfen (Stufe %s): Ablage nicht bestätigt", row["stage"])
            self.db.wal_end(sha)

    def _stable(self, f: dict) -> bool:
        """Datei gilt als stabil, wenn Größe in zwei Ticks gleich und mtime > 20 s alt ist.

        Liegt mtime deutlich in der Zukunft (falsche Uhr im Scanner), entscheidet nur die Größe."""
        key, size = f["path"], f.get("size", 0)
        prev = self._sizes.get(key)
        self._sizes[key] = (size, time.time())
        age = time.time() - f.get("mtime", 0)
        return bool(prev and prev[0] == size and (age > 20 or age < -300) and f.get("downloaded", True))

    def _backoff_ok(self, path: str) -> bool:
        for waits in (self._attempts, self._llm_waits):
            n, last = waits.get(path, (0, 0))
            if n and time.time() - last <= min(3600, 60 * (2 ** n)):
                return False
        return True

    @staticmethod
    def _bump(waits: dict[str, tuple[int, float]], path: str) -> int:
        n = waits.get(path, (0, 0))[0] + 1
        waits[path] = (n, time.time())
        return n

    async def _phase_inbox(self) -> bool:
        files = await self.storage.list("inbox", with_meta=False)
        candidates = []
        self._watch_placeholders(files)
        for f in files:
            if self.cfg.unprocessable_tag in (f.get("tags") or []):
                continue
            if self.pipe.held.contains(f["path"], f.get("size")):
                continue
            if not self.cfg.live and f["path"] + f"|{f.get('size')}" in self._shadow_seen:
                continue
            if self._stable(f) and self._backoff_ok(f["path"]):
                candidates.append(f)
        self.queue = [f["path"] for f in candidates]
        for f in candidates:
            if self.paused:
                break
            self.current = f["path"]
            self.state = "verarbeitet"
            await self._publish()
            if self._crashed(f):
                continue
            try:
                out = await self.pipe.process(f)
                if out.outcome in ("retry", "kept"):
                    # Zähler erst hier erhöhen (nicht vorher zurücksetzen), damit der Backoff wächst.
                    self._give_up(f, self._bump(self._attempts, f["path"]), out.detail)
                else:
                    self._attempts.pop(f["path"], None)
                self._llm_waits.pop(f["path"], None)
                if out.outcome != "retry":
                    self._remember(out.__dict__)
                    if not self.cfg.live:
                        self._shadow_seen.add(f["path"] + f"|{f.get('size')}")
                        self.db.meta_set("shadow_seen", sorted(self._shadow_seen)[-20000:])
                if out.outcome == "kept" and self.pipe.held.contains(f["path"], f.get("size")):
                    await self.ha.notify("held", "Ablagebiber: Original zurückgehalten",
                                         "Ein Dokument wurde abgelegt, das Original blieb aber im Eingang, "
                                         "weil es nicht gesichert werden konnte. Details im Ablagebiber-Panel.", 3600)
                if out.outcome in ("sorted", "proposed", "duplicate", "kept"):
                    c = out.classification or {}
                    # Keine Dateinamen, Personen oder Absender im HA-Ereignis.
                    await self.ha.event("ablagebiber_dokument", {
                        "ergebnis": out.outcome, "typ": c.get("doc_type"), "ordner": c.get("folder"),
                        "steuer": c.get("steuer"), "pruefen": c.get("needs_review"),
                        "konfidenz": c.get("confidence"), "modus": self.cfg.mode})
                if out.outcome == "unprocessable":
                    await self.ha.notify("unprocessable", "Ablagebiber: Dokument nicht verarbeitbar",
                                         "Ein Dokument im Eingang lässt sich nicht verarbeiten. "
                                         "Details im Ablagebiber-Panel.", 600)
                # Dateinamen (Personen, Absender) nur auf DEBUG.
                log.info("Dokument verarbeitet: %s", out.outcome)
                log.debug("%s -> %s %s %s", f["path"], out.outcome, out.target or "", out.detail)
            except Exception as e:
                # Jede Datei einzeln abfangen: eine defekte Datei blockiert nie den ganzen Eingang.
                llm_down = isinstance(e, LLMError)
                n = self._bump(self._llm_waits if llm_down else self._attempts, f["path"])
                self.db.error(f["path"], type(e).__name__, str(e))
                log.warning("Fehler bei einem Dokument (Versuch %s): %s", n, type(e).__name__,
                            exc_info=not isinstance(e, (LLMError, StorageError, OSError)))
                log.debug("Fehler bei %s: %s", f["path"], e)
                if llm_down:
                    self._llm_checked = 0.0  # Ausfall des Modells zählt nicht gegen die Datei
                else:
                    self.index.built_at = 0  # ein Teil der Ablage kann geschrieben sein
                    self._give_up(f, n, f"{type(e).__name__}: {e}")
            finally:
                self.current = None
                self.db.meta_set("inflight", None)
            if f["path"] in self.queue:
                self.queue.remove(f["path"])
        return bool(candidates)

    def _give_up(self, f: dict, attempts: int, why: str) -> None:
        if attempts >= MAX_ATTEMPTS and not self.pipe.held.contains(f["path"], f.get("size")):
            self.pipe.held.add(f["path"], f.get("size"), f"{attempts} Fehlversuche: {why}"[:300])
            self._attempts.pop(f["path"], None)

    def _crashed(self, f: dict) -> bool:
        """Merkt die laufende Datei in der Datenbank. Ist der Prozess mehrfach genau daran abgebrochen
        (z. B. zu wenig Speicher), wird sie zurückgestellt."""
        key = f"{f['path']}|{f.get('size')}"
        crashes = self.db.meta_get("crashes", {}) or {}
        if crashes.get(key, 0) >= MAX_CRASHES:
            self.pipe.held.add(f["path"], f.get("size"), "Verarbeitung mehrfach abgebrochen (Speicher?)")
            crashes.pop(key)
            self.db.meta_set("crashes", crashes)
            return True
        self.db.meta_set("inflight", key)
        return False

    def _count_crash(self) -> None:
        key = self.db.meta_get("inflight")
        if key:
            crashes = self.db.meta_get("crashes", {}) or {}
            crashes[key] = crashes.get(key, 0) + 1
            self.db.meta_set("crashes", crashes)
            self.db.meta_set("inflight", None)

    def _watch_placeholders(self, files: list[dict]) -> None:
        """Noch nicht geladene Dateien (iCloud), die über eine Stunde hängen, melden.

        Den Download stößt die Bridge beim Auflisten selbst an."""
        now = time.time()
        seen = set()
        for f in files:
            if f.get("downloaded", True):
                continue
            seen.add(f["path"])
            first = self._placeholder_since.setdefault(f["path"], now)
            if now - first > 3600 and not self._placeholder_since.get("!" + f["path"]):
                self._placeholder_since["!" + f["path"]] = now
                self.db.error(f["path"], "Placeholder", "Seit über einer Stunde nicht geladen")
                if self._loop_running():
                    asyncio.ensure_future(self.ha.notify(
                        "placeholder", "Ablagebiber", "Ein Dokument im Eingang wird seit über einer Stunde nicht "
                        "geladen. Details im Ablagebiber-Panel.", 6 * 3600))
        for k in list(self._placeholder_since):
            if k.lstrip("!") not in seen:
                del self._placeholder_since[k]

    @staticmethod
    def _loop_running() -> bool:
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    async def _phase_sonstiges(self) -> None:
        """Erneuter Versuch für Dokumente in Sonstiges nach Cooldown (nur live)."""
        if not self.cfg.live or not self.llm_ok:
            return
        cooldown = self.cfg.sonstiges_reprocess_days * 86400
        done = 0
        for path, e in list(self.index.files.items()):
            if done >= 2 or not path.startswith(taxonomy.folder_name("Sonstiges") + "/") or not path.lower().endswith(".pdf"):
                continue
            meta: dict = {}
            try:
                meta = json.loads(e.get("meta") or "{}")
                if not isinstance(meta, dict):
                    meta = {}
                last = datetime.fromisoformat(meta.get("reprocessed_at") or meta.get("processed_at")).timestamp()
            except Exception:
                last = 0
            if meta.get("pipeline") != "ablagebiber" or meta.get("bestaetigt"):
                # Nur selbst abgelegte Dokumente anfassen, nie von Hand abgelegte oder im Panel bestätigte.
                continue
            known = self.docs.by_key(meta.get("source_sha256"))
            if known and known["status"] in (OK, CORRECTED):
                continue  # „Prüfen“ von Hand entfernt: gilt als bestätigt
            if time.time() - last < cooldown:
                continue
            basis = f"{PROMPT_VERSION}/{self.cfg.llm_model}"
            tries = meta.get("reprocess_count", 0) if meta.get("reprocess_basis") == basis else 0
            if tries >= 2:
                continue
            before = meta
            meta = dict(meta, reprocess_count=tries + 1, reprocess_basis=basis)
            done += 1
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            try:
                data = await self.storage.read("unterlagen", path)
                file_sha = dedup.sha256(data)
                texts = await asyncio.to_thread(ocr.page_texts, data)
                clf = await self.clf.classify(texts, await asyncio.to_thread(ocr.page_sizes, data), pdf=data)
                new_meta = dict(meta, reprocessed_at=now)
                if clf.doc_type == "Sonstiges":
                    await self._save_reprocess(path, e, new_meta)
                    continue
                new_meta.update(doc_type=clf.doc_type, konfidenz=clf.confidence, model_used=clf.model,
                                personen=clf.personen)
                tags = [t for t in e.get("tags", []) if t not in household.PERSONEN]
                tags = sorted(set(tags + clf.personen + (["Steuer"] if clf.steuer else [])))
                xattrs = {X_SHA: file_sha, X_META: json.dumps(new_meta, ensure_ascii=False)}
                if e.get("phash"):
                    xattrs[X_PHASH] = e["phash"]
                async with self.file_lock:
                    if self._touched(path, e):
                        continue
                    target = place(clf, self.index, self.inst)
                    final = await self.refile(path, target, data, tags, xattrs, expect=e.get("sha256"))
                doc_id = None
                if known:
                    doc_id = self.docs.record(
                        known["key"], clf, file=known["file"], target=final, sha256=file_sha,
                        source_sha256=known["source_sha256"], mode="live", outcome=known["outcome"],
                        package=bool(known["package"]), review=REVIEW_TAG in tags or DUP_TAG in tags)
                self._remember({"file": path, "outcome": "reclassified", "target": final, "detail": clf.doc_type,
                                "doc_id": doc_id})
            except Exception as ex:
                self.db.error(path, "SonstigesReprocess", str(ex))
                if isinstance(ex, LLMError):
                    # Ausfall des Modells: Der Versuch zählt nicht, die Wartezeit gilt trotzdem.
                    meta = before
                    self._llm_checked = 0.0
                # Cooldown auch bei Fehlern setzen (best effort), damit dieselbe Datei nicht jeden Tick drankommt.
                try:
                    await self._save_reprocess(path, e, dict(meta, reprocessed_at=now))
                except Exception as ex2:
                    log.debug("reprocessed_at für %s nicht gesetzt: %s", path, ex2)

    def _touched(self, path: str, e: dict) -> bool:
        """Wurde die Datei inzwischen im Panel bestätigt, umgezogen oder zurückgenommen? Nur mit ``file_lock``."""
        return self.index.files.get(path) is not e or "bestaetigt" in (e.get("meta") or "")

    async def _save_reprocess(self, path: str, e: dict, meta: dict) -> None:
        """Versuch vermerken, ohne eine zwischenzeitliche Bestätigung zu überschreiben."""
        async with self.file_lock:
            if self._touched(path, e):
                return
            text = json.dumps(meta, ensure_ascii=False)
            await self.storage.set_xattrs("unterlagen", path, {X_META: text})
            e["meta"] = text

    async def refile(self, path: str, target: str, data: bytes, tags: list[str], xattrs: dict[str, str],
                     expect: str | None = None) -> str:
        """Datei in der Ablage umziehen: schreiben, Prüfsumme vergleichen, erst dann die alte in den Papierkorb.

        Nur mit ``file_lock`` aufrufen. Gibt den tatsächlichen Pfad zurück."""
        sha = dedup.sha256(data)
        w = await self.storage.write("unterlagen", target, data, tags, xattrs)
        final = w.get("path")
        if w.get("sha256") != sha:
            raise RuntimeError(f"Prüfsumme nach dem Schreiben weicht ab: {final}")
        self.index.add(final, {"path": final, "xattrs": xattrs, "tags": tags, "size": len(data)})
        d = await self.storage.delete("unterlagen", path, expect_sha256=expect or sha,
                                     keep_copies=[{"root": "unterlagen", "path": final, "sha256": sha}])
        if not d.get("deleted"):
            # Original hat sich geändert o. Ä.: neue Kopie zurücknehmen, Original bleibt maßgeblich.
            await self.storage.delete("unterlagen", final, expect_sha256=sha,
                                     keep_copies=[{"root": "unterlagen", "path": path, "sha256": sha}])
            self.index.remove(final)
            raise RuntimeError(f"Original nicht gelöscht: {d.get('reason')}")
        self.index.remove(path)
        await self._move_companion(path, final, tags)
        return final

    async def _move_companion(self, old_pdf: str, new_pdf: str, tags: list[str]) -> None:
        """Original (Bild/Office) mit gleichem Namensstamm zum neuen PDF mitverschieben."""
        stem = old_pdf.rsplit(".", 1)[0]
        new_stem = new_pdf.rsplit(".", 1)[0]
        for cpath, ce in list(self.index.files.items()):
            if cpath == old_pdf or ce.get("package") or "." not in cpath or cpath.rsplit(".", 1)[0] != stem:
                continue
            ext = "." + cpath.rsplit(".", 1)[1]
            try:
                cdata = await self.storage.read("unterlagen", cpath)
                csha = dedup.sha256(cdata)
                cx = {X_SHA: csha}
                if ce.get("meta"):
                    cx[X_META] = ce["meta"]
                cw = await self.storage.write("unterlagen", new_stem + ext, cdata, tags, cx)
                if cw.get("sha256") != csha:
                    raise RuntimeError(f"Prüfsumme des Companions weicht ab: {cw.get('path')}")
                self.index.add(cw["path"], {"path": cw["path"], "xattrs": cx, "tags": tags})
                d = await self.storage.delete("unterlagen", cpath, expect_sha256=csha,
                                             keep_copies=[{"root": "unterlagen", "path": cw["path"], "sha256": csha}])
                if d.get("deleted"):
                    self.index.remove(cpath)
                else:
                    self.db.error(cpath, "Companion", f"Alter Companion nicht gelöscht: {d.get('reason')}")
            except Exception as ex:
                self.db.error(cpath, "Companion", str(ex))

    async def _phase_index_maintenance(self) -> None:
        """Fehlende pHashes nachtragen (für L2-Dedup), nur PDFs, max. 10 je Tick."""
        if not self.cfg.live:
            return
        n = 0
        for path, e in list(self.index.files.items()):
            if n >= 10:
                break
            if e.get("phash") or not path.lower().endswith(".pdf"):
                continue
            n += 1
            try:
                data = await self.storage.read("unterlagen", path)
            except Exception as ex:
                e["phash"] = "-"  # in diesem Lauf nicht erneut
                log.debug("pHash für %s nicht möglich: %s", path, ex)
                continue
            try:
                ph = dedup.phash(await asyncio.to_thread(ocr.render_page, data, 0, 1.0))
            except Exception as ex:
                ph = "-"  # dauerhaft merken, sonst wird die Datei immer wieder geladen
                log.debug("pHash für %s nicht möglich: %s", path, ex)
            e["phash"] = ph
            try:
                await self.storage.set_xattrs("unterlagen", path, {X_PHASH: ph})
            except Exception as ex:
                log.debug("pHash für %s nicht gespeichert: %s", path, ex)

    # ------------------------------------------------------------------
    def _remember(self, item: dict) -> None:
        item = {k: v for k, v in item.items() if k != "timings"} | {"ts": time.time()}
        self.recent.insert(0, item)
        del self.recent[50:]

    def status(self) -> dict:
        st = self.db.stats(30)
        return {
            "version": VERSION, "mode": self.cfg.mode, "state": self.state, "paused": self.paused,
            "current": self.current, "queue": len(self.queue), "last_tick": self.last_tick,
            "storage": self.cfg.storage, "storage_ok": self.storage_ok,
            "llm_ok": self.llm_ok, "last_error": self.last_error, "llm_model": self.cfg.llm_model, "llm_provider": self.cfg.llm_provider,
            "tokens_month": self.budget.used(), "token_limit": self.budget.limit, "prompt_version": PROMPT_VERSION,
            "storage_connected": getattr(self.storage, "connected", None),
            "review": self.docs.review_count(), "runs_total": st["runs_total"],
            "persons": len(household.PERSONEN), "index_files": len(self.index.files),
            "processed_today": st["runs_today"], "errors_today": st["errors_today"],
            "held": len(self.pipe.held.items), "held_items": list(self.pipe.held.items.values())[-20:],
            "placeholders": len([k for k in self._placeholder_since if not k.startswith("!")]),
            "last": self._last_sorted(),
        }

    def _last_sorted(self) -> dict:
        for r in self.recent:
            if r.get("outcome") in ("sorted", "proposed", "reclassified"):
                iso = datetime.fromtimestamp(r["ts"], timezone.utc).isoformat(timespec="seconds")
                return {"target": r.get("target"), "outcome": r.get("outcome"), "file": r.get("file"), "iso": iso}
        return {}

    # -- MQTT-Befehle (kommen aus dem paho-Thread) ------------------------
    def handle_command(self, oid: str, payload: str) -> None:
        loop = getattr(self, "_loop", None)
        if loop is None:
            return

        def apply():
            if oid == "pause":
                self.set_paused(payload.upper() == "ON")
            elif oid == "jetzt_pruefen":
                self.tick_now.set()
            elif oid == "index_neu":
                self.index.built_at = 0
                self.tick_now.set()
        loop.call_soon_threadsafe(apply)

    async def _publish(self) -> None:
        s = self.status()
        if self.mqtt and self.mqtt.publish_status(s):
            return
        # Ersatzweg ohne MQTT: Zustände über die REST-API (ohne unique_id, nicht editierbar)
        await self.ha.state("sensor.ablagebiber_status", s["state"], {
            "friendly_name": "Ablagebiber Status", "icon": "mdi:file-document-multiple-outline",
            "modus": s["mode"], "warteschlange": s["queue"], "verarbeitet": bool(s["current"]),
            "ablage_ok": s["storage_ok"], "llm_ok": s["llm_ok"], "modell": s["llm_model"], "version": VERSION})
        await self.ha.state("sensor.ablagebiber_heute", s["processed_today"], {
            "friendly_name": "Ablagebiber Dokumente heute", "icon": "mdi:file-check-outline",
            "unit_of_measurement": "Dokumente", "fehler_heute": s["errors_today"]})
        await self.ha.state("sensor.ablagebiber_warteschlange", s["queue"], {
            "friendly_name": "Ablagebiber Warteschlange", "icon": "mdi:tray-full", "unit_of_measurement": "Dokumente"})

    def recheck(self) -> None:
        """Sprachmodell beim nächsten Durchlauf neu prüfen, statt auf den Ablauf der Frist zu warten."""
        self._llm_checked = 0.0
        self.tick_now.set()

    async def retry_failed(self) -> None:
        """Nicht verarbeitbare Dateien im Eingang erneut versuchen."""
        tag = self.cfg.unprocessable_tag
        for f in await self.storage.list("inbox", with_meta=False):
            if tag in (f.get("tags") or []):
                await self.storage.tags("inbox", f["path"], remove=[tag])
        # Im Schattenmodus gibt es kein Tag, dort sind sie nur als gesehen vermerkt.
        failed = {r["file"] for r in self.db.q("SELECT DISTINCT file FROM runs WHERE outcome='unprocessable'")}
        self._shadow_seen = {k for k in self._shadow_seen if k.rsplit("|", 1)[0] not in failed}
        self.db.meta_set("shadow_seen", sorted(self._shadow_seen))
        self.tick_now.set()

    def set_paused(self, value: bool) -> None:
        self.paused = value
        self.db.meta_set("paused", value)
        self.tick_now.set()
