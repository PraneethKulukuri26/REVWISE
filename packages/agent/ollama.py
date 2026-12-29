"""A local model, such as Qwen, through Ollama."""

import asyncio
import json
import re
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

import httpx2 as httpx

from packages.agent.claude import strict
from packages.agent.provider import (
    ModelProblem,
    ModelTurn,
    ToolCall,
    ToolSpec,
    Turn,
    Usage,
    UserTurn,
)

# Ollama's default is too small for the tool results and would silently cut them.
CONTEXT_TOKENS = 12_288
# If its model process crashes, for example when the graphics card is full, Ollama starts a new one.
RETRY_AFTER_SECONDS = 2


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        model: str,
        url: str,
        client: httpx.AsyncClient | None = None,
        gpu_layers: int | None = None,
    ) -> None:
        self.model, self.url = model, url.rstrip("/")
        self.options = {"temperature": 0, "num_ctx": CONTEXT_TOKENS}
        if gpu_layers is not None:
            self.options["num_gpu"] = gpu_layers
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5))

    async def next_turn(self, system: str, turns: Sequence[Turn], tools: Sequence[ToolSpec]) -> ModelTurn:
        body = {
            "model": self.model,
            "stream": False,
            "options": self.options,
            "messages": [{"role": "system", "content": system}, *(m for t in turns for m in _messages(t))],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": strict(t.schema),
                    },
                }
                for t in tools
            ],
        }
        try:
            response = await self._post(body)
        except httpx.HTTPError as error:
            message = f"Ollama could not be reached at {self.url}."
            raise ModelProblem("MODEL_UNAVAILABLE", message) from error
        if response.status_code == 404:
            message = f"Ollama does not have {self.model}. Run: ollama pull {self.model}"
            raise ModelProblem("MODEL_NOT_CONFIGURED", message)
        if response.status_code != 200:
            raise ModelProblem("MODEL_UNAVAILABLE", f"Ollama returned error {response.status_code}.")
        try:
            reply = response.json()
            message = reply["message"]
            calls = tuple(_call(c["function"]) for c in message.get("tool_calls") or ())
            calls = calls or _written_calls(message.get("content") or "", tools)
        except (ValueError, KeyError, TypeError) as error:
            raise ModelProblem("MODEL_INCOMPLETE", "Ollama returned an unreadable reply.") from error
        return ModelTurn(
            text=message.get("content") or "",
            calls=calls,
            model_id=reply.get("model", self.model),
            usage=Usage(reply.get("prompt_eval_count") or 0, reply.get("eval_count") or 0),
            raw=message,
        )

    async def _post(self, body: dict[str, Any]) -> httpx.Response:
        """Ask once more after a crash or a lost connection, but not after a timeout."""
        try:
            response = await self.client.post(f"{self.url}/api/chat", json=body)
            if response.status_code < 500:
                return response
        except httpx.TimeoutException:
            raise
        except httpx.HTTPError:
            pass
        await asyncio.sleep(RETRY_AFTER_SECONDS)
        return await self.client.post(f"{self.url}/api/chat", json=body)


def _written_calls(text: str, tools: Sequence[ToolSpec]) -> tuple[ToolCall, ...]:
    """Small models sometimes write a call as text, like submit_answer({"status": ...}), instead of making it.

    Only offered tools with a complete JSON object count. Such a call is checked like any other.
    """
    found = []
    names = "|".join(re.escape(t.name) for t in tools)
    for match in re.finditer(rf"\b({names})\s*\(\s*(?=\{{)", text):
        try:
            arguments, _ = json.JSONDecoder().raw_decode(text, match.end())
        except ValueError:
            continue
        found.append(_call({"name": match[1], "arguments": arguments}))
    return tuple(found) or _unnamed_call(text, tools)


def _unnamed_call(text: str, tools: Sequence[ToolSpec]) -> tuple[ToolCall, ...]:
    """A reply that is nothing but one JSON object, if it fits exactly one tool."""
    try:
        value = json.loads(re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text))
    except ValueError:
        return ()
    if not isinstance(value, dict) or not value:
        return ()
    if set(value) == {"name", "arguments"} and value["name"] in {t.name for t in tools}:
        return (_call(value),)
    fitting = [
        t.name
        for t in tools
        if set(t.schema.get("required", ())) <= set(value) <= set(t.schema.get("properties", ()))
    ]
    return (_call({"name": fitting[0], "arguments": value}),) if len(fitting) == 1 else ()


def _call(function: dict[str, Any]) -> ToolCall:
    arguments = function.get("arguments")
    if isinstance(arguments, str):  # some models return the arguments as text
        try:
            arguments = json.loads(arguments)
        except ValueError:
            pass
    return ToolCall(f"call_{uuid4().hex}", str(function["name"]), arguments)


def _messages(turn: Turn) -> list[dict[str, Any]]:
    if isinstance(turn, UserTurn):
        return [{"role": "user", "content": turn.text}]
    if isinstance(turn, ModelTurn):
        return [turn.raw]
    return [{"role": "tool", "tool_name": r.name, "content": r.content} for r in turn.results]
