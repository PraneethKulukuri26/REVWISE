"""Google Gemini through the generateContent method of the Gemini API."""

import asyncio
import json
import time
from collections.abc import Sequence
from typing import Any
from urllib.parse import quote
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

API_URL = "https://generativelanguage.googleapis.com/v1beta/models"  # fixed, so the key goes nowhere else
NO_KEY = "No Gemini key was found. Put GEMINI_API_KEY in .env."
MAX_TOKENS = 16_000  # including the model's thinking
RETRY_AFTER_SECONDS = (1, 4)
LONGEST_WAIT = 20  # seconds; a free key often has to wait longer than an investigation may take
# When Google is overloaded, a refusal alone can take most of a minute. After this time there is no new try,
# so that the real reason is reported before the investigation's own time limit hides it.
NO_RETRY_AFTER = 40
_DECLINED = {"SAFETY", "RECITATION", "LANGUAGE", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}
_GARBLED = {"MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL", "MALFORMED_RESPONSE", "OTHER"}
_OWN_ID = "local_"  # for calls to which Gemini gave no id


class GeminiProvider:
    name = "gemini"

    def __init__(self, model: str, key: str | None, client: httpx.AsyncClient | None = None) -> None:
        if not key:
            raise ModelProblem("MODEL_NOT_CONFIGURED", NO_KEY)
        self.model = model.removeprefix("models/")
        self.url = f"{API_URL}/{quote(self.model, safe='')}:generateContent"
        # In a header and never in the address, because addresses end up in logs and error messages.
        self.headers = {"x-goog-api-key": key}
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(100, connect=10))

    async def next_turn(self, system: str, turns: Sequence[Turn], tools: Sequence[ToolSpec]) -> ModelTurn:
        request = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [_content(turn) for turn in turns],
            "tools": [
                {
                    "functionDeclarations": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "parametersJsonSchema": plain(t.schema),
                        }
                        for t in tools
                    ]
                }
            ],
            "generationConfig": {"maxOutputTokens": MAX_TOKENS},
        }
        reply, reason = await self._reply(request)
        if reason in _GARBLED:  # a second attempt can succeed
            reply, reason = await self._reply(request)
        if reason in _DECLINED:
            raise ModelProblem("MODEL_DECLINED", "The language model declined to answer this question.")
        if reason != "STOP":
            raise ModelProblem("MODEL_INCOMPLETE", f"The model stopped early ({reason}).")
        try:
            # Returned unchanged with the next request, because it carries the signatures of the thinking.
            content = {"role": "model"} | reply["candidates"][0].get("content", {})
            parts = content.setdefault("parts", [])
            calls = [p["functionCall"] for p in parts if "functionCall" in p]
            return ModelTurn(
                text="".join(p["text"] for p in parts if "text" in p and not p.get("thought")),
                calls=tuple(
                    ToolCall(c.get("id") or f"{_OWN_ID}{uuid4().hex}", str(c["name"]), c.get("args") or {})
                    for c in calls
                ),
                model_id=str(reply.get("modelVersion") or self.model).removeprefix("models/"),
                usage=_usage(reply.get("usageMetadata") or {}),
                raw=content,
            )
        except (KeyError, TypeError, AttributeError) as error:
            raise ModelProblem("MODEL_INCOMPLETE", "Gemini returned an unreadable reply.") from error

    async def _reply(self, request: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """The reply and why it ended."""
        response = await self._send(request)
        try:
            reply = response.json()
            if (reply.get("promptFeedback") or {}).get("blockReason"):
                return reply, "SAFETY"
            return reply, reply["candidates"][0].get("finishReason") or "STOP"
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            raise ModelProblem("MODEL_INCOMPLETE", "Gemini returned an unreadable reply.") from error

    async def _send(self, request: dict[str, Any]) -> httpx.Response:
        started = time.monotonic()
        for wait in (*RETRY_AFTER_SECONDS, None):
            try:
                response = await self.client.post(self.url, json=request, headers=self.headers)
            except httpx.TimeoutException as error:
                raise ModelProblem("MODEL_UNAVAILABLE", "Gemini did not answer in time.") from error
            except httpx.HTTPError as error:
                if wait is None or time.monotonic() - started > NO_RETRY_AFTER:
                    raise ModelProblem("MODEL_UNAVAILABLE", "The Gemini API could not be reached.") from error
                await asyncio.sleep(wait)
                continue
            if response.status_code == 200:
                return response
            asked = _asked_to_wait(response)
            temporary = response.status_code == 429 or response.status_code >= 500
            late = time.monotonic() - started > NO_RETRY_AFTER
            if wait is None or late or not temporary or asked > LONGEST_WAIT:
                break
            await asyncio.sleep(max(wait, asked))
        raise self._problem(response)

    def _problem(self, response: httpx.Response) -> ModelProblem:
        status = response.status_code
        # An invalid key is reported as 400, like a malformed request. Only the details tell them apart.
        if status in (401, 403) or (status == 400 and "API_KEY" in response.text):
            return ModelProblem("MODEL_NOT_CONFIGURED", "The Gemini key was not accepted.")
        if status == 404:
            return ModelProblem("MODEL_NOT_CONFIGURED", f"There is no Gemini model {self.model}.")
        if status == 429:
            message = "The limit of your Gemini key is reached. Try again later, or check its quota."
            return ModelProblem("MODEL_BUSY", message)
        if status == 503:
            message = (
                f"Google reports that {self.model} is overloaded. Try again later, or set another "
                "GEMINI_MODEL_ID."
            )
            return ModelProblem("MODEL_BUSY", message)
        code = "MODEL_UNAVAILABLE" if status >= 500 else "MODEL_REJECTED_REQUEST"
        return ModelProblem(code, f"The Gemini API returned error {status}.")


def _asked_to_wait(response: httpx.Response) -> float:
    """The seconds Google asks to wait, given as {"retryDelay": "17s"} in the details of the error."""
    try:
        details = response.json()["error"]["details"]
        return max(float(d["retryDelay"].removesuffix("s")) for d in details if "retryDelay" in d)
    except (ValueError, KeyError, TypeError, AttributeError):
        return 0.0


def _usage(u: dict[str, int]) -> Usage:
    cached = u.get("cachedContentTokenCount") or 0
    return Usage(
        # The count of the prompt includes the cached part, which costs less.
        input_tokens=(u.get("promptTokenCount") or 0) - cached,
        output_tokens=(u.get("candidatesTokenCount") or 0) + (u.get("thoughtsTokenCount") or 0),
        cache_read_tokens=cached,
    )


def _content(turn: Turn) -> dict[str, Any]:
    if isinstance(turn, UserTurn):
        return {"role": "user", "parts": [{"text": turn.text}]}
    if isinstance(turn, ModelTurn):
        return turn.raw
    parts = []
    for r in turn.results:
        answer: dict[str, Any] = {"name": r.name, "response": _response(r.content, r.is_error)}
        if not r.call_id.startswith(_OWN_ID):
            answer["id"] = r.call_id
        parts.append({"functionResponse": answer})
    return {"role": "user", "parts": parts}


def _response(content: str, is_error: bool) -> dict[str, Any]:
    """Gemini wants an object. Most results are one already; the others are plain sentences."""
    try:
        value = json.loads(content)
    except ValueError:
        value = content
    return value if isinstance(value, dict) else {"error" if is_error else "result": value}


def plain(schema: dict[str, Any]) -> dict[str, Any]:
    """The simple part of JSON Schema that Google documents: no references and no formats.

    The full schema is checked before a tool runs, whatever the model was told.
    """
    reduced = strict(schema)
    definitions = reduced.pop("$defs", {})

    def inline(value: Any) -> Any:
        if isinstance(value, list):
            return [inline(v) for v in value]
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            known = definitions[value["$ref"].rsplit("/", 1)[1]]
            return inline(known | {k: v for k, v in value.items() if k != "$ref"})
        if "const" in value:
            value = {k: v for k, v in value.items() if k != "const"} | {"enum": [value["const"]]}
        return {
            k: {name: inline(v) for name, v in value[k].items()} if k == "properties" else inline(value[k])
            for k in value
            if k != "format"
        }

    return inline(reduced)
