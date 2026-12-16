"""Inputs and outputs shared by the runtime and its components."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Literal, Mapping, Optional, Protocol, Union

if TYPE_CHECKING:
    from .drivers.strategies import Stage


@dataclass(frozen=True)
class Task:
    task_id: str
    request: str
    instructions: str = ""


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: Mapping[str, object]
    call_id: Optional[str] = None


@dataclass(frozen=True)
class ToolBatch:
    """A single decision proposing a bounded ordered group of named calls."""
    calls: tuple[ToolCall, ...]

    def __post_init__(self):
        ids = tuple(c.call_id for c in self.calls)
        if not 1 <= len(ids) <= 64 or not all(isinstance(x, str) and x.strip() for x in ids) or len(set(ids)) != len(ids):
            raise ValueError("Expected distinct call IDs")


@dataclass(frozen=True)
class Reply:
    text: str
    status: Literal["completed", "needs_input", "failed"] = "completed"


Action = Union[ToolCall, ToolBatch, Reply]


@dataclass(frozen=True)
class Decision:
    action: Action
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cached_input_tokens: Optional[int] = None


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
    operation_id: Optional[str] = None

    def check(self):
        """Long-running tools can check the active deadline between safe chunks."""
        from .control.signals import current_control
        signal = current_control()
        if signal is not None:
            signal.check()


@dataclass(frozen=True)
class Tool:
    spec: ToolSpec
    version: str
    execute: Callable[[Mapping[str, object], ToolInvocation], Mapping[str, object]]
    effect: Literal["unspecified", "read", "write", "idempotent"] = "unspecified"
    validate_input: Optional[Callable] = None
    validate_output: Optional[Callable] = None
    parallel_safe: bool = False

    def __post_init__(self):
        if self.effect not in ("unspecified", "read", "write", "idempotent"):
            raise ValueError("Unknown tool effect")
        if self.parallel_safe and self.effect != "read":
            raise ValueError("Only explicit reads can opt into parallel execution")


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
class LinkedObservation(Observation):
    call_id: str = ""
    requested_tool: str = ""
    arguments: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Feedback:
    message: str


HistoryEntry = Union[Observation, Feedback]


@dataclass(frozen=True)
class State:
    task: Task
    history: tuple[HistoryEntry, ...] = ()


@dataclass(frozen=True)
class Message:
    """One prior conversational message, distinct from an in-flight tool observation."""

    role: Literal["user", "assistant"]
    content: str

    def __post_init__(self) -> None:
        if self.role not in ("user", "assistant") or not isinstance(self.content, str):
            raise ValueError("A conversation message requires a user or assistant role and text.")


@dataclass(frozen=True)
class Context:
    task: Task
    history: tuple[HistoryEntry, ...]
    tools: tuple[ToolSpec, ...]
    messages: tuple[Message, ...] = ()
    references: Mapping[str, object] = field(default_factory=dict)
    max_output_tokens: Optional[int] = None


class Model(Protocol):
    name: str

    def decide(self, context: Context) -> Decision:
        ...


@dataclass(frozen=True)
class ContextPlan:
    """A per-call model view plus aggregate, trace-safe accounting."""

    context: Context
    report: Mapping[str, object]
    revalidate: Optional[Callable[[], bool]] = None


class ContextOverflow(Exception):
    """Stop before dispatch when the required input cannot fit."""

    def __init__(self, report: Mapping[str, object]):
        super().__init__("context_limit")
        self.report = report


class ContextPolicy(Protocol):
    """Finalize a model view after all contributions, without mutating run state."""

    name: str

    def prepare(self, context: Context, *, model: Model, run_id: str) -> ContextPlan:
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
class Checkpoint:
    """A completed boundary between two top-level strategy steps."""

    run_id: str
    profile: str
    strategy: str
    state: State
    stage: Stage
    limits: Limits
    steps: int
    tool_calls: int
    tool_actions: int
    strategy_steps: int
    scope_key: str = ""
    tree_steps: int = 0
    tree_tool_calls: int = 0
    tree_tokens: int = 0
    missing_usage: int = 0

    format_version: int = 2
    identity: str = ""
    effects: tuple[Mapping[str, object], ...] = ()
    # None means no selector (also the legacy wire default). An empty choice denies all.
    tool_selections: Optional[tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]] = None

    def __post_init__(self):
        if self.tool_selections is not None:
            paths = set()
            for path, names in self.tool_selections:
                if (type(path) is not tuple or type(names) is not tuple
                        or not all(isinstance(name, str) and name.strip() for name in path + names)
                        or path in paths or len(names) != len(set(names))):
                    raise ValueError("Invalid tool selection in checkpoint")
                paths.add(path)
        counts = (self.steps, self.tool_calls, self.tool_actions, self.strategy_steps, self.tree_steps, self.tree_tool_calls,
                  self.tree_tokens, self.missing_usage)
        if any(type(value) is not int or value < 0 for value in counts):
            raise ValueError("Invalid checkpoint counters")
        if (self.steps > self.limits.steps or self.tool_actions > self.limits.tool_actions
                or self.strategy_steps > self.limits.strategy_steps
                or self.tool_calls > self.tool_actions * self.limits.tool_attempts):
            raise ValueError("Checkpoint exceeds configured limits")


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: str
    state: State
    steps: int
    tool_calls: int
    answer: Optional[str] = None
    strategy_steps: int = 0
    checkpoint: Optional[Checkpoint] = None
    tree_steps: int = 0
    tree_tool_calls: int = 0
    tree_tokens: int = 0
    missing_usage: int = 0
    effects: tuple[Mapping[str, object], ...] = ()
    stop_reason: Optional[str] = None
