"""Small client for an Ollama /api/chat server."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx


class OllamaError(Exception):
    pass


class Ollama:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def complete(self, base: str, model: str, messages: list[dict], options: dict) -> str:
        url = base.rstrip("/") + "/api/chat"
        try:
            response = await self.client.post(
                url,
                json={"model": model, "messages": messages, "stream": False, "options": options},
                timeout=httpx.Timeout(connect=10, read=180, write=30, pool=10),
            )
        except httpx.HTTPError as exc:
            raise OllamaError(str(exc)) from exc
        if response.status_code >= 400:
            raise OllamaError(_error_text(response.text))
        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise OllamaError("Ollama returned a response that was not JSON.") from exc
        if data.get("error"):
            raise OllamaError(str(data["error"]))
        return str(data.get("message", {}).get("content") or "")

    async def stream(
        self, base: str, model: str, messages: list[dict], options: dict
    ) -> AsyncIterator[str]:
        url = base.rstrip("/") + "/api/chat"
        try:
            async with self.client.stream(
                "POST",
                url,
                json={"model": model, "messages": messages, "stream": True, "options": options},
                timeout=httpx.Timeout(connect=10, read=None, write=30, pool=10),
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode(errors="replace")
                    raise OllamaError(_error_text(body))
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if data.get("error"):
                        raise OllamaError(str(data["error"]))
                    chunk = data.get("message", {}).get("content") or ""
                    if chunk:
                        yield chunk
                    if data.get("done"):
                        break
        except httpx.HTTPError as exc:
            raise OllamaError(str(exc)) from exc


def _error_text(body: str) -> str:
    text = body.strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text[:300] or "Ollama request failed."
    if isinstance(data, dict) and data.get("error"):
        return str(data["error"])[:300]
    return text[:300] or "Ollama request failed."


def friendly_error(exc: OllamaError, *, role: str, url: str, model: str) -> str:
    detail = str(exc).lower()
    if "not found" in detail or "try pulling" in detail:
        return f"The {role} does not have {model} yet. Pull it with Ollama on that machine."
    if "connect" in detail or "connection" in detail or "timed out" in detail or "refused" in detail:
        return f"The {role} at {url} is not running. Start Ollama there and try again."
    short = str(exc).strip().splitlines()[0][:180]
    return f"The {role} hit an error: {short}"
