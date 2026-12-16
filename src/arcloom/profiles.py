"""A profile is a named selection of compatible runtime services."""

from dataclasses import dataclass, fields
from typing import Callable, Optional

from .control.control import ToolAccess, TreeLimits
from .contracts import ContextBuilder, ContextPolicy, FinishCheck, Limits, Model, RetryPolicy, Tool
from .host import HostStrategy
from .drivers.loops import AgentLoop
from .extensions.plugins import PluginSelection
from .runtime import NO_RETRY, Harness
from .services import Extension, StateStoreFactory, ToolExecutor
from .observability.trace import TraceEvent


@dataclass(frozen=True)
class Profile:
    name: str
    model: Optional[Model] = None
    tools: tuple[Tool, ...] = ()
    loop: Optional[AgentLoop] = None
    context_builder: Optional[ContextBuilder] = None
    state_store: Optional[StateStoreFactory] = None
    executor: Optional[ToolExecutor] = None
    retry_policy: RetryPolicy = NO_RETRY
    finish_checks: tuple[FinishCheck, ...] = ()
    extensions: tuple[Extension, ...] = ()
    limits: Limits = Limits()
    plugins: tuple[PluginSelection, ...] = ()
    strategy: Optional[HostStrategy] = None
    context_policy: Optional[ContextPolicy] = None
    access: ToolAccess = ToolAccess()
    tree_limits: Optional[TreeLimits] = None

    def __post_init__(self):
        # Freeze the composition, without copying caller-owned services or connections.
        for key in ("tools", "finish_checks", "extensions", "plugins"):
            object.__setattr__(self, key, tuple(getattr(self, key)))

    def build(self, trace: Optional[Callable[[TraceEvent], None]] = None) -> Harness:
        options = {item.name: getattr(self, item.name) for item in fields(Profile) if item.name != "name"}
        return Harness(profile=self.name, trace=trace, **options)
