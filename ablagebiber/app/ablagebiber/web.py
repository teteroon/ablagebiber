"""Ingress-Panel (aiohttp): Status, Vorschläge, Statistik, Absender, Werkzeuge.

Nur über HA-Ingress erreichbar
(HA authentifiziert), deshalb keine eigene Anmeldung.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from importlib import resources
from typing import Awaitable

from aiohttp import ClientError, web

from .desk import MAX_UPLOAD, DeskError
from .documents import describe
from .storage import StorageError
from .taxonomy import DOKUMENTTYPEN, FOLDERS, display_type, folder_for, folder_name
from . import household
from .worker import Worker

log = logging.getLogger(__name__)


# Nur der HA-Ingress-Proxy (Supervisor) und lokale Aufrufe dürfen ins Panel.
INGRESS_PEERS = {"172.30.32.2", "127.0.0.1", "::1"}


def create_app(worker: Worker, peers: set[str] | None = None) -> web.Application:
    allowed = INGRESS_PEERS if peers is None else peers

    @web.middleware
    async def only_allowed(request: web.Request, handler):
        if request.remote not in allowed:
            log.warning("Panel-Zugriff abgelehnt von %s", request.remote)
            raise web.HTTPForbidden(text="nur über Home Assistant")
        wanted = "application/octet-stream" if request.path == "/api/upload" else "application/json"
        if request.method == "POST" and request.content_type != wanted:
            # Schutz vor fremden Formularen (CSRF): beide Typen kann ein Formular nicht senden.
            raise web.HTTPUnsupportedMediaType(text="nur JSON")
        return await handler(request)

    app = web.Application(client_max_size=5 * 1024 * 1024, middlewares=[only_allowed])
    static = resources.files("ablagebiber").joinpath("static")

    # Zweite Schicht hinter der Maskierung. Skript nur aus eigener Datei, keine Inline-Handler.
    sec_headers = {"Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                              "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
                                              "base-uri 'self'; frame-ancestors 'self'",
                   "X-Content-Type-Options": "nosniff"}

    async def index(_):
        return web.Response(text=static.joinpath("index.html").read_text(encoding="utf-8"),
                            content_type="text/html", headers=sec_headers)

    async def panel_js(_):
        return web.Response(text=static.joinpath("panel.js").read_text(encoding="utf-8"),
                            content_type="application/javascript", headers=sec_headers)

    async def status(_):
        return web.json_response(worker.status())

    async def recent(_):
        out = []
        for item in worker.recent:
            d = worker.docs.get(item["doc_id"]) if item.get("doc_id") else None
            # Nach einer Korrektur zählt der aktuelle Stand.
            out.append({**item, "target": d["target"], "status": d["status"], "review": bool(d["review"])} if d else item)
        return web.json_response(out)

    async def stats(_):
        return web.json_response(worker.db.stats(365))

    async def errors(_):
        rows = worker.db.q("SELECT ts,file,error_class,message FROM errors ORDER BY ts DESC LIMIT 100")
        return web.json_response([dict(r) for r in rows])

    async def runs(_):
        rows = worker.db.q("SELECT r.*, d.status FROM runs r LEFT JOIN documents d ON d.id=r.doc_id "
                           "ORDER BY r.ts DESC LIMIT 200")
        return web.json_response([dict(r) for r in rows])

    async def institutions(_):
        return web.json_response(worker.db.institutions())

    async def institution_save(req):
        body = await req.json()
        try:
            _save_institution(body)
        except (ValueError, KeyError, TypeError, AttributeError, sqlite3.IntegrityError) as e:
            raise web.HTTPBadRequest(text=f"Nicht gespeichert (Name doppelt oder leer?): {type(e).__name__}")
        worker.inst.reload()
        return web.json_response({"ok": True})

    def _save_institution(body):
        name = body["name"].strip()
        if not name:
            raise ValueError("Name fehlt")
        if body.get("id"):
            old = next((i["name"] for i in worker.inst.items if i["id"] == int(body["id"])), None)
            worker.db.institution_update(int(body["id"]), name,
                                         [a.strip() for a in body.get("aliases", []) if a.strip()],
                                         [r.strip() for r in body.get("roles", []) if r.strip()])
            if old:
                worker.docs.rename_sender(old, name)
        else:
            worker.db.institution_upsert(name, body.get("aliases", []), body.get("roles", []),
                                         source="manual")

    async def institution_merge(req):
        body = await req.json()
        try:
            keep, drop = int(body["keep"]), int(body["drop"])
            names = {i["id"]: i["name"] for i in worker.db.institutions()}
            worker.db.institution_merge(keep, drop)
            worker.docs.rename_sender(names[drop], names[keep])
        except (ValueError, KeyError, TypeError, sqlite3.IntegrityError):
            raise web.HTTPBadRequest(text="Zusammenführen nicht möglich, bitte die IDs prüfen")
        worker.inst.reload()
        return web.json_response({"ok": True})

    async def held_release(req):
        """Zurückgehaltene Datei freigeben: Sie wird beim nächsten Durchlauf neu verarbeitet."""
        body = await req.json()
        path = (body or {}).get("path")
        if not path:
            raise web.HTTPBadRequest(text="path fehlt")
        n = worker.pipe.held.release(path)
        if n:
            worker.tick_now.set()
        return web.json_response({"released": n})

    async def answer(work: Awaitable) -> web.Response:
        try:
            return web.json_response(await work)
        except DeskError as e:
            raise web.HTTPConflict(text=str(e))
        except (RuntimeError, OSError, ClientError, asyncio.TimeoutError) as e:
            worker.db.error("", type(e).__name__, str(e))
            raise web.HTTPBadGateway(text=(str(e) or "Zeitüberschreitung")[:200])

    async def options(_):
        groups = [{"folder": folder_name(f), "types": [{"id": t, "name": display_type(t)} for t in DOKUMENTTYPEN
                                                       if folder_for(t) == folder_name(f)]} for f in FOLDERS]
        return web.json_response({"groups": groups, "persons": household.PERSONEN, "tax_tag": worker.cfg.tax_tag,
                                  "senders": worker.inst.names()})

    async def review(_):
        return web.json_response({"count": worker.docs.review_count(),
                                  "items": [worker.desk.view(d) for d in worker.docs.review()]})

    async def document(req):
        d = worker.docs.get(int(req.match_info["id"]))
        if not d:
            raise web.HTTPNotFound(text="nicht gefunden")
        return web.json_response(worker.desk.view(d))

    async def document_image(req):
        try:
            data = await worker.desk.preview(req.match_info["id"])
        except (DeskError, RuntimeError, OSError, ClientError, asyncio.TimeoutError) as e:
            raise web.HTTPNotFound(text=str(e)[:200])
        return web.Response(body=data, content_type="image/jpeg", headers=sec_headers | {
            "Cache-Control": "private, max-age=600"})

    async def document_act(req):
        doc_id, action = req.match_info["id"], req.match_info["action"]
        body = await req.json()
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="ungültig")
        fields = body.get("fields") if isinstance(body.get("fields"), dict) else {}
        if action == "plan":
            async def plan():
                return worker.desk.plan(doc_id, fields)
            return await answer(plan())
        if action == "confirm":
            return await answer(worker.desk.confirm(doc_id))
        if action == "correct":
            return await answer(worker.desk.correct(doc_id, fields, learn=body.get("learn") is not False))
        return await answer(worker.desk.undo(doc_id))

    async def rules(_):
        return web.json_response([{"id": r["id"], "created_at": r["created_at"], "hits": r["hits"],
                                   "last_used": r["last_used"], **describe(r)} for r in worker.docs.rules()])

    async def rule_delete(req):
        body = await req.json()
        if not str((body or {}).get("id", "")).isdigit():
            raise web.HTTPBadRequest(text="id fehlt")
        worker.docs.forget(int(body["id"]))
        return web.json_response({"ok": True})

    async def upload(req):
        data = bytearray()
        async for chunk in req.content.iter_chunked(1 << 16):
            data += chunk
            if len(data) > MAX_UPLOAD:
                raise web.HTTPRequestEntityTooLarge(max_size=MAX_UPLOAD, actual_size=len(data),
                                                    text=f"Die Datei ist größer als {MAX_UPLOAD >> 20} MB")
        return await answer(worker.desk.upload(req.query.get("name", ""), bytes(data)))

    async def check(_):
        return await answer(worker.desk.check())

    async def control(req):
        body = await req.json()
        action = body.get("action")
        if action == "pause":
            worker.set_paused(True)
        elif action == "resume":
            worker.set_paused(False)
        elif action == "tick":
            worker.tick_now.set()
        elif action == "retry_failed":
            try:
                await worker.retry_failed()
            except (RuntimeError, OSError, ClientError, asyncio.TimeoutError) as e:
                raise web.HTTPBadGateway(text=(str(e) or "Zeitüberschreitung")[:200])
        elif action == "reindex":
            worker.index.built_at = 0
            worker.tick_now.set()
        else:
            raise web.HTTPBadRequest(text="unbekannte Aktion")
        return web.json_response({"ok": True})

    def drive():
        if worker.cfg.storage != "google_drive":
            raise web.HTTPBadRequest(text="Als Ablage ist nicht Google Drive eingestellt")
        return worker.storage

    async def gdrive_auth_url(_):
        try:
            return web.json_response({"url": drive().auth_url()})
        except StorageError as e:
            raise web.HTTPBadRequest(text=str(e))

    async def gdrive_connect(req):
        body = await req.json()
        try:
            await drive().connect(str(body.get("url") or ""))
        except StorageError as e:
            raise web.HTTPBadRequest(text=str(e))
        worker.tick_now.set()
        return web.json_response({"ok": True})

    def onedrive():
        if worker.cfg.storage != "onedrive":
            raise web.HTTPBadRequest(text="Als Ablage ist nicht OneDrive eingestellt")
        return worker.storage

    async def onedrive_start(_):
        try:
            return web.json_response(await onedrive().start_login())
        except StorageError as e:
            raise web.HTTPBadRequest(text=str(e))

    async def onedrive_finish(_):
        try:
            done = await onedrive().finish_login()
        except StorageError as e:
            raise web.HTTPBadRequest(text=str(e))
        if done:
            worker.tick_now.set()
        return web.json_response({"connected": done})

    r = app.router
    r.add_get("/", index)
    r.add_get("/panel.js", panel_js)
    r.add_get("/api/status", status)
    r.add_get("/api/recent", recent)
    r.add_get("/api/stats", stats)
    r.add_get("/api/errors", errors)
    r.add_get("/api/runs", runs)
    r.add_get("/api/institutions", institutions)
    r.add_post("/api/institutions", institution_save)
    r.add_post("/api/institutions/merge", institution_merge)
    r.add_get("/api/options", options)
    r.add_get("/api/review", review)
    r.add_get(r"/api/documents/{id:\d{1,15}}", document)
    r.add_get(r"/api/documents/{id:\d{1,15}}/image", document_image)
    r.add_post(r"/api/documents/{id:\d{1,15}}/{action:plan|confirm|correct|undo}", document_act)
    r.add_get("/api/rules", rules)
    r.add_post("/api/rules/delete", rule_delete)
    r.add_post("/api/upload", upload)
    r.add_post("/api/check", check)
    r.add_post("/api/control", control)
    r.add_post("/api/held/release", held_release)
    r.add_post("/api/gdrive/auth", gdrive_auth_url)
    r.add_post("/api/gdrive/connect", gdrive_connect)
    r.add_post("/api/onedrive/start", onedrive_start)
    r.add_post("/api/onedrive/finish", onedrive_finish)
    return app
