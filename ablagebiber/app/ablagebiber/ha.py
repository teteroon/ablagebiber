"""Home-Assistant-Anbindung: Sensoren und Benachrichtigungen über die Supervisor-API."""
from __future__ import annotations

import logging
import os
import time

import aiohttp

log = logging.getLogger(__name__)

API = "http://supervisor/core/api"


class HA:
    def __init__(self, enabled: bool = True, notify_service: str = ""):
        self.token = os.environ.get("SUPERVISOR_TOKEN", "")
        self.enabled = enabled and bool(self.token)
        self.notify_service = notify_service
        self._last_notify: dict[str, float] = {}
        self._session: aiohttp.ClientSession | None = None

    async def _s(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"Authorization": f"Bearer {self.token}"}, timeout=aiohttp.ClientTimeout(total=10))
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def state(self, entity_id: str, state, attributes: dict) -> None:
        if not self.enabled:
            return
        try:
            s = await self._s()
            async with s.post(f"{API}/states/{entity_id}", json={"state": state, "attributes": attributes}) as r:
                if r.status >= 400:
                    log.debug("HA state %s: %s", entity_id, r.status)
        except Exception as e:
            log.debug("HA nicht erreichbar: %s", e)

    async def event(self, event_type: str, data: dict) -> None:
        """HA-Ereignis feuern, z. B. für Automationen auf neue Dokumente."""
        if not self.enabled:
            return
        try:
            s = await self._s()
            async with s.post(f"{API}/events/{event_type}", json=data) as r:
                if r.status >= 400:
                    log.debug("HA event %s: %s", event_type, r.status)
        except Exception as e:
            log.debug("HA nicht erreichbar: %s", e)

    async def notify(self, key: str, title: str, message: str, min_interval_s: int = 3600) -> None:
        """Gedrosselte Benachrichtigung (je Schlüssel höchstens einmal pro Intervall)."""
        if not self.enabled:
            return
        now = time.time()
        if now - self._last_notify.get(key, 0) < min_interval_s:
            return
        self._last_notify[key] = now
        try:
            s = await self._s()
            if self.notify_service and "." in self.notify_service:
                domain, service = self.notify_service.split(".", 1)
                payload = {"title": title, "message": message}
            else:
                domain, service = "persistent_notification", "create"
                payload = {"title": title, "message": message, "notification_id": f"ablagebiber_{key}"}
            async with s.post(f"{API}/services/{domain}/{service}", json=payload) as r:
                if r.status >= 400:
                    log.warning("Benachrichtigung fehlgeschlagen: %s", r.status)
        except Exception as e:
            log.warning("Benachrichtigung fehlgeschlagen: %s", e)
