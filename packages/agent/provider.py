"""What the agent loop needs from a language model, whoever makes it (guide 7.3)."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol


class ModelProblem(Exception):
    """The model could not be used. The message is safe to show and never contains a key."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: Any  # untrusted: may not even be an object


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(*(getattr(self, f) + getattr(other, f) for f in self.__dataclass_fields__))


@dataclass(frozen=True)
class UserTurn:
    text: str


@dataclass(frozen=True)
class ModelTurn:
    text: str
    calls: tuple[ToolCall, ...]
    model_id: str  # the model that really produced this turn
    usage: Usage = field(default_factory=Usage)
    raw: Any = None  # the provider's own form, which it needs back unchanged


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool


@dataclass(frozen=True)
class ToolTurn:
    results: tuple[ToolResult, ...]


Turn = UserTurn | ModelTurn | ToolTurn


class ModelProvider(Protocol):
    name: str

    async def next_turn(self, system: str, turns: Sequence[Turn], tools: Sequence[ToolSpec]) -> ModelTurn: ...
