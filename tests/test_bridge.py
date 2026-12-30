import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from urllib.parse import quote

import pytest

import ablagebiber_bridge as b


@pytest.fixture
def server(tmp_path, monkeypatch):
    store = {}
    monkeypatch.setattr(b, "get_xattr", lambda p, n: store.get((str(p), n)))

    def setx(p, n, v):
        store[(str(p), n)] = v
    monkeypatch.setattr(b, "set_xattr", setx)
    monkeypatch.setattr(b, "dp_xattrs", lambda p: {n: v.decode() for (pp, n), v in store.items()
                                                   if pp == str(p) and n.startswith(b.AB_PREFIX)})
    real_replace = b.os.replace

    def replace(src, dst):  # xattrs wandern wie auf APFS mit der Datei
        for (pp, n) in list(store):
            if pp == str(src):
                store[(str(dst), n)] = store.pop((pp, n))
        real_replace(src, dst)
    monkeypatch.setattr(b.os, "replace", replace)
    unt = tmp_path / "Unterlagen"
    inbox = unt / "Eingang"
    inbox.mkdir(parents=True)
    cfg = {"host": "127.0.0.1", "port": 0, "roots": {"inbox": str(inbox), "unterlagen": str(unt)},
           "trash": str(tmp_path / "trash"), "allowed_clients": []}
    br = b.Bridge(cfg, "tok")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), b.make_handler(br))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", unt, inbox, store
    srv.shutdown()


def req(base, method, path, body=None, headers=None, token="tok"):
    h = {"Authorization": f"Bearer {token}"} | (headers or {})
    data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
    r = urllib.request.Request(base + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_auth_and_health(server):
    base, *_ = server
    assert req(base, "GET", "/v1/health")[0] == 200
    assert req(base, "GET", "/v1/list?root=inbox", token="falsch")[0] == 401


def test_write_list_delete_flow(server):
    base, unt, inbox, store = server
    (inbox / "scan.pdf").write_bytes(b"%PDF-1 eingang")
    st, body = req(base, "GET", "/v1/list?root=inbox&with_meta=0")
    assert [f["path"] for f in json.loads(body)["files"]] == ["scan.pdf"]
    import hashlib
    scan_sha = hashlib.sha256(b"%PDF-1 eingang").hexdigest()
    hdr = {"X-Ablagebiber-Tags": quote(json.dumps(["Max", "ablagebiber"])),
           "X-Ablagebiber-Xattrs": quote(json.dumps({"app.ablagebiber.sha256": "abc",
                                                  "app.ablagebiber.meta": json.dumps({"source_sha256": scan_sha})}))}
    st, body = req(base, "PUT", "/v1/file?root=unterlagen&path=" + quote("Kontoauszüge/2026/A - 01.01.2026.pdf"),
                   b"%PDF-neu", hdr)
    res = json.loads(body)
    assert st == 200 and res["tags_ok"] and res["path"] == "Kontoauszüge/2026/A - 01.01.2026.pdf"
    # Unterlagen-Liste enthält den Eingang nicht
    st, body = req(base, "GET", "/v1/list?root=unterlagen&with_meta=1")
    paths = [f["path"] for f in json.loads(body)["files"]]
    assert paths == ["Kontoauszüge/2026/A - 01.01.2026.pdf"]
    # Kollision -> (2)
    st, body = req(base, "PUT", "/v1/file?root=unterlagen&path=" + quote("Kontoauszüge/2026/A - 01.01.2026.pdf"), b"x", hdr)
    assert json.loads(body)["path"].endswith("(2).pdf")
    # Löschen ohne existierende Kopie verweigert
    st, body = req(base, "POST", "/v1/delete", {"root": "inbox", "path": "scan.pdf",
                                                "keep_copies": [{"root": "unterlagen", "path": "fehlt.pdf", "sha256": "x"}]})
    assert json.loads(body)["deleted"] is False and (inbox / "scan.pdf").exists()
    # Löschen ohne keep_copies verweigert
    assert req(base, "POST", "/v1/delete", {"root": "inbox", "path": "scan.pdf"})[0] == 400
    # Fremde Datei als „Kopie“ verweigert
    fremd = json.loads(req(base, "PUT", "/v1/file?root=unterlagen&path=fremd.pdf", b"%PDF-fremd")[1])
    st, body = req(base, "POST", "/v1/delete", {"root": "inbox", "path": "scan.pdf", "keep_copies": [
        {"root": "unterlagen", "path": fremd["path"], "sha256": fremd["sha256"]}]})
    assert json.loads(body)["deleted"] is False and (inbox / "scan.pdf").exists()
    st, body = req(base, "POST", "/v1/delete", {"root": "inbox", "path": "scan.pdf", "keep_copies": [
        {"root": "unterlagen", "path": res["path"], "sha256": res["sha256"]}]})
    out = json.loads(body)
    assert out["deleted"] is True and not (inbox / "scan.pdf").exists()
    # nicht endgültig gelöscht, sondern im Papierkorb
    from pathlib import Path
    assert Path(out["trash"]).read_bytes() == b"%PDF-1 eingang"


def test_path_traversal_and_underscore(server):
    base, *_ = server
    assert req(base, "GET", "/v1/file?root=unterlagen&path=../../etc/passwd")[0] == 400
    assert req(base, "PUT", "/v1/file?root=unterlagen&path=_privat/x.pdf", b"x")[0] == 400


def test_cleanup_only_empty_dirs(server):
    base, unt, inbox, _ = server
    (inbox / "leer" / "tiefer").mkdir(parents=True)
    (inbox / "leer" / ".DS_Store").write_bytes(b"x")
    (inbox / "voll").mkdir()
    (inbox / "voll" / "a.pdf").write_bytes(b"x")
    st, body = req(base, "POST", "/v1/cleanup", {"root": "inbox"})
    assert not (inbox / "leer").exists() and (inbox / "voll" / "a.pdf").exists()




def test_aendern_und_zuruecknehmen_ueber_die_bridge(server, tmp_path, monkeypatch):
    """Panel-Eingriffe gegen die echte Bridge: Foto und PDF ziehen um, das Foto kommt zurück."""
    import asyncio

    from ablagebiber import ocr
    from ablagebiber.storage.bridge import Bridge
    from helpers import jpeg_bytes, text_image, text_pdf
    from test_desk import NEW, TEXT, worker

    base, unt, inbox, _ = server
    pdf, jpg = text_pdf(TEXT), jpeg_bytes(text_image(TEXT, size=(300, 420)))
    monkeypatch.setattr(b, "read_tags", lambda p: [])
    monkeypatch.setattr(b, "write_tags", lambda p, tags: tags)

    async def fake_ocr(data, ext, languages="deu"):
        return ocr.OcrResult(pdf=pdf, text="x", pages=1, page_texts=["\n".join(TEXT)], ocr_applied=True)
    monkeypatch.setattr(ocr, "process", fake_ocr)
    (inbox / "foto.jpg").write_bytes(jpg)

    async def run():
        w = worker(tmp_path, storage=Bridge(base, "tok"))
        out = await w.pipe.process({"path": "foto.jpg", "size": len(jpg)})
        assert out.outcome == "sorted", out.detail
        r = await w.desk.correct(out.doc_id, NEW)
        assert (unt / r["target"]).read_bytes() == pdf and (unt / r["target"]).with_suffix(".jpg").read_bytes() == jpg
        await w.desk.undo(out.doc_id)
        assert (inbox / "foto.jpg").read_bytes() == jpg and not (unt / r["target"]).exists()
        await w.storage.close()
    asyncio.run(run())


def _get(url):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer tok"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def test_cloud_only_files_are_fetched_only_in_the_inbox(server, monkeypatch):
    """OneDrive und neuere iCloud-Ordner zeigen nicht geladene Dateien wie normale an."""
    base, unt, inbox, store = server
    (inbox / "neu.pdf").write_bytes(b"N")
    (unt / "alt.pdf").write_bytes(b"A")
    cloud, fetched = {"neu.pdf", "alt.pdf"}, []
    monkeypatch.setattr(b, "dataless", lambda p: p.name in cloud)
    monkeypatch.setattr(b, "fetch", lambda p: (fetched.append(p.name), cloud.discard(p.name)))
    monkeypatch.setattr(b, "_DL_REQUESTED", {})
    f = _get(base + "/v1/list?root=inbox&with_meta=1&fill_sha=1")["files"][0]
    assert f["downloaded"] is False and fetched == ["neu.pdf"]
    f = _get(base + "/v1/list?root=unterlagen&with_meta=1&fill_sha=1")["files"][0]
    assert f["path"] == "alt.pdf" and f["downloaded"] and not f["xattrs"] and fetched == ["neu.pdf"]
    req = urllib.request.Request(base + "/v1/file?root=unterlagen&path=alt.pdf", headers={"Authorization": "Bearer tok"})
    with urllib.request.urlopen(req) as r:  # Lesen lädt nach
        assert r.read() == b"A" and fetched == ["neu.pdf", "alt.pdf"]


@pytest.mark.skipif(b.WINDOWS, reason="Ordner der OneDrive-App auf dem Mac")
def test_choose_onedrive_as_place(tmp_path, monkeypatch):
    cloud = tmp_path / "CloudStorage"
    monkeypatch.setattr(b, "CLOUD_STORAGE", cloud)
    monkeypatch.setattr(b, "CONF_DIR", tmp_path / "conf")
    with pytest.raises(SystemExit):
        b.set_place("onedrive")
    for name in ("OneDrive-SharedLibraries-Firma", "OneDrive-Firma", "OneDrive-Verein"):
        (cloud / name).mkdir(parents=True)
    with pytest.raises(SystemExit):  # nicht raten
        b.set_place("onedrive")
    (cloud / "OneDrive-Persönlich").mkdir()
    (tmp_path / "conf").mkdir()
    (tmp_path / "conf/config.json").write_text('{"port": 8765, "allowed_clients": ["127.0.0.1"]}')
    b.set_place("onedrive")
    cfg = b.load_config()
    assert cfg["roots"]["inbox"] == str(cloud / "OneDrive-Persönlich/Ablagebiber/Eingang")
    assert cfg["allowed_clients"] == ["127.0.0.1"]
    b.set_place(str(cloud / "OneDrive-Firma"))
    assert "OneDrive-Firma" in b.load_config()["roots"]["unterlagen"]
    b.set_place("icloud")
    assert b.load_config()["roots"]["inbox"] == str(b.ICLOUD / "Ablagebiber/Eingang")
