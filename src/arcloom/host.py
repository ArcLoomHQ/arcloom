"""Trusted host assembly. A preset fills missing services without changing a Profile's API."""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Callable, Optional, TYPE_CHECKING, Union

from .contracts import ContextBuilder, ContextPolicy, FullContext
from .drivers.capabilities import DriverCapabilities, capabilities_of
from .drivers.loops import default_loop
from .services import LocalExecutor, MemoryStore, StateStoreFactory, ToolExecutor
from .drivers.strategies import ExecutionStrategy, StrategySelection, resolve_strategy

if TYPE_CHECKING:
    from .profiles import Profile


@dataclass(frozen=True)
class StrategyFactory:
    """Build one top-level strategy per run. Persist progress in Stage, not on the instance."""

    name: str
    create: Callable[[], ExecutionStrategy]
    driver_capabilities: DriverCapabilities = DriverCapabilities()

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip() or not callable(self.create):
            raise ValueError("Expected a versioned strategy name and a factory")
        if not isinstance(self.driver_capabilities, DriverCapabilities):
            raise TypeError("Expected DriverCapabilities")

    def build(self):
        instance = self.create()
        if isinstance(instance, str):
            raise TypeError("A strategy factory must return an instance")
        strategy = resolve_strategy(instance)
        if strategy.name != self.name or capabilities_of(strategy) != self.driver_capabilities:
            raise ValueError("Strategy instance does not match its factory declaration")
        return strategy


HostStrategy = Union[StrategySelection, StrategyFactory]


@dataclass(frozen=True)
class Defaults:
    """Reusable service choices for applications that assemble several profiles.

    Only missing services are filled. A preset cannot implicitly select a model,
    grant permissions, change a budget or replace an explicit profile component.
    Bind once before passing the profile to a worker, evaluator or session.
    """

    context_builder: Optional[ContextBuilder] = None
    context_policy: Optional[ContextPolicy] = None
    executor: Optional[ToolExecutor] = None
    state_store: Optional[StateStoreFactory] = None

    def bind(self, profile: Profile) -> Profile:
        """Return a new profile. Shared service objects must be safe to reuse."""
        choices = {}
        for item in fields(Defaults):
            service = getattr(self, item.name)
            if service is not None and getattr(profile, item.name) is None:
                choices[item.name] = service
        return replace(profile, **choices)


def resolve_driver(model, loop, strategy):
    """Perform legacy selection once, before identity and capabilities are read."""
    if loop is not None and strategy is not None:
        raise ValueError("Choose either loop or strategy for this run.")
    if isinstance(strategy, StrategyFactory):
        return None, strategy
    if strategy is not None:
        return None, resolve_strategy(strategy)
    return (loop if loop is not None else default_loop(model)), None


def resolve_services(context_builder, executor, state_store):
    """Materialize fresh fallback objects only for slots left unspecified."""
    return (
        context_builder if context_builder is not None else FullContext(),
        executor if executor is not None else LocalExecutor(),
        state_store if state_store is not None else MemoryStore(),
    )
