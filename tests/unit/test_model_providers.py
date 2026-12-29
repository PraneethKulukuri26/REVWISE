"""What is sent to each model provider, and how its replies and failures are read. No network is used."""

import asyncio
import json
import sys
from pathlib import Path

import anthropic
import httpx2
import pytest

from packages.agent.answer import SubmittedAnswer
from packages.agent.claude import API_URL, ClaudeProvider, strict
from packages.agent.claude_code import ClaudeCodeProvider
from packages.agent.gemini import GeminiProvider, plain
from packages.agent.loop import READ_TOOLS
from packages.agent.ollama import OllamaProvider
from packages.agent.prompt import SYSTEM
from packages.agent.provider import ModelProblem, ToolResult, ToolSpec, ToolTurn, UserTurn
from packages.mcp_server.server import create_server

THINKING = {"type": "thinking", "thinking": "", "signature": "opaque"}
CALL = {
    "type": "tool_use",
    "id": "toolu_1",
    "name": "check_serial_applicability",
    "input": {"part_number": "X"},
}
SCHEMA = {"type": "object", "properties": {"q": {"type": "string", "maxLength": 5}}, "required": ["q"]}
TOOLS = [ToolSpec("check_serial_applicability", "Checks.", SCHEMA)]


def message(content: list, stop: str = "tool_use", model: str = "claude-opus-5-6") -> dict:
    usage = {
        "input_tokens": 7,
        "output_tokens": 3,
        "cache_read_input_tokens": 100,
        "cache_creation_input_tokens": 20,
    }
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": content,
            "stop_reason": stop, "stop_sequence": None, "usage": usage}  # fmt: skip


def claude(*replies, model: str = "claude-opus-5-6"):
    """A provider whose HTTP calls are answered from a list, and the requests it made."""
    requests, waiting = [], list(replies)

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        reply = waiting.pop(0)
        return reply if isinstance(reply, httpx2.Response) else httpx2.Response(200, json=reply)

    http = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(respond))
    client = anthropic.AsyncAnthropic(api_key="test", base_url=API_URL, max_retries=0, http_client=http)
    return ClaudeProvider(model, client), requests


HELLO = (UserTurn("Hello"),)


def turn(provider, turns=HELLO, tools=TOOLS):
    return asyncio.run(provider.next_turn("System", turns, tools))


# --- Claude API ------------------------------------------------------------------------------------


def test_claude_request_and_reply():
    provider, requests = claude(message([THINKING, CALL]))
    reply = turn(provider)
    assert (reply.calls[0].name, reply.calls[0].arguments, reply.calls[0].id) == (
        "check_serial_applicability", {"part_number": "X"}, "toolu_1",
    )  # fmt: skip
    assert reply.usage.cache_read_tokens == 100 and reply.model_id == "claude-opus-5-6"
    body = json.loads(requests[0].content)
    assert requests[0].url.host == "api.anthropic.com"
    assert body["tools"][0]["strict"] is True and body["fallbacks"] == "default"
    assert body["cache_control"] == {"type": "ephemeral"} and body["output_config"] == {"effort": "medium"}
    assert not {"tool_choice", "temperature", "thinking"} & body.keys()  # refused by this model


def test_claude_gets_its_own_turn_back_unchanged():
    provider, requests = claude(message([THINKING, CALL]), message([CALL]))
    first = turn(provider)
    results = ToolTurn((ToolResult("toolu_1", CALL["name"], '{"ok": false}', True),))
    turn(provider, (UserTurn("Hello"), first, results))
    sent = json.loads(requests[1].content)["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert sent[1]["content"][0]["signature"] == "opaque"
    assert sent[2]["content"][0] | {"content": ""} == {
        "type": "tool_result", "tool_use_id": "toolu_1", "is_error": True, "content": "",
    }  # fmt: skip


def test_calls_are_only_run_when_the_reply_is_complete():
    provider, _ = claude(message([CALL], stop="end_turn"))
    assert turn(provider).calls == ()
    for stop, code in (("max_tokens", "MODEL_INCOMPLETE"), ("refusal", "MODEL_DECLINED")):
        with pytest.raises(ModelProblem) as error:
            turn(claude(message([CALL], stop=stop))[0])
        assert error.value.code == code


def test_a_reply_that_broke_the_schema_is_asked_for_once_more():
    bad = message([], stop="schema_enforcement_failed")
    provider, requests = claude(bad, message([CALL]))
    assert turn(provider).calls and len(requests) == 2
    with pytest.raises(ModelProblem, match="schema_enforcement_failed"):
        turn(claude(bad, bad)[0])


def test_when_another_model_takes_over_its_calls_count_and_it_is_named():
    fallback = {"type": "fallback", "from": {"model": "claude-opus-5-6"}, "to": {"model": "claude-opus-4-8"}}
    late = CALL | {"id": "toolu_2"}
    provider, _ = claude(message([THINKING, CALL, fallback, late], model="claude-opus-4-8"))
    reply = turn(provider)
    assert [c.id for c in reply.calls] == ["toolu_2"] and reply.model_id == "claude-opus-4-8"
    assert [b.type for b in reply.raw] == ["fallback", "tool_use"]


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "MODEL_NOT_CONFIGURED"), (404, "MODEL_NOT_CONFIGURED"), (429, "MODEL_BUSY"),
     (400, "MODEL_REJECTED_REQUEST"), (529, "MODEL_UNAVAILABLE")],
)  # fmt: skip
def test_claude_errors_are_explained_without_details(status, code):
    body = {"type": "error", "error": {"type": "x", "message": "key sk-secret"}}
    with pytest.raises(ModelProblem) as error:
        turn(claude(httpx2.Response(status, json=body))[0])
    assert error.value.code == code and "secret" not in str(error.value)


def test_a_missing_key_is_explained(monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))  # no sign-in here either

    with pytest.raises(ModelProblem) as error:  # raised before anything is sent
        turn(ClaudeProvider("claude-opus-5-6"))
    assert error.value.code == "MODEL_NOT_CONFIGURED"


def test_real_tool_schemas_are_reduced_to_what_strict_tools_accept():
    server = create_server(lambda: None, only=[*READ_TOOLS, "create_engineering_review"])
    schemas = [t.input_schema for t in asyncio.run(server.list_tools())]
    reduced = [strict(s) for s in [*schemas, SubmittedAnswer.model_json_schema()]]
    text = json.dumps(reduced)
    for keyword in ("maxLength", "minLength", "maximum", "minimum", "maxItems", "default", "title", "null"):
        assert f'"{keyword}"' not in text, keyword
    optional = sum(len(s["properties"]) - len(s.get("required", ())) for s in reduced)
    assert all(s["additionalProperties"] is False for s in reduced) and optional <= 24  # the API's limit
    assert "SEAL-204" in text  # descriptions are kept


# --- Gemini ------------------------------------------------------------------------------------------

GEMINI_CALL = {
    "functionCall": {"id": "8f2b1a3c", "name": "check", "args": {"q": "x"}},
    "thoughtSignature": "opaque",
}


def said(*parts, reason: str = "STOP", **more) -> dict:
    candidate = {"content": {"role": "model", "parts": list(parts)}, "finishReason": reason}
    return {"candidates": [candidate], "modelVersion": "gemini-3.8-flash", **more}


def gemini(*replies):
    """A provider whose HTTP calls are answered from a list, and the requests it made."""
    requests, waiting = [], list(replies)

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        reply = waiting.pop(0) if len(waiting) > 1 else waiting[0]
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx2.Response) else httpx2.Response(200, json=reply)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    return GeminiProvider("gemini-3.8-flash", "secret-key", client), requests


def test_gemini_request_and_reply():
    second = {"functionCall": {"name": "check", "args": {}}}  # calls may come without an id
    counts = {
        "promptTokenCount": 100,
        "cachedContentTokenCount": 60,
        "candidatesTokenCount": 7,
        "thoughtsTokenCount": 5,
    }
    provider, requests = gemini(
        said({"text": "hm", "thought": True}, {"text": "Look."}, GEMINI_CALL, second, usageMetadata=counts)
    )
    reply = turn(provider)
    assert (reply.text, reply.model_id) == ("Look.", "gemini-3.8-flash")
    assert [(c.name, c.arguments) for c in reply.calls] == [("check", {"q": "x"}), ("check", {})]
    assert (reply.usage.input_tokens, reply.usage.cache_read_tokens, reply.usage.output_tokens) == (
        40,
        60,
        12,
    )

    results = (ToolResult(reply.calls[0].id, "check", '{"ok": true}', False),
               ToolResult(reply.calls[1].id, "check", "The answer was not accepted.", True))  # fmt: skip
    turn(provider, (UserTurn("Hello"), reply, ToolTurn(results)))
    first, later = (json.loads(r.content) for r in requests)
    assert str(requests[0].url).endswith("/v1beta/models/gemini-3.8-flash:generateContent")
    assert requests[0].headers["x-goog-api-key"] == "secret-key" and "secret" not in str(requests[0].url)
    assert first["contents"] == [{"role": "user", "parts": [{"text": "Hello"}]}]
    (declared,) = first["tools"][0]["functionDeclarations"]
    assert declared["name"] == "check_serial_applicability"
    # The model's turn goes back unchanged, with its signature, and all results follow in one turn.
    assert later["contents"][1]["parts"][2] == GEMINI_CALL
    assert later["contents"][2] == {"role": "user", "parts": [
        {"functionResponse": {"name": "check", "response": {"ok": True}, "id": "8f2b1a3c"}},
        {"functionResponse": {"name": "check", "response": {"error": "The answer was not accepted."}}},
    ]}  # fmt: skip


def refused(status: int, reason: str = "", **detail) -> httpx2.Response:
    details = [{"reason": reason}, *([detail] if detail else [])]
    return httpx2.Response(status, json={"error": {"code": status, "message": "secret", "details": details}})


@pytest.mark.parametrize(
    ("reply", "code", "asked"),
    [
        (refused(400, "API_KEY_INVALID"), "MODEL_NOT_CONFIGURED", 1),
        (refused(401), "MODEL_NOT_CONFIGURED", 1),
        (refused(403), "MODEL_NOT_CONFIGURED", 1),
        (refused(404), "MODEL_NOT_CONFIGURED", 1),
        (refused(400, "BAD"), "MODEL_REJECTED_REQUEST", 1),
        (refused(429), "MODEL_BUSY", 3),
        (refused(429, retryDelay="45s"), "MODEL_BUSY", 1),  # longer than an investigation can wait
        (refused(503), "MODEL_BUSY", 3),
        (refused(500), "MODEL_UNAVAILABLE", 3),
        (httpx2.ConnectError("refused"), "MODEL_UNAVAILABLE", 3),
        (httpx2.ReadTimeout("slow"), "MODEL_UNAVAILABLE", 1),
        ({"promptFeedback": {"blockReason": "OTHER"}}, "MODEL_DECLINED", 1),
        (said(reason="SAFETY"), "MODEL_DECLINED", 1),
        (said(GEMINI_CALL, reason="MAX_TOKENS"), "MODEL_INCOMPLETE", 1),
        (said(reason="MALFORMED_FUNCTION_CALL"), "MODEL_INCOMPLETE", 2),
        ({"candidates": []}, "MODEL_INCOMPLETE", 1),
        (httpx2.Response(200, text="not json"), "MODEL_INCOMPLETE", 1),
    ],
)
def test_gemini_problems(reply, code, asked):
    provider, requests = gemini(reply)
    with pytest.raises(ModelProblem) as error:
        turn(provider)
    assert (error.value.code, len(requests)) == (code, asked)
    assert "secret" not in str(error.value)


def test_gemini_is_asked_again_when_that_can_help():
    provider, requests = gemini(refused(503), refused(429, retryDelay="0.01s"), said({"text": "Hi"}))
    assert turn(provider).text == "Hi" and len(requests) == 3


def test_gemini_gives_the_real_reason_before_time_runs_out(monkeypatch):
    monkeypatch.setattr("packages.agent.gemini.NO_RETRY_AFTER", -1)
    provider, requests = gemini(refused(503))
    with pytest.raises(ModelProblem, match="overloaded"):
        turn(provider)
    assert len(requests) == 1


def test_gemini_needs_a_key():
    with pytest.raises(ModelProblem, match="GEMINI_API_KEY"):
        GeminiProvider("gemini-3.8-flash", None)


def test_real_tool_schemas_for_gemini_use_only_simple_keywords():
    server = create_server(lambda: None, only=[*READ_TOOLS, "create_engineering_review"])
    schemas = [t.input_schema for t in asyncio.run(server.list_tools())] + [
        SubmittedAnswer.model_json_schema()
    ]
    known = {
        "type",
        "properties",
        "required",
        "items",
        "enum",
        "description",
        "additionalProperties",
        "anyOf",
    }

    def keywords(schema) -> set[str]:
        found = set(schema)
        for child in [*schema.get("properties", {}).values(), *schema.get("anyOf", ())]:
            found |= keywords(child)
        return found | (keywords(schema["items"]) if "items" in schema else set())

    for schema in schemas:
        reduced = plain(schema)
        assert keywords(reduced) <= known, keywords(reduced) - known
        assert set(reduced["properties"]) == set(schema["properties"])
    assert "REVIEW_REQUIRED" in json.dumps(plain(schemas[-1])) and "PART_MASTER" in json.dumps(
        plain(schemas[0])
    )


# --- Ollama ------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr("packages.agent.ollama.RETRY_AFTER_SECONDS", 0)
    monkeypatch.setattr("packages.agent.gemini.RETRY_AFTER_SECONDS", (0, 0))


def ollama(reply, status: int = 200):
    requests = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        if isinstance(reply, Exception):
            raise reply
        return httpx2.Response(status, json=reply)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    return OllamaProvider("qwen3:4b", "http://127.0.0.1:11434/", client), requests


def test_ollama_request_and_reply():
    said = {"role": "assistant", "content": "", "thinking": "hm",
            "tool_calls": [{"function": {"name": "check", "arguments": {"q": "x"}}},
                           {"function": {"name": "check", "arguments": '{"q": "y"}'}},
                           {"function": {"name": "check", "arguments": "nonsense"}}]}  # fmt: skip
    provider, requests = ollama(
        {"model": "qwen3:4b", "message": said, "prompt_eval_count": 9, "eval_count": 4}
    )
    reply = turn(provider)
    assert [c.arguments for c in reply.calls] == [{"q": "x"}, {"q": "y"}, "nonsense"]
    assert (reply.usage.input_tokens, reply.usage.output_tokens) == (9, 4)
    turn(provider, (UserTurn("Hello"), reply, ToolTurn((ToolResult("1", "check", "{}", False),))))
    assert requests[1]["messages"][2:] == [said, {"role": "tool", "tool_name": "check", "content": "{}"}]
    assert requests[0]["options"]["num_ctx"] >= 12_000 and "num_gpu" not in requests[0]["options"]
    assert OllamaProvider("m", "http://x", gpu_layers=99).options["num_gpu"] == 99


@pytest.mark.parametrize(
    ("text", "calls"),
    [
        ('The date is known.\n\ncheck_serial_applicability({"q": "a (b) }"})', [{"q": "a (b) }"}]),
        (
            'check_serial_applicability( {"q": "x"} ) and check_serial_applicability({"q": "y"})',
            [{"q": "x"}, {"q": "y"}],
        ),
        ('delete_everything({"q": "x"})', []),
        ('check_serial_applicability({"q": "cut off', []),
        ("I would use check_serial_applicability here.", []),
        ('```json\n{"q": "x"}\n```', [{"q": "x"}]),  # only the arguments, and they fit one tool
        ('{"name": "check_serial_applicability", "arguments": {"q": "x"}}', [{"q": "x"}]),
        ('{"q": "x", "extra": 1}', []),
        ('For example: {"q": "x"}', []),
        ("{}", []),
        ("[1]", []),
    ],
)
def test_calls_written_as_text_are_recognised(text, calls):
    provider, _ = ollama({"message": {"role": "assistant", "content": text}})
    assert [c.arguments for c in turn(provider).calls] == calls


def test_arguments_that_fit_two_tools_are_not_guessed():
    tools = [ToolSpec("one", "", SCHEMA), ToolSpec("two", "", SCHEMA)]
    provider, _ = ollama({"message": {"role": "assistant", "content": '{"q": "x"}'}})
    assert asyncio.run(provider.next_turn("", [UserTurn("?")], tools)).calls == ()


@pytest.mark.parametrize(
    ("reply", "status", "code"),
    [({}, 404, "MODEL_NOT_CONFIGURED"), ({}, 500, "MODEL_UNAVAILABLE"), 
     ({"oops": 1}, 200, "MODEL_INCOMPLETE"),
     (httpx2.ConnectError("refused"), 200, "MODEL_UNAVAILABLE")],
)  # fmt: skip
def test_ollama_problems(reply, status, code):
    with pytest.raises(ModelProblem) as error:
        turn(ollama(reply, status)[0])
    assert error.value.code == code


@pytest.mark.parametrize("crash", [httpx2.Response(500, json={}), httpx2.ReadError("connection lost")])
def test_ollama_is_asked_once_more_after_a_crash(crash):
    waiting = [crash, httpx2.Response(200, json={"message": {"role": "assistant", "content": "Hi"}})]

    def respond(request: httpx2.Request) -> httpx2.Response:
        reply = waiting.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    assert turn(OllamaProvider("m", "http://x", client)).text == "Hi" and not waiting


@pytest.mark.parametrize(
    ("reply", "status", "asked"),
    [
        ({}, 500, 2),
        ({}, 404, 1),
        (httpx2.ConnectError("refused"), 200, 2),
        (httpx2.ReadTimeout("slow"), 200, 1),
    ],
)
def test_ollama_is_not_asked_endlessly(reply, status, asked):
    provider, requests = ollama(reply, status)
    with pytest.raises(ModelProblem):
        turn(provider)
    assert len(requests) == asked


# --- Claude Code ---------------------------------------------------------------------------------------


@pytest.fixture
def program(tmp_path: Path):
    """A stand-in for the claude program that records how it was started."""

    def make(reply: str) -> tuple[list[str], Path]:
        script, log = tmp_path / "fake.py", tmp_path / "log.json"
        script.write_text(
            "import json, os, sys\n"
            f"json.dump({{'args': sys.argv[1:], 'env': dict(os.environ), 'cwd': os.listdir('.'),"
            f" 'input': sys.stdin.buffer.read().decode()}}, open({str(log)!r}, 'w'))\n"
            f"print({reply!r})\n"
        )
        return [sys.executable, str(script)], log

    return make


def test_claude_code_gets_no_tools_settings_files_or_secrets(program, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "outer")
    monkeypatch.setenv("DATABASE_URL", "postgres://secret")
    said = {
        "calls": [{"tool": "check", "arguments_json": '{"q": "é"}'}, {"tool": "x", "arguments_json": "no"}]
    }
    reply = {"is_error": False, "structured_output": said, "usage": {"input_tokens": 5, "output_tokens": 2},
             "modelUsage": {"claude-opus-5-6": {}}}  # fmt: skip
    path, log = program(json.dumps(reply))
    result = turn(ClaudeCodeProvider("claude-opus-5-6", path), (UserTurn("Dichtung für PX40?"),))
    assert [c.arguments for c in result.calls] == [{"q": "é"}, "no"]
    assert (result.model_id, result.usage.input_tokens) == ("claude-opus-5-6", 5)
    seen = json.loads(log.read_text())
    assert seen["cwd"] == [] and "Dichtung für PX40?" in seen["input"]
    assert not [k for k in seen["env"] if k.startswith(("ANTHROPIC", "CLAUDE", "DATABASE"))]
    assert {"--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"} <= set(
        seen["args"]
    )


@pytest.mark.parametrize("reply", ["not json", "[]", '{"is_error": true, "api_error_status": 401}'])
def test_claude_code_problems(program, reply):
    with pytest.raises(ModelProblem) as error:
        turn(ClaudeCodeProvider("m", program(reply)[0]))
    assert error.value.code == "MODEL_UNAVAILABLE"


def test_claude_code_missing(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(ModelProblem, match="not installed"):
        turn(ClaudeCodeProvider("m"))
    monkeypatch.setattr("shutil.which", lambda _: "C:/npm/claude.CMD")
    with pytest.raises(ModelProblem, match="not installed"):
        turn(ClaudeCodeProvider("m"))


# --- the instructions ------------------------------------------------------------------------------------


def test_the_instructions_name_only_tools_that_exist():
    names = {*READ_TOOLS, "create_engineering_review", "submit_answer"}
    mentioned = {w.strip(".,") for w in SYSTEM.split() if "_" in w and w.strip(".,").islower()}
    assert mentioned - {"as_of_date"} <= names
