"""Contracts for bounded, incremental execution independent of model actions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional, Protocol, Union, cast

from .. import keep_wire_name
from ..contracts import Reply
from ..extensions.discovery import load_entry_point

if TYPE_CHECKING:
    from ..runtime import Run


@dataclass(frozen=True)
class Stage:
    """The next stage and its run-local payload. Only the name is traced."""

    name: str
    data: object = None
    wait_for: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("A stage requires a non-empty name.")
        if self.wait_for is not None and (not isinstance(self.wait_for, str) or not self.wait_for.strip()):
            raise ValueError("A wait requires a non-empty event kind.")


class ExecutionStrategy(Protocol):
    """Start at Stage('start') and return the next stage or a proposed reply."""

    name: str

    def step(self, session: Run, stage: Stage) -> Union[Stage, Reply]:
        ...


StrategySelection = Union[ExecutionStrategy, str]


def resolve_strategy(choice: StrategySelection) -> ExecutionStrategy:
    """Resolve an instance or an explicitly selected arcloom.strategies entry point."""
    strategy = load_entry_point("arcloom.strategies", choice) if isinstance(choice, str) else choice
    name = getattr(strategy, "name", None)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("An execution strategy requires a non-empty name.")
    if isinstance(strategy, type) or not callable(getattr(strategy, "step", None)):
        raise ValueError("Expected a strategy instance with step(session, stage).")
    return cast(ExecutionStrategy, strategy)


# Keep durable checkpoint type tags stable across the package move.
keep_wire_name(Stage, "strategies")
