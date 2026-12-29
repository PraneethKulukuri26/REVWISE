"""How the Claude Agent SDK is started and what it may do. No test here calls a model."""

import asyncio
from types import SimpleNamespace

import pytest
from mcp import Client

from packages.agent.agent_sdk import AgentSdkProvider, _environment
from packages.agent.provider import ModelProblem, ToolResult, ToolSpec

sdk = pytest.importorskip("claude_agent_sdk")
CHECK = ToolSpec("check", "Check a serial.", {"type": "object", "properties": {"serial": {"type": "string"}}})
SUBMIT = ToolSpec("submit_answer", "Finish.", {"type": "object"})


def result(**changes):
    used = {"inputTokens": 5, "outputTokens": 2, "cacheReadInputTokens": 3, "cacheCreationInputTokens": 1}
    values = dict(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                  session_id="s", model_usage={"claude-opus-5-6": used})  # fmt: skip
    return sdk.ResultMessage(**(values | changes))


@pytest.fixture
def program(monkeypatch):
    """Stands in for the SDK's client: makes the given calls through the server it was handed."""
    seen = SimpleNamespace(options=None, said=[], replies=[], hooks=[])

    def install(*rounds):
        waiting = list(rounds)

        class Fake:
            def __init__(self, options):
                seen.options = options

            async def __aenter__(self):
                if isinstance(waiting[0], BaseException):
                    raise waiting[0]
                return self

            async def __aexit__(self, *_):
                return False

            async def query(self, text):
                seen.said.append(text)

            async def receive_response(self):
                calls, end = waiting.pop(0)
                async with Client(seen.options.mcp_servers["revwise"]["instance"]) as client:
                    seen.offered = [t.name for t in (await client.list_tools()).tools]
                    for name, arguments in calls:
                        reply = await client.call_tool(name, arguments)
                        seen.replies.append((reply.content[0].text, bool(reply.is_error)))
                        hook = seen.options.hooks["PostToolUse"][0].hooks[0]
                        seen.hooks.append(await hook({}, None, {"signal": None}))
                yield end

        monkeypatch.setattr(sdk, "ClaudeSDKClient", Fake)
        return seen

    return install


def investigate(provider=None, handle=None):
    async def accept(call):
        return ToolResult(
            call.id, call.name, f"{call.name} {call.arguments}", False
        ), call.name == SUBMIT.name

    provider = provider or AgentSdkProvider("claude-opus-5-6", "sk-ant-test")
    return asyncio.run(provider.investigate("Rules", "Question", (CHECK, SUBMIT), handle or accept, 8))


def test_the_program_gets_our_tools_and_nothing_else(program):
    seen = program(([("check", {"serial": "PX40-1642"}), ("submit_answer", {})], result()))
    run = investigate()
    o = seen.options
    assert seen.offered == ["check", "submit_answer"] and list(o.mcp_servers) == ["revwise"]
    assert (o.tools, o.skills, o.setting_sources, o.strict_mcp_config) == ([], [], [], True)
    assert o.permission_mode == "dontAsk"
    assert o.allowed_tools == ["mcp__revwise__check", "mcp__revwise__submit_answer"]
    assert (o.max_turns, o.system_prompt, seen.said) == (8, "Rules", ["Question"])
    assert seen.replies[0] == ("check {'serial': 'PX40-1642'}", False)
    assert seen.hooks[0] == {} and seen.hooks[1]["continue_"] is False  # stops once the answer is accepted
    assert (run.model_id, run.usage.input_tokens, run.usage.cache_write_tokens) == ("claude-opus-5-6", 5, 1)
    assert not o.cwd.exists()  # the empty working folder is gone afterwards


def test_a_malformed_call_still_reaches_our_checks(program):
    """The SDK's own helper would refuse it silently. Here it is refused, counted and stored by the loop."""
    seen = program(([("check", {"serial": 5, "x": 1}), ("format_disk", {}), ("submit_answer", {})], result()))
    investigate()
    assert [text for text, _ in seen.replies][:2] == ["check {'serial': 5, 'x': 1}", "format_disk {}"]


def test_no_secret_is_passed_on(tmp_path):
    present = {"DATABASE_URL": "secret", "GEMINI_API_KEY": "secret", "anthropic_auth_token": "secret",
               "CLAUDE_CODE_OAUTH_TOKEN": "secret", "SLACK_TOKEN": "secret", "PATH": "C:/bin"}  # fmt: skip
    env = _environment(present, "sk-ant-test", tmp_path)
    assert "secret" not in env.values() and "PATH" not in env  # PATH stays as it is
    assert {k for k in present if env.get(k) == ""} == present.keys() - {"PATH"}
    assert (env["ANTHROPIC_API_KEY"], env["CLAUDE_CONFIG_DIR"]) == ("sk-ant-test", str(tmp_path))
    assert "ANTHROPIC_API_KEY" not in _environment({}, None, tmp_path)


def test_a_personal_sign_in_is_never_used_without_being_asked_for(program):
    program(([("submit_answer", {})], result()))
    with pytest.raises(ModelProblem, match="ANTHROPIC_API_KEY") as error:
        investigate(AgentSdkProvider("m", None))
    assert error.value.code == "MODEL_NOT_CONFIGURED"
    investigate(AgentSdkProvider("m", None, own_sign_in=True))


def test_a_model_that_only_talks_is_reminded_once(program):
    seen = program(([], result()), ([], result()))
    investigate()
    assert seen.said == ["Question", "Finish by calling submit_answer."]


def test_running_out_of_turns_is_left_to_the_rules(program):
    seen = program(([("check", {})], result(subtype="error_max_turns", is_error=True)))
    investigate()
    assert len(seen.said) == 1


@pytest.mark.parametrize(
    "failure",
    [([], result(is_error=True, api_error_status=529)), sdk.CLINotFoundError("C:/secret/path")],
)
def test_failures_are_reported_without_details(program, failure):
    program(failure)
    with pytest.raises(ModelProblem) as error:
        investigate()
    assert error.value.code == "MODEL_UNAVAILABLE" and "secret" not in str(error.value)
