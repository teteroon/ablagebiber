"""MQTT-Discovery: Ablagebiber erscheint in HA als Gerät mit Sensoren, Schaltern und Knöpfen.

Zugangsdaten kommen vom Supervisor (``services: mqtt:want``), nie aus der Konfiguration.
Fällt MQTT aus, schreibt ha.py die Zustände ersatzweise über die REST-API.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from typing import Callable

import aiohttp

log = logging.getLogger(__name__)

try:
    import paho.mqtt.client as paho
except ImportError:  # pragma: no cover
    paho = None

PREFIX = "homeassistant"
BASE = "ablagebiber"
DEVICE = {
    "identifiers": ["ablagebiber"],
    "name": "Ablagebiber",
    "manufacturer": "Ablagebiber",
    "model": "Ablagebiber (HA-App)",
}

# (Komponente, Objekt-ID, Name, Zusatzkonfiguration)
ENTITIES: list[tuple[str, str, str, dict]] = [
    ("sensor", "status", "Status", {"icon": "mdi:file-document-multiple-outline",
                                    "json_attributes_topic": f"{BASE}/attributes"}),
    ("sensor", "heute", "Dokumente heute", {"icon": "mdi:file-check-outline", "state_class": "total_increasing",
                                            "unit_of_measurement": "Dokumente"}),
    ("sensor", "warteschlange", "Warteschlange", {"icon": "mdi:tray-full", "state_class": "measurement",
                                                  "unit_of_measurement": "Dokumente"}),
    ("sensor", "fehler_heute", "Fehler heute", {"icon": "mdi:alert-circle-outline", "state_class": "measurement",
                                                "entity_category": "diagnostic"}),
    ("sensor", "index", "Unterlagen im Index", {"icon": "mdi:archive-outline", "state_class": "measurement",
                                                "unit_of_measurement": "Dateien", "entity_category": "diagnostic"}),
    ("sensor", "letzte_ablage", "Letzte Ablage", {"icon": "mdi:file-move-outline"}),
    ("sensor", "letzte_ablage_zeit", "Letzte Ablage Zeit", {"device_class": "timestamp"}),
    ("sensor", "modus", "Modus", {"icon": "mdi:shield-half-full", "entity_category": "diagnostic"}),
    ("sensor", "modell", "Modell", {"icon": "mdi:brain", "entity_category": "diagnostic"}),
    ("binary_sensor", "ablage", "Ablage erreichbar", {"device_class": "connectivity", "entity_category": "diagnostic"}),
    ("binary_sensor", "llm", "LLM bereit", {"device_class": "connectivity", "entity_category": "diagnostic"}),
    ("binary_sensor", "verarbeitet", "Verarbeitet gerade", {"device_class": "running"}),
    ("sensor", "tokens_monat", "LLM-Tokens diesen Monat", {"icon": "mdi:counter", "state_class": "total_increasing",
                                                         "unit_of_measurement": "Tokens"}),
    ("switch", "pause", "Pause", {"icon": "mdi:pause-circle-outline"}),
    ("button", "jetzt_pruefen", "Jetzt prüfen", {"icon": "mdi:refresh"}),
    ("button", "index_neu", "Unterlagen neu einlesen", {"icon": "mdi:database-refresh-outline",
                                                        "entity_category": "config"}),
]


async def supervisor_mqtt() -> dict | None:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    try:
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {token}"},
                                         timeout=aiohttp.ClientTimeout(total=10)) as s:
            async with s.get("http://supervisor/services/mqtt") as r:
                if r.status != 200:
                    return None
                return (await r.json()).get("data")
    except Exception as e:
        log.info("MQTT-Dienst nicht verfügbar: %s", e)
        return None


class MQTT:
    def __init__(self, on_command: Callable[[str, str], None]):
        self.on_command = on_command
        self.client = None
        self.connected = threading.Event()
        self._last: dict[str, str] = {}

    async def start(self) -> bool:
        if paho is None:
            return False
        info = await supervisor_mqtt()
        if not info:
            return False
        c = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id="ablagebiber")
        if info.get("username"):
            c.username_pw_set(info["username"], info.get("password"))
        c.will_set(f"{BASE}/availability", "offline", retain=True)
        c.on_connect = self._on_connect
        c.on_disconnect = lambda *a: self.connected.clear()
        c.on_message = self._on_message
        c.connect_async(info.get("host", "core-mosquitto"), int(info.get("port", 1883)), keepalive=60)
        c.loop_start()
        self.client = c
        return True

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if getattr(reason_code, "is_failure", False):
            log.warning("MQTT-Verbindung abgelehnt: %s", reason_code)
            return
        self.connected.set()
        self._last.clear()
        for comp, oid, name, extra in ENTITIES:
            cfg = {
                "name": name, "unique_id": f"ablagebiber_{oid}", "default_entity_id": f"{comp}.ablagebiber_{oid}",
                "availability_topic": f"{BASE}/availability", "device": DEVICE, **extra,
            }
            if comp in ("sensor", "binary_sensor", "switch"):
                cfg["state_topic"] = f"{BASE}/{oid}"
            if comp == "binary_sensor":
                cfg.update(payload_on="ON", payload_off="OFF")
            if comp in ("switch", "button"):
                cfg["command_topic"] = f"{BASE}/{oid}/set"
                client.subscribe(f"{BASE}/{oid}/set")
            client.publish(f"{PREFIX}/{comp}/ablagebiber/{oid}/config", json.dumps(cfg, ensure_ascii=False), retain=True)
        client.publish(f"{BASE}/availability", "online", retain=True)
        client.subscribe(f"{PREFIX}/status")
        log.info("MQTT verbunden, %s Entitäten angemeldet", len(ENTITIES))

    def _on_message(self, client, userdata, msg):
        if msg.topic == f"{PREFIX}/status" and msg.payload == b"online":
            self._on_connect(client, userdata, None, 0)  # HA neu gestartet: Discovery erneut senden
            return
        oid = msg.topic.split("/")[1] if msg.topic.count("/") >= 2 else ""
        try:
            self.on_command(oid, msg.payload.decode("utf-8", "replace"))
        except Exception as e:
            log.warning("MQTT-Befehl %s fehlgeschlagen: %s", oid, e)

    def publish_status(self, s: dict) -> bool:
        if not self.client or not self.connected.is_set():
            return False
        onoff = lambda v: "ON" if v else "OFF"  # noqa: E731
        last = s.get("last") or {}
        # In HA nur der Ordner, keine Dateinamen (enthalten Personen und Absender).
        folder = (last.get("target") or "").rsplit("/", 1)[0] if "/" in (last.get("target") or "") else ""
        values = {
            "status": s["state"], "heute": s["processed_today"], "warteschlange": s["queue"],
            "fehler_heute": s["errors_today"], "index": s["index_files"], "modus": s["mode"],
            "modell": s["llm_model"], "ablage": onoff(s["storage_ok"]), "llm": onoff(s["llm_ok"]),
            "tokens_monat": s["tokens_month"], "verarbeitet": onoff(bool(s.get("current"))),
            "pause": onoff(s["paused"]),
            "letzte_ablage": (folder or "–")[-250:],
            "letzte_ablage_zeit": last.get("iso") or "",
        }
        for k, v in values.items():
            v = str(v)
            if self._last.get(k) != v:
                self.client.publish(f"{BASE}/{k}", v, retain=True)
                self._last[k] = v
        return True

    def stop(self) -> None:
        if self.client:
            self.client.publish(f"{BASE}/availability", "offline", retain=True)
            self.client.loop_stop()
            self.client.disconnect()
