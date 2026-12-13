"""Replaceable services used by the execution loop."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Optional, Protocol, Union

from .contracts import (
    Context, Decision, Failure, Observation, State, Task, Tool, ToolCall, ToolInvocation,
)


class StateStore(Protocol):
    def load(self) -> State:
        ...

    def save(self, state: State) -> None:
        ...


class StateStoreFactory(Protocol):
    name: str

    def __call__(self, run_id: str, task: Task) -> StateStore:
        ...


@dataclass
class MemoryState:
    state: State

    def load(self) -> State:
        return self.state

    def save(self, state: State) -> None:
        self.state = state


class MemoryStore:
    name = "memory@1"

    def __call__(self, run_id: str, task: Task) -> StateStore:
        return MemoryState(State(task))


class ToolExecutor(Protocol):
    name: str

    def invoke(
        self, tool: Tool, arguments: Mapping[str, object], invocation: ToolInvocation,
    ) -> Mapping[str, object]:
        ...


class LocalExecutor:
    name = "local@1"

    def invoke(
        self, tool: Tool, arguments: Mapping[str, object], invocation: ToolInvocation,
    ) -> Mapping[str, object]:
        return tool.execute(arguments, invocation)


@dataclass(frozen=True)
class Extension:
    name: str
    before_model: Optional[Callable[[Context], Context]] = None
    after_model: Optional[Callable[[Decision], Decision]] = None
    before_tool: Optional[Callable[[ToolCall], Union[ToolCall, Failure]]] = None
    after_tool: Optional[Callable[[Observation], Observation]] = None
