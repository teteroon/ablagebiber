"""Client für das Sprachmodell.

Anbieter: ``mistral`` und ``openai`` (jede OpenAI-kompatible Schnittstelle, Basisadresse
einstellbar) sowie ``ollama`` (lokal). Antworten werden per JSON-Schema erzwungen.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

import aiohttp

log = logging.getLogger(__name__)

BASE_URLS = {"mistral": "https://api.mistral.ai/v1", "openai": "https://api.openai.com/v1",
             "ollama": "http://homeassistant.local:11434"}


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResult:
    data: dict
    model: str
    seconds: float
    prompt_tokens: int
    output_tokens: int


class TokenBudget:
    """Zählt die verbrauchten Tokens je Monat (in der App-Datenbank) und sperrt ab der Grenze."""

    def __init__(self, db, monthly_limit: int = 0):
        self.db = db
        self.limit = max(0, int(monthly_limit))

    def used(self) -> int:
        return int((self.db.meta_get("tokens", {}) or {}).get(time.strftime("%Y-%m"), 0))

    def add(self, n: int) -> None:
        data = self.db.meta_get("tokens", {}) or {}
        month = time.strftime("%Y-%m")
        data[month] = int(data.get(month, 0)) + int(n)
        self.db.meta_set("tokens", data)

    def exhausted(self) -> bool:
        return bool(self.limit) and self.used() >= self.limit


def _strict(schema: Any) -> Any:
    """Schema für ``strict``: jedes Objekt ohne zusätzliche Felder."""
    if isinstance(schema, dict):
        out = {k: _strict(v) for k, v in schema.items() if k != "maxItems"}
        if out.get("type") == "object":
            out["additionalProperties"] = False
        return out
    if isinstance(schema, list):
        return [_strict(x) for x in schema]
    return schema


class LLM:
    def __init__(self, provider: str, api_key: str, model: str, base_url: str = "", num_ctx: int = 8192,
                 timeout_s: int = 300, on_usage: Callable[[int], None] | None = None,
                 blocked: Callable[[], bool] | None = None):
        self.provider = provider
        self.base = (base_url or BASE_URLS[provider]).rstrip("/")
        self.api_key = api_key
        self.model = model
        self.num_ctx = num_ctx
        self.timeout_s = timeout_s
        self.on_usage = on_usage
        self.blocked = blocked
        self._session: aiohttp.ClientSession | None = None

    async def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            self._session = aiohttp.ClientSession(headers=headers)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def available_models(self) -> list[str]:
        """Modelle des Anbieters; dient zugleich als Erreichbarkeits- und Schlüsselprüfung."""
        url = self.base + ("/api/tags" if self.provider == "ollama" else "/models")
        s = await self.session()
        async with s.get(url, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status >= 400:
                raise LLMError(f"Modellliste: HTTP {r.status}")
            data = await r.json()
        items = data.get("models") if self.provider == "ollama" else data.get("data")
        return [m.get("name") or m.get("id") for m in items or []]

    def _request(self, model: str, system: str, user: str, schema: dict, num_ctx: int, seed: int,
                 temperature: float, images: list[bytes] | None) -> tuple[str, dict]:
        pictures = [base64.b64encode(b).decode() for b in images or []]
        if self.provider == "ollama":
            msg: dict[str, Any] = {"role": "user", "content": user}
            if pictures:
                msg["images"] = pictures
            return self.base + "/api/chat", {
                "model": model, "messages": [{"role": "system", "content": system}, msg], "format": schema,
                "stream": False, "think": False, "keep_alive": "2m",
                "options": {"temperature": temperature, "num_ctx": num_ctx, "seed": seed}}
        content: Any = user
        if pictures:
            content = [{"type": "text", "text": user}]
            for p in pictures:
                url = f"data:image/jpeg;base64,{p}"
                content.append({"type": "image_url", "image_url": url if self.provider == "mistral" else {"url": url}})
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "antwort", "schema": _strict(schema), "strict": True}},
            "temperature": temperature,
        }
        payload["random_seed" if self.provider == "mistral" else "seed"] = seed
        return self.base + "/chat/completions", payload

    def _parse(self, resp: dict) -> tuple[str, int, int]:
        if self.provider == "ollama":
            return (resp.get("message", {}).get("content", ""), resp.get("prompt_eval_count", 0) or 0,
                    resp.get("eval_count", 0) or 0)
        usage = resp.get("usage") or {}
        choices = resp.get("choices") or [{}]
        content = (choices[0].get("message") or {}).get("content") or ""
        if isinstance(content, list):
            content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
        return content, usage.get("prompt_tokens", 0) or 0, usage.get("completion_tokens", 0) or 0

    async def chat_json(self, system: str, user: str, schema: dict, model: str | None = None,
                        retries: int = 2, num_ctx: int | None = None, seed: int = 7,
                        temperature: float = 0, images: list[bytes] | None = None) -> LLMResult:
        if self.blocked and self.blocked():
            raise LLMError("Monatliche Token-Grenze erreicht")
        model = model or self.model
        url, payload = self._request(model, system, user, schema, num_ctx or self.num_ctx, seed, temperature, images)
        last: Exception | None = None
        attempt = 0
        while attempt <= retries:
            t0 = time.monotonic()
            try:
                s = await self.session()
                async with s.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=self.timeout_s)) as r:
                    body = await r.read()
                    status = r.status
                if status == 400 and b"think" in body and "think" in payload:
                    payload.pop("think")  # Modell ohne Denkmodus
                    continue
                if status == 400:
                    # Manche Modelle lehnen feste Temperatur oder Seed ab.
                    refused = [k for k in ("temperature", "seed", "random_seed") if k in payload and k.encode() in body]
                    if refused:
                        for k in refused:
                            payload.pop(k)
                        continue
                if status in (400, 422) and payload.get("response_format", {}).get("type") == "json_schema":
                    # Schnittstelle ohne JSON-Schema: nur JSON verlangen, Schema in den Prompt.
                    payload["response_format"] = {"type": "json_object"}
                    payload["messages"][0]["content"] = (
                        system + "\n\nAntworte als JSON nach diesem Schema:\n" + json.dumps(schema, ensure_ascii=False))
                    continue
                if status >= 400:
                    log.debug("Antwort des Anbieters: %r", body[:300])  # kann Inhalte spiegeln
                    raise LLMError(f"HTTP {status}")
                content, p_tokens, o_tokens = self._parse(json.loads(body))
                if self.on_usage:
                    self.on_usage(p_tokens + o_tokens)
                return LLMResult(data=parse_json(content), model=model, seconds=time.monotonic() - t0,
                                 prompt_tokens=p_tokens, output_tokens=o_tokens)
            except (aiohttp.ClientError, asyncio.TimeoutError, LLMError, ValueError) as e:
                last = e
                attempt += 1
                log.warning("LLM-Aufruf fehlgeschlagen (Versuch %s): %s", attempt, e)
                if attempt <= retries:
                    await asyncio.sleep(min(30, 3 * attempt))
        raise LLMError(f"LLM nicht erreichbar oder Antwort unbrauchbar: {last}")


def parse_json(content: str) -> dict:
    content = content.strip()
    if content.startswith("```"):
        content = content.strip("`")
        content = content[content.find("{"):]
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end < 0:
        raise ValueError(f"Keine JSON-Antwort ({len(content)} Zeichen)")  # kein Inhalt im Log
    return json.loads(content[start:end + 1])
