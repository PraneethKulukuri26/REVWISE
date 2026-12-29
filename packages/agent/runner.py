"""Take queued investigations from the database and store what happens."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, and_, func, or_, select
from sqlalchemy.orm import Session

from packages import config
from packages.access import caller_for_user
from packages.agent import agent_sdk, claude, gemini, ollama
from packages.agent.agent_sdk import AgentSdkProvider
from packages.agent.answer import ToolRecord
from packages.agent.claude import ClaudeProvider
from packages.agent.claude_code import ClaudeCodeProvider
from packages.agent.gemini import GeminiProvider
from packages.agent.loop import Limits, Outcome, investigate
from packages.agent.ollama import OllamaProvider
from packages.agent.prompt import PROMPT_VERSION
from packages.agent.provider import AgentProvider, ModelProblem, ModelProvider
from packages.agent.rules_only import MODEL_ID, RulesOnlyProvider
from packages.contracts.enums import InvestigationState as State
from packages.domain import models as m
from packages.domain.db import tenant_session
from packages.observability import event
from packages.retrieval.embedding import Embedder
from packages.tools.service import ToolContext, published_names

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 2
ABANDONED_AFTER = timedelta(minutes=10)  # longer than any investigation may take
ProviderFactory = Callable[[str, dict[str, Any]], ModelProvider | AgentProvider]


def configured_provider(question: str, context: dict[str, Any]) -> ModelProvider | AgentProvider:
    return provider_named(config.model_provider(), question, context)


def model_named(provider: str) -> str:
    """The model a provider would use, before any is called."""
    models = dict.fromkeys(("anthropic", "claude-agent-sdk", "claude-code"), config.anthropic_model())
    models |= {"gemini": config.gemini_model(), "ollama": config.ollama_model(), "rules": MODEL_ID}
    return models.get(provider, "")


def settings_of(provider: str) -> dict[str, Any]:
    """What besides the instructions influences a model's answers. Stored with every benchmark."""
    limits = {"turns": Limits.turns, "tool_calls": Limits.tool_calls, "corrections": Limits.corrections}
    if provider == "anthropic":
        return limits | {"effort": claude.EFFORT, "max_tokens": claude.MAX_TOKENS}
    if provider == "gemini":
        return limits | {"thinking": "model default", "max_tokens": gemini.MAX_TOKENS}
    if provider == "ollama":
        layers = config.ollama_gpu_layers()
        return limits | {"temperature": 0, "context_tokens": ollama.CONTEXT_TOKENS, "gpu_layers": layers}
    if provider == "claude-agent-sdk":
        return limits | {"effort": agent_sdk.EFFORT, "loop": "Claude Agent SDK"}
    if provider == "claude-code":
        return limits | {"effort": "program default"}
    return limits


def provider_named(name: str, question: str, context: dict[str, Any]) -> ModelProvider | AgentProvider:
    if name == "anthropic":
        return ClaudeProvider(config.anthropic_model())
    if name == "claude-agent-sdk":
        own = config.agent_sdk_own_sign_in()
        return AgentSdkProvider(config.anthropic_model(), config.anthropic_key(), own)
    if name == "gemini":
        return GeminiProvider(config.gemini_model(), config.gemini_key())
    if name == "ollama":
        layers = config.ollama_gpu_layers()
        return OllamaProvider(config.ollama_model(), config.ollama_url(), gpu_layers=layers)
    if name == "claude-code":  # only when asked for by name: it uses someone's personal sign-in
        return ClaudeCodeProvider(config.anthropic_model())
    if name == "rules":
        return RulesOnlyProvider(question, context)
    raise ModelProblem(
        "MODEL_NOT_CONFIGURED",
        "MODEL_PROVIDER must be anthropic, gemini, ollama, claude-agent-sdk, claude-code or rules",
    )


def run_next(
    engine: Engine,
    embedder: Embedder | None,
    provider_for: ProviderFactory = configured_provider,
    limits: Limits | None = None,
) -> bool:
    """Run one investigation. Returns False if none was waiting."""
    taken = _take_next(engine)
    if taken is None:
        return False
    tenant_id, investigation_id = taken
    with tenant_session(engine, tenant_id) as session:
        i = session.get_one(m.Investigation, (tenant_id, investigation_id))
        details = (i.question, dict(i.context), i.as_of, i.actor_id)
        position = session.scalar(
            select(func.coalesce(func.max(m.ToolEvent.position), 0)).where(
                m.ToolEvent.investigation_id == investigation_id
            )
        )
    question, context, as_of, actor_id = details
    provider = None
    try:
        # The rights the user has now, not those they had when they asked.
        caller = caller_for_user(engine, tenant_id, actor_id)
        if caller is None or not caller.may("investigations:create"):
            raise ModelProblem("NOT_ALLOWED", "The user may no longer run investigations.")
        documents = {}
        if chosen := context.get("document_ids"):
            with tenant_session(engine, tenant_id) as session:
                documents = published_names(session, chosen)
            if len(documents) < len(chosen):
                message = "A chosen document is no longer published. Choose the documents again."
                raise ModelProblem("DOCUMENT_WITHDRAWN", message)
        ctx = ToolContext(
            engine, embedder, caller, as_of=as_of, product_family=context.get("product_family"),
            investigation_id=investigation_id, documents=documents,
        )  # fmt: skip

        def store(record: ToolRecord, is_error: bool, duration_ms: int) -> None:
            nonlocal position
            position += 1
            with tenant_session(engine, tenant_id) as session:
                session.add(
                    m.ToolEvent(
                        tenant_id=tenant_id,
                        id=record.id,
                        investigation_id=investigation_id,
                        position=position,
                        tool=record.tool,
                        input=record.arguments,
                        output=record.envelope,
                        is_error=is_error,
                        duration_ms=duration_ms,
                    )
                )

        provider = provider_for(question, context)
        given = bool(context.get("as_of_date"))
        outcome = asyncio.run(
            investigate(ctx, provider, question, context, as_of, given, store, limits or Limits())
        )
    except ModelProblem as problem:
        outcome = Outcome(error_code=problem.code, error_message=str(problem))
    except Exception:
        log.exception("investigation %s failed", investigation_id)
        outcome = Outcome(error_code="INTERNAL_ERROR", error_message="The investigation failed unexpectedly.")
    _finish(engine, tenant_id, investigation_id, provider, outcome)
    return True


def _take_next(engine: Engine) -> tuple[str, str] | None:
    now = datetime.now(UTC)
    with Session(engine) as session, session.begin():
        i = session.scalar(
            select(m.Investigation)
            .where(
                or_(
                    m.Investigation.state == State.QUEUED,
                    and_(
                        m.Investigation.state == State.RUNNING,
                        m.Investigation.started_at < now - ABANDONED_AFTER,
                    ),
                )
            )
            .order_by(m.Investigation.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if i is None:
            return None
        if i.attempts >= MAX_ATTEMPTS:
            i.state, i.finished_at = State.FAILED, now
            i.error_code = "TOO_MANY_ATTEMPTS"
            i.error_message = "The investigation stopped unexpectedly several times."
            return _take_next(engine)
        i.state, i.started_at, i.attempts = State.RUNNING, now, i.attempts + 1
        return i.tenant_id, i.id


def _finish(
    engine: Engine, tenant_id: str, investigation_id: str, provider: ModelProvider | None, outcome: Outcome
) -> None:
    with tenant_session(engine, tenant_id) as session:
        i = session.get_one(m.Investigation, (tenant_id, investigation_id))
        i.state = State.COMPLETED if outcome.answer else State.FAILED
        i.answer, i.usage = outcome.answer, asdict(outcome.usage)
        i.error_code, i.error_message = outcome.error_code, outcome.error_message
        i.provider = provider.name if provider else None
        i.model_id, i.prompt_version = outcome.model_id, PROMPT_VERSION
        i.finished_at = datetime.now(UTC)
        calls = select(func.count()).where(m.ToolEvent.investigation_id == investigation_id)
        event(
            log,
            "investigation_finished",
            tenant_id,
            service="agent",
            investigation_id=investigation_id,
            actor_id=i.actor_id,
            model_id=i.model_id,
            prompt_version=i.prompt_version,
            call_count=session.scalar(calls),
            status=(outcome.answer or {}).get("status", "PROCESSING_ERROR"),
            error_code=i.error_code,
            queue_wait_ms=int((i.started_at - i.created_at).total_seconds() * 1000),
            elapsed_ms=int((i.finished_at - i.started_at).total_seconds() * 1000),
            **i.usage,
        )
