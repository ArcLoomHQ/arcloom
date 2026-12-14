"""Execution strategies built on the public run operations."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, Union

from .contracts import Reply, ToolCall, ToolBatch
from .strategies import Stage

if TYPE_CHECKING:
    from .runtime import Run


class AgentLoop(Protocol):
    name: str

    def run(self, session: Run) -> Reply:
        ...


class ToolLoop:
    name = "tool-loop@1"

    def step(self, session: Run, stage: Stage) -> Union[Stage, Reply]:
        """Make a single decision so the tool loop can participate in a composition."""
        action = session.decide()
        if isinstance(action, ToolBatch):
            for call in action.calls:
                session.call_tool(call)
            return Stage("observe")
        if isinstance(action, ToolCall):
            session.call_tool(action)
            return Stage("observe")
        return action

    def run(self, session: Run) -> Reply:
        stage = Stage("start")
        while True:
            session.control.check()
            if session.control.pausing:
                from .control import RunStopped
                session._waiting = session._point(self.name, stage)
                session.emit("run_paused", stage=stage.name)
                raise RunStopped("paused")
            outcome = self.step(session, stage)
            if isinstance(outcome, Stage):
                stage = outcome
            elif session.check_finish(outcome):
                return outcome
