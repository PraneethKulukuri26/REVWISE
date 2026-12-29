"""Claude through the Claude Code program installed on this machine, using that program's own sign-in.

For local testing by the person who is signed in, and only when MODEL_PROVIDER=claude-code is set. Anything
used by other people needs an API key (packages/agent/claude.py). This module never sees the sign-in: it
starts the program and reads what it prints. All of Claude Code's own tools, plugins and settings are off.
"""

import asyncio
import json
import os
import shutil
import tempfile
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

from packages.agent.provider import (
    ModelProblem,
    ModelTurn,
    ToolCall,
    ToolSpec,
    Turn,
    Usage,
    UserTurn,
)

PROTOCOL = """

In this setup you cannot call tools directly. Reply with the list of tool calls you want made next. Their \
results will be in the next message. Use only the tools listed, and write each call's \
arguments as a JSON object in text."""
REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"tool": {"type": "string"}, "arguments_json": {"type": "string"}},
                "required": ["tool", "arguments_json"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["calls"],
    "additionalProperties": False,
}


class ClaudeCodeProvider:
    name = "claude-code"

    def __init__(self, model: str, program: Sequence[str] | None = None) -> None:
        found = shutil.which("claude")
        # A Windows batch file cannot pass the JSON arguments on intact, so only the native program is used.
        usable = found and not found.lower().endswith((".cmd", ".bat"))
        self.model, self.program = model, program or ([found] if usable else None)

    async def next_turn(self, system: str, turns: Sequence[Turn], tools: Sequence[ToolSpec]) -> ModelTurn:
        if self.program is None:
            raise ModelProblem("MODEL_NOT_CONFIGURED", "The native Claude Code program is not installed.")
        reply = await self._run(system + PROTOCOL, _conversation(turns, tools))
        content = reply.get("structured_output")
        if reply.get("is_error") or not isinstance(content, dict):
            status = reply.get("api_error_status")
            detail = f" (error {status})" if status else ""
            raise ModelProblem("MODEL_UNAVAILABLE", f"Claude Code gave no usable reply{detail}.")
        used = list(reply.get("modelUsage") or {})
        usage = reply.get("usage") or {}
        return ModelTurn(
            text="",
            calls=tuple(_call(c) for c in content.get("calls", ())),
            model_id=self.model if self.model in used or not used else used[0],
            usage=Usage(
                usage.get("input_tokens") or 0,
                usage.get("output_tokens") or 0,
                usage.get("cache_read_input_tokens") or 0,
                usage.get("cache_creation_input_tokens") or 0,
            ),
            raw=content,
        )

    async def _run(self, system: str, conversation: str) -> dict[str, Any]:
        arguments = [
            "-p", "--model", self.model, "--effort", "medium", "--output-format", "json",
            "--json-schema", json.dumps(REPLY_SCHEMA), "--system-prompt", system,
            "--tools", "", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
            "--no-session-persistence",
        ]  # fmt: skip
        with tempfile.TemporaryDirectory(prefix="revwise-") as empty:  # no project files within reach
            try:
                process = await asyncio.create_subprocess_exec(
                    *self.program, *arguments, cwd=empty, env=_environment(),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )  # fmt: skip
            except OSError as error:
                raise ModelProblem("MODEL_UNAVAILABLE", "Claude Code could not be started.") from error
            try:
                output, _ = await process.communicate(conversation.encode())
            finally:
                if process.returncode is None:  # cancelled by a time limit
                    process.kill()
                    await process.wait()
        try:
            reply = json.loads(output)
        except ValueError as error:
            message = "Claude Code gave no reply. Check `claude auth status` in a terminal."
            raise ModelProblem("MODEL_UNAVAILABLE", message) from error
        return reply if isinstance(reply, dict) else {}


def _environment() -> dict[str, str]:
    """Leave out other sign-ins, keys and settings, so that the program uses its own and sees no secrets."""
    private = ("ANTHROPIC", "CLAUDE", "DATABASE_URL", "REVWISE")
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(private)}


def _conversation(turns: Sequence[Turn], tools: Sequence[ToolSpec]) -> str:
    offered = [{"tool": t.name, "description": t.description, "arguments": t.schema} for t in tools]
    parts = ["Tools:\n" + json.dumps(offered, ensure_ascii=False)]
    for turn in turns:
        if isinstance(turn, UserTurn):
            parts.append(turn.text)
        elif isinstance(turn, ModelTurn):
            parts.append("You asked for these calls:\n" + json.dumps(turn.raw, ensure_ascii=False))
        else:
            results = [{"tool": r.name, "is_error": r.is_error, "result": r.content} for r in turn.results]
            parts.append("Their results, in the same order:\n" + json.dumps(results, ensure_ascii=False))
    return "\n\n".join(parts)


def _call(call: dict[str, Any]) -> ToolCall:
    arguments = call.get("arguments_json")
    try:
        arguments = json.loads(arguments)
    except (TypeError, ValueError):
        pass  # the loop refuses anything that is not an object
    return ToolCall(f"call_{uuid4().hex}", str(call.get("tool")), arguments)
