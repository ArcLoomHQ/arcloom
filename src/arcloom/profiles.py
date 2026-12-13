"""A profile is a named selection of compatible runtime services."""

from dataclasses import dataclass
from typing import Callable, Optional

from .control import ToolAccess, TreeLimits
from .contracts import ContextBuilder, ContextPolicy, FinishCheck, Limits, Model, RetryPolicy, Tool
from .loops import AgentLoop
from .plugins import PluginSelection
from .runtime import NO_RETRY, Harness
from .services import Extension, StateStoreFactory, ToolExecutor
from .strategies import StrategySelection
from .trace import TraceEvent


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
    strategy: Optional[StrategySelection] = None
    context_policy: Optional[ContextPolicy] = None
    access: ToolAccess = ToolAccess()
    tree_limits: Optional[TreeLimits] = None

    def build(self, trace: Optional[Callable[[TraceEvent], None]] = None) -> Harness:
        return Harness(
            self.model, self.tools, loop=self.loop, context_builder=self.context_builder,
            state_store=self.state_store, executor=self.executor, retry_policy=self.retry_policy,
            finish_checks=self.finish_checks, extensions=self.extensions, limits=self.limits,
            profile=self.name, trace=trace, plugins=self.plugins, strategy=self.strategy,
            context_policy=self.context_policy, access=self.access, tree_limits=self.tree_limits,
        )
