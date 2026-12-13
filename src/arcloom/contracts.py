"""Inputs and outputs shared by the runtime and its components."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal, Mapping, Optional, Protocol, Union


@dataclass(frozen=True)
class Task:
    task_id: str
    request: str
    instructions: str = ""


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: Mapping[str, object]


@dataclass(frozen=True)
class Reply:
    text: str
    status: Literal["completed", "needs_input", "failed"] = "completed"


Action = Union[ToolCall, Reply]


@dataclass(frozen=True)
class Decision:
    action: Action
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None


@dataclass(frozen=True)
class Argument:
    name: str
    type: type
    description: str
    required: bool = True


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    arguments: tuple[Argument, ...]


@dataclass(frozen=True)
class ToolInvocation:
    run_id: str
    step: int
    attempt: int


@dataclass(frozen=True)
class Tool:
    spec: ToolSpec
    version: str
    execute: Callable[[Mapping[str, object], ToolInvocation], Mapping[str, object]]


@dataclass(frozen=True)
class Failure:
    code: str
    retryable: bool = False


class ToolFailure(Exception):
    """A tool can report a stable error code and whether retrying is useful."""

    def __init__(self, code: str, *, retryable: bool = False) -> None:
        super().__init__(code)
        self.failure = Failure(code, retryable)


class ModelFailure(Exception):
    """A model adapter can report an error without exposing its raw response."""


@dataclass(frozen=True)
class Observation:
    tool: str
    result: Optional[Mapping[str, object]] = None
    failure: Optional[Failure] = None


@dataclass(frozen=True)
class Feedback:
    message: str


HistoryEntry = Union[Observation, Feedback]


@dataclass(frozen=True)
class State:
    task: Task
    history: tuple[HistoryEntry, ...] = ()


@dataclass(frozen=True)
class Context:
    task: Task
    history: tuple[HistoryEntry, ...]
    tools: tuple[ToolSpec, ...]


class Model(Protocol):
    name: str

    def decide(self, context: Context) -> Decision:
        ...


class ContextBuilder(Protocol):
    name: str

    def __call__(self, state: State, tools: tuple[ToolSpec, ...]) -> Context:
        ...


class FullContext:
    name = "full-context@1"

    def __call__(self, state: State, tools: tuple[ToolSpec, ...]) -> Context:
        return Context(state.task, state.history, tools)


@dataclass(frozen=True)
class RetryPolicy:
    name: str
    should_retry: Callable[[Failure, int], bool]


@dataclass(frozen=True)
class FinishCheck:
    name: str
    check: Callable[[State, Reply], Optional[Feedback]]


@dataclass(frozen=True)
class Limits:
    steps: int = 5
    tool_attempts: int = 2
    tool_actions: int = 5
    strategy_steps: int = 32

    def __post_init__(self) -> None:
        if min(self.steps, self.tool_attempts, self.tool_actions, self.strategy_steps) < 1:
            raise ValueError("Run limits must be positive.")


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: str
    state: State
    steps: int
    tool_calls: int
    answer: Optional[str] = None
    strategy_steps: int = 0
