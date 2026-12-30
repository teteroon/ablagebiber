import hashlib
import json

from ablagebiber.storage import StorageError
from ablagebiber.llm import LLMResult


class FakeBridge:
    def __init__(self):
        self.fs = {"inbox": {}, "unterlagen": {}}
        self.tags_ = {}
        self.x = {}
        self.deleted = []
        self.packages = {}  # (root, pfad) -> PDF-Export eines iWork-Pakets
        self.list_calls = []
        self.fail_delete = None  # Grund, mit dem delete verweigert wird
        self.fail_write = None  # Pfadendung, bei der write mit 500 scheitert
        self.fail_move = False
        self.moved = {}  # (root, pfad) -> Inhalt verschobener Pakete

    async def health(self):
        return {"ok": True}

    async def list(self, root, with_meta=True, fill_sha=False):
        self.list_calls.append({"root": root, "with_meta": with_meta, "fill_sha": fill_sha})
        out = []
        for p, d in self.fs[root].items():
            out.append({"path": p, "size": len(d), "mtime": 0, "downloaded": True,
                        "tags": self.tags_.get((root, p), []), "xattrs": self.x.get((root, p), {})})
        for (r, p), pdf in self.packages.items():
            if r == root:
                out.append({"path": p, "size": 1, "mtime": 0, "downloaded": True, "package": True,
                            "tags": self.tags_.get((root, p), []), "xattrs": {}})
        return out

    async def convert_office(self, root, path):
        if (root, path) in self.packages:
            return self.packages[(root, path)]
        raise StorageError(500, "kein Export im Fake")

    async def read(self, root, path):
        if (root, path) in self.packages:
            raise StorageError(400, "Pfad ist ein Ordner bzw. iWork-Paket")
        if path not in self.fs[root]:
            raise StorageError(404, "nicht gefunden")
        return self.fs[root][path]

    async def write(self, root, path, data, tags=None, xattrs=None):
        if self.fail_write and path.endswith(self.fail_write):
            raise StorageError(500, "Schreiben fehlgeschlagen (Fake)")
        final = path
        n = 2
        while final in self.fs[root]:
            stem, ext = path.rsplit(".", 1)
            final = f"{stem} ({n}).{ext}"
            n += 1
        self.fs[root][final] = data
        self.tags_[(root, final)] = list(tags or [])
        self.x[(root, final)] = dict(xattrs or {})
        return {"path": final, "sha256": hashlib.sha256(data).hexdigest(), "tags": tags, "tags_ok": True}

    async def tags(self, root, path, add=None, remove=None):
        cur = [t for t in self.tags_.get((root, path), []) if t not in (remove or [])] + list(add or [])
        self.tags_[(root, path)] = cur
        return cur

    async def set_xattrs(self, root, path, values):
        self.x.setdefault((root, path), {}).update(values)

    async def delete(self, root, path, expect_sha256, keep_copies):
        if self.fail_delete:
            return {"deleted": False, "reason": self.fail_delete}
        for k in keep_copies:
            if not k.get("sha256"):
                raise StorageError(400, "keep_copies brauchen eine Prüfsumme (sha256)")
            if k["path"] not in self.fs[k["root"]]:
                return {"deleted": False, "reason": f"Kopie fehlt: {k['path']}"}
            if hashlib.sha256(self.fs[k["root"]][k["path"]]).hexdigest() != k["sha256"]:
                return {"deleted": False, "reason": f"Prüfsumme der Kopie weicht ab: {k['path']}"}
        if (root, path) in self.packages:
            del self.packages[(root, path)]
            self.deleted.append((root, path))
            return {"deleted": True}
        if path not in self.fs[root]:
            return {"deleted": False, "reason": "Datei existiert nicht mehr"}
        if expect_sha256 and hashlib.sha256(self.fs[root][path]).hexdigest() != expect_sha256:
            return {"deleted": False, "reason": "Datei hat sich geändert"}
        self.fs[root].pop(path, None)
        self.deleted.append((root, path))
        return {"deleted": True}

    async def move(self, root, path, dst_root, dst_path, tags=None, xattrs=None):
        if self.fail_move:
            raise StorageError(500, "Verschieben fehlgeschlagen (Fake)")
        if (root, path) not in self.packages:
            raise StorageError(404, "nicht gefunden")
        self.moved[(dst_root, dst_path)] = self.packages.pop((root, path))
        self.tags_[(dst_root, dst_path)] = list(tags or [])
        return {"path": dst_path, "moved": True}

    async def cleanup(self, root="inbox"):
        return {"removed": []}

    async def close(self):
        pass


class FakeLLM:
    model = "fake:1b"
    num_ctx = 8192

    def __init__(self, answer=None, second=None):
        self.answer = answer or {}
        self.second = second
        self.calls = []

    async def available_models(self):
        return [self.model]

    async def chat_json(self, system, user, schema, model=None, retries=2, num_ctx=None, seed=7, temperature=0, images=None):
        self.calls.append({"user": user, "schema": schema})
        props = schema.get("properties", {})
        if "dokumenttyp" in props:
            n = sum(1 for c in self.calls if "dokumenttyp" in c["schema"].get("properties", {}))
            data = self.second if (n > 1 and self.second) else self.answer
        elif "auswahl" in props:
            data = {"auswahl": "neu"}
        else:
            data = {p: False for p in props}
        return LLMResult(data=dict(data), model=model or self.model, seconds=0.1, prompt_tokens=1, output_tokens=1)

    async def close(self):
        pass
