"""Eigenheiten der Bridge unter Windows. Läuft vollständig nur dort, die Namensregeln überall."""
import hashlib
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import pytest

import ablagebiber_bridge as b

nur_windows = pytest.mark.skipif(not b.WINDOWS, reason="nur unter Windows")
sha = lambda x: hashlib.sha256(x).hexdigest()


@pytest.fixture
def call(tmp_path):
    base = tmp_path / "OneDrive"
    inbox, unt = base / "Eingang", base / "Unterlagen"
    inbox.mkdir(parents=True)
    unt.mkdir()
    br = b.Bridge({"roots": {"inbox": str(inbox), "unterlagen": str(unt)}, "trash": str(tmp_path / "Papierkorb"),
                   "allowed_clients": []}, "tok")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), b.make_handler(br))
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def do(method, path, data=None, **headers):
        body = data if isinstance(data, (bytes, type(None))) else json.dumps(data).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}{path}", data=body, method=method,
                                     headers={"Authorization": "Bearer tok"} | headers)
        try:
            with urllib.request.urlopen(req) as r:
                raw = r.read()
                return r.status, json.loads(raw) if "json" in r.headers["Content-Type"] else raw
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    do.inbox, do.unt, do.trash = inbox, unt, tmp_path / "Papierkorb"
    yield do
    srv.shutdown()


def put(call, path, data, tags=(), xattrs=None):
    return call("PUT", f"/v1/file?root=unterlagen&path={quote(path)}", data, **{
        "X-Ablagebiber-SHA256": sha(data), "X-Ablagebiber-Tags": quote(json.dumps(list(tags))),
        "X-Ablagebiber-Xattrs": quote(json.dumps(xattrs or {}))})


def test_names_and_length(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "WINDOWS", True)
    name = lambda rel: b.target_path(tmp_path, rel).relative_to(tmp_path).as_posix()
    assert name("Muster Co./a?b.pdf") == "Muster Co/a-b.pdf"
    assert name("Con/nul.pdf") == "-Con/-nul.pdf"
    long = b.target_path(tmp_path, "Rechnungen/" + "x" * 300 + " - 14.03.2026.pdf")
    assert len(str(long)) < b.MAX_WINDOWS_PATH and long.name.endswith("x - 14.03.2026.pdf")
    for bad in ("../a.pdf", "a/../../b.pdf", "_neu/a.pdf", ""):
        with pytest.raises(b.PathError):
            b.target_path(tmp_path, bad)
    for bad in ("a.pdf:strom", "C:/a.pdf", "..\\a.pdf"):
        with pytest.raises(b.PathError):
            b.resolve(tmp_path, bad)


def test_onedrive_folder_prefers_the_private_account(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "WINDOWS", True)
    for key, name in (("OneDrive", "Firma"), ("OneDriveConsumer", "Privat")):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(key, str(tmp_path / name))
    assert b.onedrive_folder() == tmp_path / "Privat"
    monkeypatch.delenv("OneDriveConsumer")
    assert b.onedrive_folder() == tmp_path / "Firma"
    monkeypatch.delenv("OneDrive")
    with pytest.raises(SystemExit):
        b.onedrive_folder()


@nur_windows
def test_tags_and_attributes_follow_the_file(call):
    meta = json.dumps({"source_sha256": sha(b"S"), "ort": "Müllerstraße"})
    code, w = put(call, "Verträge/a.pdf", b"A", ["Max", "Prüfen"], {"app.ablagebiber.meta": meta})
    assert code == 200 and w["path"] == "Verträge/a.pdf" and w["tags_ok"] and w["sha256"] == sha(b"A")
    p = call.unt / "Verträge/a.pdf"
    before = p.stat().st_mtime_ns
    assert call("POST", "/v1/tags", {"root": "unterlagen", "path": w["path"], "remove": ["Prüfen"],
                                     "add": ["Nicht verarbeitbar\n6"]})[1]["tags"] == ["Max", "Nicht verarbeitbar"]
    assert p.stat().st_mtime_ns == before and p.read_bytes() == b"A"
    p.rename(call.unt / "b.pdf")  # von Hand verschoben
    f = call("GET", "/v1/list?root=unterlagen&with_meta=1&fill_sha=1")[1]["files"]
    assert [x["path"] for x in f] == ["b.pdf"] and f[0]["tags"] == ["Max", "Nicht verarbeitbar"]
    assert f[0]["xattrs"] == {"app.ablagebiber.meta": meta, "app.ablagebiber.sha256": sha(b"A")}


@nur_windows
def test_never_overwrites_and_deletes_only_with_copy(call):
    assert put(call, "K/a.pdf", b"A")[1]["path"] == "K/a.pdf"
    assert put(call, "k/A.pdf", b"B")[1]["path"].endswith("A (2).pdf")
    (call.inbox / "scan.pdf").write_bytes(b"A")
    keep = [{"root": "unterlagen", "path": "K/A (2).pdf", "sha256": sha(b"B")}]
    body = {"root": "inbox", "path": "scan.pdf", "expect_sha256": sha(b"A"), "keep_copies": keep}
    assert not call("POST", "/v1/delete", body)[1]["deleted"] and (call.inbox / "scan.pdf").exists()
    keep[0] = {"root": "unterlagen", "path": "K/a.pdf", "sha256": sha(b"A")}
    assert call("POST", "/v1/delete", body)[1]["deleted"]
    assert [p.read_bytes() for p in call.trash.rglob("*.pdf")] == [b"A"]
    assert call("GET", "/v1/file?root=unterlagen&path=" + quote("K/a.pdf:app.ablagebiber"))[0] == 400


@nur_windows
def test_locked_file_and_office(call):
    (call.inbox / "a.docx").write_bytes(b"D")
    assert call("POST", "/v1/convert/office", {"root": "inbox", "path": "a.docx"})[0] == 415
    (call.inbox / "~$a.docx").write_bytes(b"x")
    (call.inbox / "leer").mkdir()
    assert [f["path"] for f in call("GET", "/v1/list?root=inbox")[1]["files"]] == ["a.docx"]
    assert call("POST", "/v1/cleanup", {"root": "inbox"})[1]["removed"] == ["leer"]


@nur_windows
def test_cloud_only_attribute(tmp_path):
    import ctypes
    p = Path(tmp_path / "a.pdf")
    p.write_bytes(b"A")
    assert not b.dataless(p)
    ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x1000)  # FILE_ATTRIBUTE_OFFLINE
    assert b.dataless(p) and not b.is_downloaded(p)
