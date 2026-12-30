import asyncio

from aiohttp.test_utils import TestClient, TestServer

from ablagebiber.config import Config
from ablagebiber.db import DB
from ablagebiber.web import create_app
from ablagebiber.worker import Worker
from fakes import FakeBridge, FakeLLM


def test_panel_endpoints(tmp_path):
    async def run():
        w = Worker(Config(), DB(tmp_path / "d.db"))
        w.storage = FakeBridge()
        w.llm = FakeLLM()
        await w.tick()
        assert w.state == "LLM nicht bereit"
        w.llm.model = w.cfg.llm_model
        w.pipe.storage = w.storage
        await w.tick()
        assert w.state == "bereit" and w.llm_ok
        async with TestClient(TestServer(create_app(w))) as c:
            r = await c.get("/")
            assert r.status == 200 and "Ablagebiber" in await r.text()
            st = await (await c.get("/api/status")).json()
            assert st["mode"] == "shadow" and st["storage_ok"]
            r = await c.post("/api/institutions", json={"name": "Musterfunk", "aliases": ["DTAG"], "roles": []})
            assert r.status == 200
            inst = await (await c.get("/api/institutions")).json()
            assert inst[0]["name"] == "Musterfunk"
            assert (await c.post("/api/control", json={"action": "pause"})).status == 200
            assert w.paused
            for p in ("/api/stats", "/api/errors", "/api/runs", "/api/recent"):
                assert (await c.get(p)).status == 200
    asyncio.run(run())


def test_panel_only_from_ingress(tmp_path):
    """Zugriff außerhalb des Ingress-Proxys wird abgelehnt."""
    from aiohttp.test_utils import TestClient, TestServer
    from ablagebiber.config import Config
    from ablagebiber.db import DB
    from ablagebiber.web import create_app
    from ablagebiber.worker import Worker

    async def go():
        w = Worker(Config(), DB(tmp_path / "x.db"))
        async with TestClient(TestServer(create_app(w, peers={"172.30.32.2"}))) as c:
            assert (await c.get("/api/status")).status == 403
    asyncio.run(go())



def test_held_release(tmp_path):
    from aiohttp.test_utils import TestClient, TestServer
    from ablagebiber.config import Config
    from ablagebiber.db import DB
    from ablagebiber.web import create_app
    from ablagebiber.worker import Worker

    async def go():
        w = Worker(Config(), DB(tmp_path / "h.db"))
        w.pipe.held.add("scan.jpg", 5, "Test")
        async with TestClient(TestServer(create_app(w))) as c:
            r = await c.post("/api/held/release", json={"path": "scan.jpg"})
            assert (await r.json())["released"] == 1 and not w.pipe.held.items
    asyncio.run(go())
