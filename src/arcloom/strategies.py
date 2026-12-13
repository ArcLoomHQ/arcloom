"""Contracts for bounded, incremental execution independent of model actions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, Union, cast

from .contracts import Reply
from .discovery import load_entry_point

if TYPE_CHECKING:
    from .runtime import Run


@dataclass(frozen=True)
class Stage:
    """The next stage and its run-local payload. Only the name is traced."""

    name: str
    data: object = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("A stage requires a non-empty name.")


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
