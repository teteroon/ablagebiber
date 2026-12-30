"""Regressionstests zu Fehlern, die vor der ersten Veröffentlichung gefunden wurden."""
import asyncio

import pytest

from ablagebiber.storage.base import StorageError
from ablagebiber.storage.local import LocalStorage


def _local(tmp_path, inbox="in", archive="out/Unterlagen"):
    return LocalStorage(str(tmp_path / inbox), str(tmp_path / archive), tmp_path / "data", bases=(str(tmp_path),))


def test_tag_mit_farbangabe_bleibt_auffindbar(tmp_path):
    async def run():
        s = _local(tmp_path)
        await s.health()
        (tmp_path / "in" / "kaputt.pdf").write_bytes(b"x")
        (tmp_path / "in" / "Thumbs.db").write_bytes(b"x")
        await s.tags("inbox", "kaputt.pdf", add=["Nicht verarbeitbar\n6"])
        files = await s.list("inbox", with_meta=False)
        assert [(f["path"], f["tags"]) for f in files] == [("kaputt.pdf", ["Nicht verarbeitbar"])]
        await s.tags("inbox", "kaputt.pdf", remove=["Nicht verarbeitbar"])
        assert (await s.list("inbox", with_meta=False))[0]["tags"] == []
    asyncio.run(run())


@pytest.mark.parametrize("inbox,archive", [("a", "a"), ("a", "a/Unterlagen"), ("a", "a/b/Unterlagen"), ("", "x/y")])
def test_verschachtelte_ordner_werden_abgelehnt(tmp_path, inbox, archive):
    with pytest.raises(StorageError):
        asyncio.run(_local(tmp_path, inbox, archive).health())


def test_wiederholte_fehler_halten_die_datei_zurueck(tmp_path):
    from fakes import FakeBridge
    from ablagebiber.config import Config
    from ablagebiber.db import DB
    from ablagebiber.worker import MAX_ATTEMPTS, Worker

    w = Worker(Config(), DB(tmp_path / "d.db"))
    w.storage = FakeBridge()
    f = {"path": "a.pdf", "size": 1}
    for n in range(1, MAX_ATTEMPTS + 1):
        w._give_up(f, n, "Fehler")
    assert w.pipe.held.contains("a.pdf", 1)


def test_abbruch_mitten_in_der_verarbeitung_wird_gezaehlt(tmp_path):
    from ablagebiber.config import Config
    from ablagebiber.db import DB
    from ablagebiber.worker import MAX_CRASHES, Worker

    f = {"path": "gross.pdf", "size": 5}
    for _ in range(MAX_CRASHES):
        assert Worker(Config(), DB(tmp_path / "d.db"))._crashed(f) is False  # Prozess bricht hier ab
    w = Worker(Config(), DB(tmp_path / "d.db"))
    assert w._crashed(f) is True and w.pipe.held.contains("gross.pdf", 5)


def test_riesige_seite_wird_begrenzt_gerendert():
    import io

    import pikepdf

    from ablagebiber import ocr
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(14400, 14400))
    out = io.BytesIO()
    pdf.save(out)
    img = ocr.render_page(out.getvalue(), 0, 1.5)
    assert img.width * img.height <= ocr.MAX_RENDER_PIXELS * 1.01


def test_panel_lehnt_formular_posts_ab(tmp_path):
    from aiohttp.test_utils import TestClient, TestServer

    from ablagebiber.config import Config
    from ablagebiber.db import DB
    from ablagebiber.web import create_app
    from ablagebiber.worker import Worker

    async def run():
        w = Worker(Config(), DB(tmp_path / "d.db"))
        async with TestClient(TestServer(create_app(w))) as c:
            r = await c.post("/api/control", data='{"action":"pause"}', headers={"Content-Type": "text/plain"})
            assert r.status == 415 and not w.paused
    asyncio.run(run())


def test_geaenderte_regeln_bewerten_den_schattenmodus_neu(tmp_path):
    from ablagebiber.config import Config
    from ablagebiber.db import DB
    from ablagebiber.worker import Worker

    db = DB(tmp_path / "d.db")
    Worker(Config(), db)
    db.meta_set("shadow_seen", ["a.pdf|1"])
    assert Worker(Config(), db)._shadow_seen == {"a.pdf|1"}
    assert Worker(Config(extra_rules="Neu"), db)._shadow_seen == set()
