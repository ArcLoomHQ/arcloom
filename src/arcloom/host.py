"""Trusted host assembly. A preset fills missing services without changing a Profile's API."""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Optional, TYPE_CHECKING

from .contracts import ContextBuilder, ContextPolicy, FullContext
from .loops import default_loop
from .services import LocalExecutor, MemoryStore, StateStoreFactory, ToolExecutor
from .strategies import resolve_strategy

if TYPE_CHECKING:
    from .profiles import Profile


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
