import asyncio
import json

from aiohttp import web
from aiohttp.test_utils import TestServer

from ablagebiber import household, taxonomy
from ablagebiber.classifier import Classifier, schema, system_prompt
from ablagebiber.config import load
from ablagebiber.db import DB
from ablagebiber.institutions import Institutions
from ablagebiber.llm import LLM, LLMError, TokenBudget
from fakes import FakeLLM
from test_pipeline import ANSWER


def test_options_configure_household_and_folders(tmp_path):
    p = tmp_path / "options.json"
    p.write_text(json.dumps({"family_name": "Beispiel", "household": [{"name": "Kim", "former_names": "Alt, Uralt"}],
                             "folder_contracts": "Contracts", "storage": "quatsch", "llm_monthly_token_limit": 5}))
    cfg = load(p)
    assert cfg.storage == "local" and cfg.llm_monthly_token_limit == 5
    household.configure(cfg.family_name, cfg.household)
    taxonomy.set_folder_names(cfg.folder_names())
    assert household.PERSONEN == ["Kim"] and set(household.surnames()) == {"beispiel", "alt", "uralt"}
    assert taxonomy.folder_for("Vertrag") == "Contracts"
    assert taxonomy.target_folder("Vertrag", [], "Musterfunk", None, None) == "Contracts/Musterfunk"
    assert "Kim Beispiel (früher: Kim Alt, Kim Uralt)" in system_prompt("Meine Regel")
    assert "Meine Regel" in system_prompt("Meine Regel")


def test_empty_household_gives_no_person_tags(tmp_path):
    household.configure("", [])
    assert schema()["properties"]["personen"]["maxItems"] == 0
    assert not household.mentions_surname("irgendein Text")
    llm = FakeLLM(dict(ANSWER, personen=["Jemand"]))
    c = asyncio.run(Classifier(llm, Institutions(DB(tmp_path / "d.db"))).classify(
        ["Sparkasse Musterstadt Kontoauszug Datum: 14.03.2026 Herrn Jemand Anders Kontostand 1,00 EUR"]))
    assert c.personen == [] and c.doc_type == "Kontoauszug"


def test_providers_request_format_usage_and_fallback(tmp_path):
    seen = []

    async def chat(req):
        body = await req.json()
        seen.append(body)
        if body.get("response_format", {}).get("type") == "json_schema" and body["model"] == "alt":
            return web.json_response({"error": "unsupported"}, status=400)
        return web.json_response({"choices": [{"message": {"content": '{"a": 1}'}}],
                                  "usage": {"prompt_tokens": 7, "completion_tokens": 3}})

    async def run():
        app = web.Application()
        app.router.add_post("/v1/chat/completions", chat)
        async with TestServer(app) as server:
            db = DB(tmp_path / "t.db")
            budget = TokenBudget(db, 25)
            spec = {"type": "object", "properties": {"a": {"type": "number"}}, "required": ["a"]}
            for provider in ("mistral", "openai"):
                llm = LLM(provider, "key", "m", str(server.make_url("/v1")), on_usage=budget.add,
                          blocked=budget.exhausted)
                r = await llm.chat_json("s", "u", spec, images=[b"x"])
                assert r.data == {"a": 1}
                await llm.close()
            assert isinstance(seen[0]["messages"][1]["content"][1]["image_url"], str)
            assert seen[1]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg")
            assert seen[0]["response_format"]["json_schema"]["schema"]["additionalProperties"] is False
            llm = LLM("openai", "key", "alt", str(server.make_url("/v1")), on_usage=budget.add,
                      blocked=budget.exhausted)
            assert (await llm.chat_json("s", "u", spec)).data == {"a": 1}
            assert seen[-1]["response_format"] == {"type": "json_object"}
            assert budget.used() == 30 and budget.exhausted()
            try:
                await llm.chat_json("s", "u", spec)
                raise AssertionError("Grenze ignoriert")
            except LLMError:
                pass
            await llm.close()
    asyncio.run(run())
