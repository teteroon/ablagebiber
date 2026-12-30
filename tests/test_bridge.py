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


