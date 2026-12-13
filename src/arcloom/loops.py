"""Execution strategies built on the public run operations."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from .contracts import Reply, ToolCall

if TYPE_CHECKING:
    from .runtime import Run


class AgentLoop(Protocol):
    name: str

    def run(self, session: Run) -> Reply:
        ...


class ToolLoop:
    name = "tool-loop@1"

    def run(self, session: Run) -> Reply:
        while True:
            action = session.decide()
            if isinstance(action, ToolCall):
                session.call_tool(action)
            elif session.check_finish(action):
                return action
