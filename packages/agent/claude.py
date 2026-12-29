"""Claude through the Anthropic Messages API."""

from collections.abc import Sequence
from typing import Any

import anthropic

from packages.agent.provider import (
    ModelProblem,
    ModelTurn,
    ToolCall,
    ToolSpec,
    Turn,
    Usage,
    UserTurn,
)

API_URL = "https://api.anthropic.com"  # stated here so that a stray ANTHROPIC_BASE_URL cannot redirect it
NO_KEY = "No Anthropic key was found. Put ANTHROPIC_API_KEY in .env."
MAX_TOKENS = 16_000
EFFORT = "medium"
# If a safety filter declines a request, the API may answer with another Claude model. The answer records
# which model really replied.
_WITH_FALLBACK = ("claude-opus-5", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-fable-5")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_KEPT_KEYWORDS = {
    "type", "properties", "required", "additionalProperties", "items", "enum", "const", "anyOf", "$ref",
    "$defs", "description", "format",
}  # fmt: skip


class ClaudeProvider:
    name = "anthropic"

    def __init__(self, model: str, client: anthropic.AsyncAnthropic | None = None) -> None:
        self.model = model
        # Uses ANTHROPIC_API_KEY, or a sign-in made with `ant auth login`.
        try:
            self.client = client or anthropic.AsyncAnthropic(base_url=API_URL, timeout=100, max_retries=2)
        except anthropic.AnthropicError as error:
            raise ModelProblem("MODEL_NOT_CONFIGURED", NO_KEY) from error

    async def next_turn(self, system: str, turns: Sequence[Turn], tools: Sequence[ToolSpec]) -> ModelTurn:
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "messages": [_message(turn) for turn in turns],
            "tools": [
                {
                    "name": t.name,
                    "description": t.description,
                    "strict": True,
                    "input_schema": strict(t.schema),
                }
                for t in tools
            ],
            "output_config": {"effort": EFFORT},
            "cache_control": {"type": "ephemeral"},
        }
        if self.model.startswith(_WITH_FALLBACK):
            request |= {"betas": [_FALLBACK_BETA], "fallbacks": "default"}
        reply = await self._send(request)
        if reply.stop_reason == "schema_enforcement_failed":  # a second attempt can succeed
            reply = await self._send(request)
        if reply.stop_reason == "refusal":
            raise ModelProblem("MODEL_DECLINED", "The language model declined to answer this question.")
        if reply.stop_reason not in ("tool_use", "end_turn"):
            raise ModelProblem("MODEL_INCOMPLETE", f"The model stopped early ({reply.stop_reason}).")
        content = _after_fallback(reply.content)
        # Calls are complete, and safe to run, only when the reply stopped for them.
        calls = [b for b in content if b.type == "tool_use"] if reply.stop_reason == "tool_use" else []
        usage = reply.usage
        return ModelTurn(
            text="".join(b.text for b in content if b.type == "text"),
            calls=tuple(ToolCall(b.id, b.name, b.input) for b in calls),
            model_id=reply.model,
            usage=Usage(
                usage.input_tokens,
                usage.output_tokens,
                usage.cache_read_input_tokens or 0,
                usage.cache_creation_input_tokens or 0,
            ),
            raw=content,
        )

    async def _send(self, request: dict[str, Any]) -> Any:
        try:
            return await self.client.beta.messages.create(**request)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as error:
            message = "The Anthropic key or sign-in was not accepted."
            raise ModelProblem("MODEL_NOT_CONFIGURED", message) from error
        except anthropic.NotFoundError as error:
            raise ModelProblem("MODEL_NOT_CONFIGURED", f"There is no model {self.model}.") from error
        except anthropic.RateLimitError as error:
            raise ModelProblem("MODEL_BUSY", "The language model is busy. Try again later.") from error
        except anthropic.APIStatusError as error:
            code = "MODEL_UNAVAILABLE" if error.status_code >= 500 else "MODEL_REJECTED_REQUEST"
            raise ModelProblem(code, f"The Anthropic API returned error {error.status_code}.") from error
        except anthropic.APIConnectionError as error:
            raise ModelProblem("MODEL_UNAVAILABLE", "The Anthropic API could not be reached.") from error
        except (anthropic.AnthropicError, TypeError) as error:  # raised before sending if there is no key
            raise ModelProblem("MODEL_NOT_CONFIGURED", NO_KEY) from error


def _message(turn: Turn) -> dict[str, Any]:
    if isinstance(turn, UserTurn):
        return {"role": "user", "content": turn.text}
    if isinstance(turn, ModelTurn):
        return {"role": "assistant", "content": turn.raw}  # unchanged, as the API requires for its thinking
    return {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": r.call_id, "content": r.content, "is_error": r.is_error}
            for r in turn.results
        ],
    }


def _after_fallback(content: list[Any]) -> list[Any]:
    """If another model took over midway, drop the first model's unfinished thinking and tool calls."""
    switches = [i for i, block in enumerate(content) if block.type == "fallback"]
    if not switches:
        return list(content)
    unfinished = {"thinking", "redacted_thinking", "tool_use"}
    return [b for i, b in enumerate(content) if i >= switches[-1] or b.type not in unfinished]


def strict(schema: Any) -> Any:
    """The part of JSON Schema that strict tools accept. The full schema is checked separately."""
    if isinstance(schema, list):
        return [strict(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    options = [s for s in schema.get("anyOf", ()) if s != {"type": "null"}]
    if len(options) == 1:  # an optional value: it can simply be left out
        return strict({k: v for k, v in schema.items() if k != "anyOf"} | options[0])
    result = {}
    for key, value in schema.items():
        if key in ("properties", "$defs"):
            result[key] = {name: strict(s) for name, s in value.items()}
        elif key in _KEPT_KEYWORDS:
            result[key] = strict(value) if key in ("items", "anyOf") else value
    if result.get("type") == "object":
        result["additionalProperties"] = False
    return result
