"""Claude through the Claude Agent SDK, which runs the conversation itself.

The SDK only decides when to call which tool. It gets the same tools as every other model, through an MCP
server that hands each call to the investigation. So the limits, the refusals, the stored steps and the checks
of the answer are the same, whoever runs the loop.

The SDK starts the Claude Code program. Here it has none of its own tools, so it cannot read files, run
commands or go online by itself. It loads no personal settings or connectors, works in an empty folder, and
does not get this application's other secrets.
"""

import asyncio
import os
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool, ToolAnnotations

from packages.agent.provider import AgentRun, Handle, ModelProblem, ToolCall, ToolSpec, Usage

EFFORT = "medium"
SERVER = "revwise"
_REMINDER = "Finish by calling submit_answer."
# Everything the program could read from this process and does not need.
_PRIVATE = ("ANTHROPIC", "CLAUDE", "GEMINI", "GOOGLE", "OPENAI", "OLLAMA", "DATABASE", "POSTGRES", "PG",
            "AWS", "REVWISE", "SLACK", "GITHUB", "GH_", "STORAGE_DIR")  # fmt: skip


class AgentSdkProvider:
    name = "claude-agent-sdk"

    def __init__(self, model: str, key: str | None, own_sign_in: bool = False, program: str | None = None):
        """`own_sign_in` uses the sign-in of the person at this computer instead of a key: for local testing
        only. Anthropic does not allow it in anything offered to other people."""
        self.model, self.key, self.own_sign_in, self.program = model, key, own_sign_in, program

    async def investigate(
        self, system: str, opening: str, tools: Sequence[ToolSpec], handle: Handle, max_turns: int
    ) -> AgentRun:
        if not self.key and not self.own_sign_in:
            raise ModelProblem("MODEL_NOT_CONFIGURED", "ANTHROPIC_API_KEY is not set.")
        try:
            import claude_agent_sdk as sdk
        except ImportError as error:
            message = "The Claude Agent SDK is not installed. Run: uv sync --extra agent-sdk"
            raise ModelProblem("MODEL_NOT_CONFIGURED", message) from error

        finished = asyncio.Event()

        async def use(call: ToolCall) -> tuple[str, bool]:
            result, done = await handle(call)
            if done:
                finished.set()
            return result.content, result.is_error

        async def stop_when_finished(*_: Any) -> dict[str, Any]:
            return {"continue_": False, "stopReason": "finished"} if finished.is_set() else {}

        hook = [sdk.HookMatcher(hooks=[stop_when_finished])]
        with tempfile.TemporaryDirectory(prefix="revwise-", ignore_cleanup_errors=True) as folder:
            work, home = Path(folder, "work"), Path(folder, "home")
            work.mkdir()
            home.mkdir()
            options = sdk.ClaudeAgentOptions(
                model=self.model,
                effort=EFFORT,
                system_prompt=system,
                tools=[],  # none of the program's own
                mcp_servers={SERVER: {"type": "sdk", "name": SERVER, "instance": _server(tools, use)}},
                strict_mcp_config=True,
                allowed_tools=[f"mcp__{SERVER}__{t.name}" for t in tools],
                permission_mode="dontAsk",  # refuses whatever is not allowed above
                setting_sources=[],
                skills=[],
                max_turns=max_turns,
                hooks={"PostToolUse": hook, "PostToolUseFailure": hook},
                cwd=work,
                cli_path=self.program,
                env=_environment(os.environ, self.key, home),
                extra_args={"no-session-persistence": None},
                stderr=lambda _: None,  # may repeat the question, which does not belong in a log
            )
            try:
                return await self._talk(sdk, options, opening, finished)
            except sdk.ClaudeSDKError as error:
                message = f"The Claude Agent SDK stopped unexpectedly ({type(error).__name__})."
                raise ModelProblem("MODEL_UNAVAILABLE", message) from error

    async def _talk(self, sdk: Any, options: Any, opening: str, finished: asyncio.Event) -> AgentRun:
        run = AgentRun(self.model)
        async with sdk.ClaudeSDKClient(options) as client:
            for text in (opening, _REMINDER):
                await client.query(text)
                async for message in client.receive_response():
                    if isinstance(message, sdk.ResultMessage):
                        run = AgentRun(_model(message, self.model), _usage(message))
                        out_of_turns = message.subtype == "error_max_turns"
                        if message.is_error and not finished.is_set() and not out_of_turns:
                            status = message.api_error_status
                            detail = f" (error {status})" if status else ""
                            raise ModelProblem("MODEL_UNAVAILABLE", f"Claude gave no usable reply{detail}.")
                if finished.is_set() or out_of_turns:
                    break
        return run


def _server(tools: Sequence[ToolSpec], use: Any) -> Server:
    """Offers the tools and passes every call on, also a malformed one, so that it is refused and recorded."""
    listed = [
        Tool(
            name=t.name,
            description=t.description,
            input_schema=t.schema,
            annotations=ToolAnnotations(read_only_hint=False),  # so that calls come one after the other
        )
        for t in tools
    ]
    one_by_one = asyncio.Lock()

    async def on_list_tools(_context: Any, _params: Any) -> ListToolsResult:
        return ListToolsResult(tools=listed)

    async def on_call_tool(_context: Any, params: Any) -> CallToolResult:
        async with one_by_one:
            text, is_error = await use(ToolCall(f"call_{uuid4().hex}", params.name, params.arguments or {}))
        return CallToolResult(content=[TextContent(type="text", text=text)], is_error=is_error)

    return Server(SERVER, on_list_tools=on_list_tools, on_call_tool=on_call_tool)


def _environment(present: Mapping[str, str], key: str | None, home: Path) -> dict[str, str]:
    """The SDK passes this process's variables on and can only overwrite them, so private ones are emptied."""
    env = {k: "" for k in present if k.upper().startswith(_PRIVATE)}
    env |= {
        "ENABLE_TOOL_SEARCH": "false",  # show all tools at once
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_MAX_RETRIES": "2",
    }
    if key:  # a home of its own, so that nobody's personal sign-in or settings are within reach
        env |= {"ANTHROPIC_API_KEY": key, "CLAUDE_CONFIG_DIR": str(home)}
    return env


def _model(message: Any, asked_for: str) -> str:
    used = message.model_usage or {}
    if asked_for in used or not used:
        return asked_for
    return max(used, key=lambda name: used[name].get("outputTokens", 0))


def _usage(message: Any) -> Usage:
    total = Usage()
    for used in (message.model_usage or {}).values():  # already the sum over the whole conversation
        fields = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
        total += Usage(*(used.get(f) or 0 for f in fields))
    return total
