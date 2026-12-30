import json

from ablagebiber.mqtt import ENTITIES, MQTT


class FakeClient:
    def __init__(self):
        self.pub = {}
        self.subs = []

    def publish(self, topic, payload, retain=False):
        self.pub[topic] = payload

    def subscribe(self, topic):
        self.subs.append(topic)


def test_discovery_and_status():
    cmds = []
    m = MQTT(lambda oid, p: cmds.append((oid, p)))
    m.client = FakeClient()
    m._on_connect(m.client, None, None, 0)
    cfgs = [t for t in m.client.pub if t.endswith("/config") and m.client.pub[t]]
    assert len(cfgs) == len(ENTITIES)
    sw = json.loads(m.client.pub["homeassistant/switch/ablagebiber/pause/config"])
    assert sw["command_topic"] == "ablagebiber/pause/set" and sw["device"]["name"] == "Ablagebiber"
    assert "ablagebiber/jetzt_pruefen/set" in m.client.subs
    ok = m.publish_status({"state": "bereit", "processed_today": 2, "queue": 0, "errors_today": 0,
                           "index_files": 12, "mode": "shadow", "llm_model": "qwen3.5:9b", "storage_ok": True,
                           "llm_ok": False, "tokens_month": 42, "current": None, "paused": False,
                           "last": {"target": "Kontoauszüge/2026/x.pdf", "iso": "2026-08-19T00:00:00+00:00"}})
    assert ok and m.client.pub["ablagebiber/status"] == "bereit" and m.client.pub["ablagebiber/llm"] == "OFF"
    assert m.client.pub["ablagebiber/letzte_ablage"] == "Kontoauszüge/2026"  # nur der Ordner

    class Msg:
        topic = "ablagebiber/pause/set"
        payload = b"ON"
    m._on_message(m.client, None, Msg())
    assert cmds == [("pause", "ON")]
