"""Ingress-Panel (aiohttp): Status, Vorschläge, Statistik, Absender, Werkzeuge.

Nur über HA-Ingress erreichbar
(HA authentifiziert), deshalb keine eigene Anmeldung.
"""
from __future__ import annotations

import logging
import sqlite3
from importlib import resources

from aiohttp import web

from .storage import StorageError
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
        if request.method == "POST" and request.content_type != "application/json":
            # Schutz vor fremden Formularen (CSRF).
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
        return web.json_response(worker.recent)

    async def stats(_):
        return web.json_response(worker.db.stats(365))

    async def errors(_):
        rows = worker.db.q("SELECT ts,file,error_class,message FROM errors ORDER BY ts DESC LIMIT 100")
        return web.json_response([dict(r) for r in rows])

    async def runs(_):
        rows = worker.db.q("SELECT * FROM runs ORDER BY ts DESC LIMIT 200")
        return web.json_response([dict(r) for r in rows])

    async def institutions(_):
        return web.json_response(worker.db.institutions())

    async def institution_save(req):
        body = await req.json()
        try:
            _save_institution(body)
        except (ValueError, KeyError, sqlite3.IntegrityError) as e:
            raise web.HTTPBadRequest(text=f"Nicht gespeichert (Name doppelt oder leer?): {type(e).__name__}")
        worker.inst.reload()
        return web.json_response({"ok": True})

    def _save_institution(body):
        if body.get("id"):
            worker.db.institution_update(int(body["id"]), body["name"].strip(),
                                         [a.strip() for a in body.get("aliases", []) if a.strip()],
                                         [r.strip() for r in body.get("roles", []) if r.strip()])
        else:
            worker.db.institution_upsert(body["name"].strip(), body.get("aliases", []), body.get("roles", []),
                                         source="manual")

    async def institution_merge(req):
        body = await req.json()
        try:
            worker.db.institution_merge(int(body["keep"]), int(body["drop"]))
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
            tag = worker.cfg.unprocessable_tag
            for f in await worker.storage.list("inbox", with_meta=False):
                if tag in (f.get("tags") or []):
                    await worker.storage.tags("inbox", f["path"], remove=[tag])
            worker.tick_now.set()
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
    r.add_post("/api/control", control)
    r.add_post("/api/held/release", held_release)
    r.add_post("/api/gdrive/auth", gdrive_auth_url)
    r.add_post("/api/gdrive/connect", gdrive_connect)
    return app
