"""Execution strategies built on the public run operations."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, Union

from .. import keep_wire_name
from ..contracts import Reply, ToolCall, ToolBatch
from .capabilities import DriverCapabilities
from .strategies import Stage

if TYPE_CHECKING:
    from ..runtime import Run


class AgentLoop(Protocol):
    name: str

    def run(self, session: Run) -> Reply:
        ...


class ToolLoop:
    name = "tool-loop@1"
    driver_capabilities = DriverCapabilities(tool_batches=True, step_checkpoints=True)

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
            session.loop_boundary(stage)
            outcome = self.step(session, stage)
            if isinstance(outcome, Stage):
                stage = outcome
            elif session.check_finish(outcome):
                return outcome


def default_loop(model) -> AgentLoop:
    """Select the bundled loop for a profile with no explicit driver."""
    if model is None:
        raise ValueError("The default tool loop requires a model.")
    return ToolLoop()


# Metadata for the original wire identity, never used to select a driver.
_ORIGINAL_CONTRACTS = {
    ("arcloom.loops", "ToolLoop", "tool-loop@1", ""):
        DriverCapabilities(tool_batches=True, step_checkpoints=True),
}


def driver_stamp(tag, features: DriverCapabilities):
    """Preserve 0.1.12 identities until the declared driver semantics change."""
    if features == _ORIGINAL_CONTRACTS.get(tuple(tag), DriverCapabilities()):
        return None
    return ["driver@1", features.tool_batches, features.step_checkpoints]


# Keep the host fingerprint stable across the package move.
keep_wire_name(ToolLoop, "loops")
