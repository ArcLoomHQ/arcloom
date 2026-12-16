"""Assemble a reusable host, check resume compatibility and own the root lifecycle."""

from __future__ import annotations

from contextlib import ExitStack
from hashlib import sha256
import json
from time import perf_counter
from typing import Callable, Mapping, Optional

from .contracts import (
    Checkpoint, ContextBuilder, ContextPolicy, Failure, FinishCheck, Limits, Model, RetryPolicy,
    RunResult, Task, Tool,
)
from .control.control import activate, RunControl, RunStopped, ToolAccess, TreeLimits
from .drivers.capabilities import capabilities_of
from .execution.run import Run, ToolRecovery
from .host import HostStrategy, StrategyFactory, resolve_driver, resolve_services
from .drivers.loops import AgentLoop, driver_stamp
from .extensions.plugins import PluginSelection, resolve_plugins
from .services import Extension, StateStoreFactory, ToolExecutor
from .execution.snapshots import snapshot
from .drivers.strategies import Stage
from .observability.timing import elapsed_ms
from .calls.tool_calls import valid_arguments as valid_arguments
from .observability.trace import TraceEvent

HARNESS_VERSION = "arcloom@12"


def no_retry(failure: Failure, attempt: int) -> bool:
    return False


NO_RETRY = RetryPolicy("no-retry@1", no_retry)


class Lifetime(ExitStack):
    cleanup_ms = None

    def __exit__(self, *exc):
        start = perf_counter()
        try:
            return super().__exit__(*exc)
        finally:
            self.cleanup_ms = elapsed_ms(start)


class Harness:
    def __init__(
        self,
        model: Optional[Model] = None,
        tools: tuple[Tool, ...] = (),
        *,
        context_builder: Optional[ContextBuilder] = None,
        retry_policy: RetryPolicy = NO_RETRY,
        finish_checks: tuple[FinishCheck, ...] = (),
        limits: Limits = Limits(),
        trace: Optional[Callable[[TraceEvent], None]] = None,
        loop: Optional[AgentLoop] = None,
        state_store: Optional[StateStoreFactory] = None,
        executor: Optional[ToolExecutor] = None,
        extensions: tuple[Extension, ...] = (),
        profile: str = "custom",
        plugins: tuple[PluginSelection, ...] = (),
        strategy: Optional[HostStrategy] = None,
        context_policy: Optional[ContextPolicy] = None,
        access: ToolAccess = ToolAccess(),
        tree_limits: Optional[TreeLimits] = None,
    ) -> None:
        self.loop, self.strategy = resolve_driver(model, loop, strategy)
        if not isinstance(access, ToolAccess):
            raise TypeError("Expected ToolAccess")
        if tree_limits is not None and not isinstance(tree_limits, TreeLimits):
            raise TypeError("Expected TreeLimits")
        self.access = access
        self.tree_limits = tree_limits
        self.scope_key = "" if tree_limits is None and access == ToolAccess() else repr((access, tree_limits))
        driver = self.strategy if self.strategy is not None else self.loop
        self.driver_capabilities = (driver.driver_capabilities if isinstance(driver, StrategyFactory)
                                    else capabilities_of(driver))
        self.model = model
        self.tools = {tool.spec.name: tool for tool in tools}
        if len(self.tools) != len(tools):
            raise ValueError("Tool names must be unique within a harness.")
        self.specs = tuple(tool.spec for tool in tools)
        self.context_builder, self.executor, self.state_store = resolve_services(
            context_builder, executor, state_store,
        )
        self.context_policy = context_policy
        self.retry_policy = retry_policy
        self.finish_checks = finish_checks
        self.limits = limits
        self.trace = trace
        self.extensions = extensions
        self.profile = profile
        self.plugins = resolve_plugins(plugins)

    @property
    def fingerprint(self):
        """Stable identity of the declared components, for reports and checkpoint checks."""
        return self._identity()

    def _identity(self):
        def tag(value):
            if value is None:
                return None
            return [type(value).__module__, type(value).__qualname__, str(getattr(value, "name", "")),
                    str(getattr(value, "version", ""))]

        parts = [self.profile, self.scope_key, [tag(component) for component in (
            self.model, self.strategy, self.loop, self.context_builder, self.context_policy,
            self.executor, self.state_store, self.retry_policy, *self.finish_checks, *self.extensions,
        )], [(tool.spec.name, tool.version, tool.effect, repr(tool.spec)) for tool in self.tools.values()],
            [(p.name, p.version, p.api_version, p.provides, p.requires) for p in self.plugins]]
        driver = self.strategy if self.strategy is not None else self.loop
        stamp = driver_stamp(tag(driver), self.driver_capabilities)
        if stamp is not None:
            parts.append(stamp)
        return sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()

    def run(
        self, task: Task, *, resume: Optional[Checkpoint] = None,
        event: Optional[Mapping[str, object]] = None,
        on_checkpoint: Optional[Callable[[Checkpoint], None]] = None,
        recover_tool: Optional[ToolRecovery] = None,
        control: Optional[RunControl] = None, _parent=None, _parallel=False,
    ) -> RunResult:
        """Use a fresh control per root run. Resume only explicitly compatible snapshots."""
        signal = control if control is not None else RunControl()
        owner = signal.claim_root() if _parent is None else None
        if _parent is not None and signal is not _parent.control:
            raise ValueError("A child must use the parent control")
        status = "component_error"
        try:
            with activate(signal):
                value = self._run(task, resume=resume, event=event, on_checkpoint=on_checkpoint,
                                  recover_tool=recover_tool, control=signal, _parent=_parent, _parallel=_parallel)
                status = value.status
                return value
        finally:
            if _parent is None:
                signal.acknowledge(status, owner=owner)

    def _run(
        self, task: Task, *, resume: Optional[Checkpoint] = None,
        event: Optional[Mapping[str, object]] = None,
        on_checkpoint: Optional[Callable[[Checkpoint], None]] = None,
        recover_tool: Optional[ToolRecovery] = None,
        control: Optional[RunControl] = None,
        _parent=None, _parallel=False,
    ) -> RunResult:
        """Run or resume a task, optionally committing each completed strategy step.

        Resumption requires the same task, profile, strategy and limits, plus a
        matching event kind for a waiting stage. Incompatible inputs raise ValueError.
        """
        driver = self.strategy
        if (driver is None and self.driver_capabilities.step_checkpoints
                and (resume is not None or on_checkpoint is not None)):
            driver = self.loop
        if resume is not None:
            if resume.format_version != 2 or not resume.identity or resume.identity != self._identity():
                raise ValueError("Incompatible checkpoint identity or format")
            resume = snapshot(resume)
            if control.authorize is not None and not control.authorize("resume", snapshot(resume)):
                raise PermissionError("Resume authorization denied")
            active_name = driver.name if driver is not None else self.loop.name
            if driver is None and resume.stage != Stage("start"):
                raise ValueError("A custom loop can only restart at its entry boundary")
            if (resume.state.task != task or resume.profile != self.profile
                    or resume.scope_key != self.scope_key or resume.strategy != active_name or resume.limits != self.limits):
                raise ValueError("Incompatible checkpoint")
            if resume.stage.wait_for and (event or {}).get("kind") != resume.stage.wait_for:
                raise ValueError("Event does not match the waiting stage")
        if recover_tool is not None and resume is None:
            raise ValueError("Tool recovery requires a checkpoint")
        session = Run(
            self, task, resume=resume, event=event, on_checkpoint=on_checkpoint,
            recover_tool=recover_tool, control=control, _parent=_parent, _parallel=_parallel,
        )
        session.emit(
            "run_started", queue_ms=control.queue_ms if _parent is None else None, harness=HARNESS_VERSION, profile=self.profile,
            model=self.model.name if self.model is not None else None,
            context=self.context_builder.name, retry_policy=self.retry_policy.name,
            context_policy=self.context_policy.name if self.context_policy is not None else None,
            tools={name: tool.version for name, tool in self.tools.items()},
            finish_checks=[check.name for check in self.finish_checks],
            loop=self.loop.name if driver is None else None,
            strategy=driver.name if driver is not None else None,
            tool_batches=self.driver_capabilities.tool_batches,
            checkpoint_mode="step" if driver is not None or self.driver_capabilities.step_checkpoints else "entry",
            state_store=self.state_store.name, executor=self.executor.name,
            extensions=[extension.name for extension in self.extensions],
            plugins=[
                {"name": plugin.name, "version": plugin.version, "api_version": plugin.api_version,
                 "provides": list(plugin.provides), "requires": list(plugin.requires)}
                for plugin in self.plugins
            ],
            tool_allow=self.access.allow, tool_deny=self.access.deny,
            parent_run_id=_parent.run_id if _parent is not None else None,
            tree_limits=vars(self.tree_limits).copy() if self.tree_limits else None,
            max_steps=self.limits.steps, max_tool_attempts=self.limits.tool_attempts,
            max_tool_actions=self.limits.tool_actions,
            max_strategy_steps=self.limits.strategy_steps,
        )
        lifetime = Lifetime()
        try:
            session.control.check()
            if resume is not None:
                session.emit("run_resumed", previous_run_id=resume.run_id, stage=resume.stage.name)
            with lifetime:
                reply = session.execute(driver, resume, lifetime)
                session.control.check()
        except RunStopped as stopped:
            return session.finish(str(stopped), cleanup_ms=lifetime.cleanup_ms)
        except Exception as error:
            session.emit("component_error", code=type(error).__name__)
            session.emit_end("component_error", lifetime.cleanup_ms)
            raise
        return session.finish(reply.status, reply.text, cleanup_ms=lifetime.cleanup_ms)
