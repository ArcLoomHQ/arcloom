"""Run a task using an explicitly assembled set of components."""

from __future__ import annotations

from contextlib import ExitStack
from hashlib import sha256
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from time import perf_counter
from typing import Callable, Mapping, Optional, Union
from uuid import uuid4

from .contracts import (
    Action, Checkpoint, ContextBuilder, ContextOverflow, ContextPolicy, Failure, Feedback, FinishCheck,
    FullContext, HistoryEntry, Limits, Model, ModelFailure,
    Observation, Reply, RetryPolicy, RunResult, State, Task, Tool, ToolCall, ToolFailure,
    ToolInvocation, ToolBatch, LinkedObservation,
)
from .control import activate, measure_attempt, Delegation, RunControl, RunStopped, ToolAccess, TreeBudget, TreeLimits
from .quota import reserve
from .drivers import capabilities_of
from .loops import AgentLoop, default_loop, driver_stamp
from .plugins import PluginSelection, RunComponents, mount_plugins, resolve_plugins
from .services import Extension, LocalExecutor, MemoryStore, StateStoreFactory, ToolExecutor
from .strategies import ExecutionStrategy, Stage, StrategySelection, resolve_strategy
from .trace import TraceEvent

HARNESS_VERSION = "arcloom@10"
ToolRecovery = Callable[[Tool, Mapping[str, object]], Optional[Mapping[str, object]]]


def no_retry(failure: Failure, attempt: int) -> bool:
    return False


NO_RETRY = RetryPolicy("no-retry@1", no_retry)


class _Lifetime(ExitStack):
    def __init__(self, run):
        super().__init__()
        self.run = run

    def __exit__(self, *exc):
        start = perf_counter()
        try:
            return super().__exit__(*exc)
        finally:
            self.run._cleanup_ms = elapsed_ms(start)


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
        strategy: Optional[StrategySelection] = None,
        context_policy: Optional[ContextPolicy] = None,
        access: ToolAccess = ToolAccess(),
        tree_limits: Optional[TreeLimits] = None,
    ) -> None:
        if loop is not None and strategy is not None:
            raise ValueError("Choose either loop or strategy for this run.")
        if loop is None and strategy is None:
            loop = default_loop(model)
        if not isinstance(access, ToolAccess):
            raise TypeError("Expected ToolAccess")
        if tree_limits is not None and not isinstance(tree_limits, TreeLimits):
            raise TypeError("Expected TreeLimits")
        self.access = access
        self.tree_limits = tree_limits
        self.scope_key = "" if tree_limits is None and access == ToolAccess() else repr((access, tree_limits))
        self.loop = loop
        self.strategy = resolve_strategy(strategy) if strategy is not None else None
        driver = self.strategy if self.strategy is not None else self.loop
        self.driver_capabilities = capabilities_of(driver)
        self.model = model
        self.tools = {tool.spec.name: tool for tool in tools}
        if len(self.tools) != len(tools):
            raise ValueError("Tool names must be unique within a harness.")
        self.specs = tuple(tool.spec for tool in tools)
        self.context_builder = context_builder if context_builder is not None else FullContext()
        self.context_policy = context_policy
        self.retry_policy = retry_policy
        self.finish_checks = finish_checks
        self.limits = limits
        self.trace = trace
        self.state_store = state_store if state_store is not None else MemoryStore()
        self.executor = executor if executor is not None else LocalExecutor()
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
        if signal.stopped.is_set():
            raise ValueError("A completed control cannot be reused")
        status = "component_error"
        try:
            with activate(signal):
                value = self._run(task, resume=resume, event=event, on_checkpoint=on_checkpoint,
                                  recover_tool=recover_tool, control=signal, _parent=_parent, _parallel=_parallel)
                status = value.status
                return value
        finally:
            if _parent is None:
                signal.acknowledge(status)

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
            if control.authorize is not None and not control.authorize("resume", resume):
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
        try:
            session.control.check()
            if resume is not None:
                session.emit("run_resumed", previous_run_id=resume.run_id, stage=resume.stage.name)
            with _Lifetime(session) as lifetime:
                if self.plugins:
                    session._mount_plugins(lifetime)
                if driver is not None:
                    reply = session._drive(driver, resume)
                else:
                    assert self.loop is not None
                    if on_checkpoint is not None:
                        on_checkpoint(session._point(self.loop.name, Stage("start")))
                    if session.control.pausing:
                        session.loop_boundary(Stage("start"))
                    reply = self.loop.run(session)
                    if not session._accept_delivery(reply):
                        # Re-entering a run-only driver may duplicate a write.
                        session.control.check()
                        raise RunStopped("failed")
                session.control.check()
        except RunStopped as stopped:
            return session.finish(str(stopped))
        except Exception as error:
            session.emit("component_error", code=type(error).__name__)
            session.emit_end("component_error")
            raise
        return session.finish(reply.status, reply.text)


class Run:
    """Provide one run's state, budgets and event stream to the chosen driver."""

    def __init__(
        self, harness: Harness, task: Task, *, resume: Optional[Checkpoint] = None,
        event: Optional[Mapping[str, object]] = None,
        on_checkpoint: Optional[Callable[[Checkpoint], None]] = None,
        recover_tool: Optional[ToolRecovery] = None,
        control: Optional[RunControl] = None,
        _parent=None, _parallel=False,
    ) -> None:
        self.control = control if control is not None else RunControl()
        self._harness = harness
        self._active_capabilities = harness.driver_capabilities
        self._checked: Optional[tuple[Reply, bool, Optional[State]]] = None
        self.run_id = uuid4().hex
        self.task = task
        self.event = event
        self._on_checkpoint = on_checkpoint
        self._recover_tool = recover_tool
        self._waiting: Optional[Checkpoint] = None
        self._selected_tools = None
        self._effects = list(deepcopy(resume.effects)) if resume else []
        self._parent = _parent
        self._root = _parent._root if _parent else self
        self._parallel = _parallel or bool(_parent and _parent._parallel)
        self._lineage = (*(_parent._lineage if _parent else ()), harness.profile)
        self._tree = _parent._tree if _parent is not None else TreeBudget(harness.tree_limits, resume)
        self._sequence = 0
        self._started = perf_counter()
        self._boundary = 'start'
        self._store = harness.state_store(self.run_id, task)
        self._steps = self._tool_calls = 0
        self._tool_actions = 0
        self._strategy_steps = 0
        if resume is not None:
            self._store.save(resume.state)
            self._steps = resume.steps
            self._tool_calls = resume.tool_calls
            self._tool_actions = resume.tool_actions
            self._strategy_steps = resume.strategy_steps
        self._path: tuple[str, ...] = ()
        self._history_start = 0
        self._components = RunComponents(
            dict(harness.tools), list(harness.extensions), list(harness.finish_checks),
        )

    def _point(self, driver: str, stage: Stage) -> Checkpoint:
        return Checkpoint(
            self.run_id, self._harness.profile, driver, self.state, stage,
            self._harness.limits, self._steps, self._tool_calls, self._tool_actions, self._strategy_steps,
            identity=self._harness._identity(), effects=tuple(deepcopy(self._effects)), tree_tokens=self._tree.tokens, missing_usage=self._tree.unknown,
            scope_key=self._harness.scope_key, tree_steps=self._tree.steps, tree_tool_calls=self._tree.tool_calls,
        )

    def loop_boundary(self, stage: Stage) -> None:
        """Check cancellation and acknowledge a pending pause in a direct loop.

        A loop declaring step_checkpoints calls this before each safe step.
        On resume the host calls step with the saved stage instead of run.
        """
        self.control.check()
        if not self.control.pausing:
            return
        loop = self._harness.loop
        if loop is None or self._path or not self._active_capabilities.step_checkpoints:
            raise ValueError("This loop does not provide a safe pause boundary")
        self._pause(self._point(loop.name, stage))

    def _pause(self, point: Checkpoint) -> None:
        self._waiting = point
        self.emit("run_paused", stage=point.stage.name)
        raise RunStopped("paused")

    def _drive(self, strategy: ExecutionStrategy, resume: Optional[Checkpoint]) -> Reply:
        stage = Stage("start") if resume is None else replace(resume.stage, wait_for=None)
        while True:
            self.control.check()
            if self._on_checkpoint is not None or stage.wait_for is not None or self.control.pausing:
                point = self._point(strategy.name, stage)
                if self._on_checkpoint is not None:
                    self._on_checkpoint(point)
                if stage.wait_for is not None:
                    self._waiting = point
                    self.emit("run_waiting", stage=stage.name, wait_for=stage.wait_for)
                    raise RunStopped("waiting")
                if self.control.pausing:
                    self._pause(point)
            outcome = self._dispatch(strategy, stage)
            if isinstance(outcome, Stage):
                stage = outcome
            elif self._accept_delivery(outcome):
                return outcome

    def _dispatch(self, strategy: ExecutionStrategy, stage: Stage) -> Union[Stage, Reply]:
        self._checked = None
        self._boundary = 'strategy'
        self.control.check()
        if self._strategy_steps >= self._harness.limits.strategy_steps:
            raise RunStopped("strategy_step_limit")
        self._strategy_steps += 1
        self.emit(
            "strategy_step", strategy_step=self._strategy_steps, strategy=strategy.name,
            stage=stage.name, tool_batches=self._active_capabilities.tool_batches,
        )
        self.control.check()
        outcome = strategy.step(self, stage)
        self.control.check()
        if not isinstance(outcome, (Stage, Reply)):
            raise TypeError("A strategy step must return a Stage or Reply.")
        return outcome

    def step_child(
        self, strategy: ExecutionStrategy, stage: Stage, *, request: str, slot: str, history_start: int,
    ) -> Union[Stage, Reply]:
        """Advance one synchronous child step under the current budgets and plugin lifetime.

        Pass the same request, trace slot and parent-relative history offset on each
        step of a child. The parent owns the returned stage or intermediate reply.
        Invalid scope arguments raise ValueError. Only the outer reply is checked.
        """
        if not isinstance(request, str) or not isinstance(slot, str) or not slot.strip():
            raise ValueError("A child needs a text request and a non-empty trace slot.")
        if type(history_start) is not int or not 0 <= history_start <= len(self.state.history):
            raise ValueError("Child history_start must be a valid offset in the parent's history.")
        child_capabilities = capabilities_of(strategy)
        parent = self.task, self._path, self._history_start, self._active_capabilities
        self.task = replace(self.task, request=request)
        self._active_capabilities = child_capabilities
        self._path += (slot,)
        self._history_start += history_start
        try:
            return self._dispatch(strategy, stage)
        finally:
            self.task, self._path, self._history_start, self._active_capabilities = parent

    def _mount_plugins(self, lifetime: ExitStack) -> None:
        mount_plugins(self._harness.plugins, self._components, lifetime)
        self.emit(
            "plugins_ready",
            tools={name: tool.version for name, tool in self._components.tools.items()},
            extensions=[extension.name for extension in self._components.extensions],
            finish_checks=[check.name for check in self._components.finish_checks],
        )

    @property
    def state(self) -> State:
        state = self._store.load()
        if self._path:
            return State(self.task, state.history[self._history_start:])
        return state

    def _append_history(self, entry: HistoryEntry) -> None:
        state = self._store.load()
        self._store.save(replace(state, history=state.history + (entry,)))
        self.emit("state_updated", step=self._steps, entries=len(state.history) + 1)

    def emit(self, kind: str, **details: object) -> None:
        if self._harness.trace is not None:
            root = self._root
            if root._on_checkpoint is not None:
                details["usage"] = dict(
                    steps=root._steps, tool_calls=root._tool_calls,
                    tool_actions=root._tool_actions, strategy_steps=root._strategy_steps,
                    tree_steps=self._tree.steps, tree_tool_calls=self._tree.tool_calls,
                    tree_tokens=self._tree.tokens, missing_usage=self._tree.unknown,
                )
            if self._path or kind == "strategy_step":
                details["path"] = list(self._path)
            with self._tree.lock:
                self._sequence += 1
                self._harness.trace(TraceEvent(
                    self.run_id, self.task.task_id, self._sequence,
                    datetime.now(timezone.utc).isoformat(), kind, details,
                ))

    def emit_end(self, status: str) -> None:
        source = self.control.source
        if status == "timeout":
            source = "deadline"
        elif status.endswith("_limit"):
            source = "budget"
        self.emit(
            "run_finished", cleanup_ms=getattr(self, "_cleanup_ms", None), status=status, stop_reason=self.control.reason or (status if source else None),
            stop_source=source,
            stop_requested_at=self.control.requested_at, boundary=self._boundary,
            tree_tokens=self._tree.tokens, missing_usage=self._tree.unknown, effects=list(self._effects),
            steps=self._steps, tool_calls=self._tool_calls,
            strategy_steps=self._strategy_steps, elapsed_ms=elapsed_ms(self._started),
            tree_steps=self._tree.steps, tree_tool_calls=self._tree.tool_calls,
            **({"quota": {key: value for key, value in self.control.account.report().items()
                          if key != "services"}} if self.control.account and self._root is self else {}),
        )

    def finish(self, status: str, answer: Optional[str] = None) -> RunResult:
        self.emit_end(status)
        return RunResult(
            self.run_id, status, self.state, self._steps, self._tool_calls, answer,
            strategy_steps=self._strategy_steps, checkpoint=self._waiting,
            effects=tuple(self._effects), stop_reason=self.control.reason,
            tree_tokens=self._tree.tokens, missing_usage=self._tree.unknown,
            tree_steps=self._tree.steps, tree_tool_calls=self._tree.tool_calls,
        )

    def decide(self, *, feedback: Optional[Feedback] = None, include_tools: bool = True) -> Action:
        """Ask the model with per-call guidance and optional tool descriptions.

        The strategy still decides whether to execute a returned tool request.
        """
        self._checked = None
        harness = self._harness
        self.control.check()
        if harness.model is None:
            raise ValueError("Run.decide requires a model in the profile.")
        router = harness.model
        if getattr(type(router), "candidates", None) is None:
            return self._decide_with(router, feedback, include_tools)
        candidates = tuple(router.candidates(self.task))
        if not candidates:
            raise RunStopped("no_eligible_model")
        for index, model in enumerate(candidates):
            try:
                outcome = self._decide_with(model, feedback, include_tools)
                if hasattr(router, "record"):
                    router.record(model, None)
                return outcome
            except RunStopped as error:
                cause = error.__cause__
                if isinstance(cause, ModelFailure) and hasattr(router, "record"):
                    router.record(model, cause)
                if (not isinstance(cause, ModelFailure) or index + 1 >= len(candidates)
                        or not router.retryable(cause)):
                    raise
                delay = router.delay(index) if hasattr(router, "delay") else 0
                self.emit("model_fallback", previous=model.name, next=candidates[index + 1].name, delay=delay)
                if delay:
                    self.control.wait(delay)
        raise AssertionError("No model decision")

    def _decide_with(self, model: Model, feedback, include_tools) -> Action:
        harness = self._harness
        self._boundary = "model"
        self.control.check()
        if self._steps >= harness.limits.steps:
            raise RunStopped("step_limit")
        step = self._steps + 1
        self._tree.check_model()
        specs = harness.access.visible(tool.spec for tool in self._components.tools.values()) if include_tools else ()
        if self.control.authorize is not None and not self.control.authorize("model", model.name):
            raise RunStopped("model_forbidden")
        if self.control.select_tools is not None:
            selected = tuple(self.control.select_tools(self.task, specs)) if include_tools else ()
            if len(set(selected)) != len(selected) or not set(selected).issubset(s.name for s in specs):
                raise ValueError("Tool selection must be a subset of visible tools")
            self._selected_tools = frozenset(selected)
            specs = tuple(spec for spec in specs if spec.name in self._selected_tools)
        context = harness.context_builder(self.state, specs)
        if feedback is not None:
            context = replace(context, history=context.history + (feedback,))
        for extension in self._components.extensions:
            if extension.before_model is not None:
                context = extension.before_model(context)
                self.emit("extension_applied", step=step, point="before_model", name=extension.name)
        context = replace(context, tools=harness.access.visible(context.tools) if include_tools else ())
        if self._selected_tools is not None:
            context = replace(context, tools=tuple(s for s in context.tools if s.name in self._selected_tools))
        context_info = {}
        if harness.context_policy is not None:
            try:
                plan = harness.context_policy.prepare(context, model=model, run_id=self.run_id)
            except ContextOverflow as error:
                self.emit("context_rejected", step=step, budget=dict(error.report))
                raise RunStopped("context_limit") from error
            context = plan.context
            visible = harness.access.visible(context.tools) if include_tools else ()
            if self._selected_tools is not None:
                visible = tuple(s for s in visible if s.name in self._selected_tools)
            if visible != context.tools:
                context = replace(context, tools=visible)
            context_info["budget"] = dict(plan.report)
            summary = plan.report.get("summary_model")
            if summary:
                with self._tree.lock:
                    self._tree.tokens += summary["input_tokens"] + summary["output_tokens"]
                    self._tree.unknown += summary["missing_usage"]
        self.control.check()
        if context.messages or context.references:
            context_info.update(messages=len(context.messages), references=len(context.references))
        self.emit("context_built", model=model.name, step=step, entries=len(context.history), **context_info)
        started = perf_counter()
        self.control.check()
        if harness.context_policy is not None:
            revalidate = getattr(plan, "revalidate", None)
            if revalidate is not None and not revalidate():
                self.emit("context_revoked", step=step)
                raise RunStopped("context_revoked")
        if self.control.authorize and not self.control.authorize("model", model.name):
            raise RunStopped("model_forbidden")
        self.control.check()
        with reserve("model", model.name) as ticket, measure_attempt() as transport:
            self._tree.charge_model()
            self._steps = step
            if self._root._on_checkpoint is not None:
                self.emit("model_dispatched", model=model.name, step=step)
            try:
                ticket.dispatch()
                streaming = getattr(model, "decide_stream", None)
                if streaming is not None and getattr(model, "stream", False) is True:
                    def forward(text):
                        self.control.delta(text, origin={"run_id":self.run_id,"step":step,"model":model.name})
                    decision = streaming(context, forward)
                else:
                    decision = model.decide(context)
            except ModelFailure as error:
                self._tree.settle(None, None)
                self.emit("model_failed", model=model.name, step=step, code=str(error), elapsed_ms=elapsed_ms(started), **transport)
                self.control.check()
                raise RunStopped("model_error") from error
            except BaseException as error:
                self._tree.settle(None, None)
                self.emit("model_interrupted", model=model.name, step=step, **transport, code=type(error).__name__,
                          elapsed_ms=elapsed_ms(started))
                raise
            ticket.usage(decision.input_tokens, decision.output_tokens)
        self._tree.settle(decision.input_tokens, decision.output_tokens)
        try:
            self.control.check()
        except RunStopped as stopped:
            self.emit("model_interrupted", model=model.name, step=step, **transport, code=str(stopped),
                      input_tokens=decision.input_tokens, output_tokens=decision.output_tokens,
                      cached_input_tokens=decision.cached_input_tokens,
                      elapsed_ms=elapsed_ms(started))
            raise
        raw = decision
        try:
            for extension in self._components.extensions:
                if extension.after_model is not None:
                    decision = extension.after_model(decision)
                    self.emit("extension_applied", step=step, point="after_model", name=extension.name)
            action = decision.action
        except Exception as error:
            self.emit("model_interrupted", model=model.name, step=step, **transport, code=type(error).__name__,
                      input_tokens=raw.input_tokens, output_tokens=raw.output_tokens,
                      cached_input_tokens=raw.cached_input_tokens, elapsed_ms=elapsed_ms(started))
            raise
        usage = dict(model=model.name, step=step, input_tokens=raw.input_tokens,
                     output_tokens=raw.output_tokens, cached_input_tokens=raw.cached_input_tokens,
                     elapsed_ms=elapsed_ms(started), **transport)
        if isinstance(action, ToolBatch) and not self._active_capabilities.tool_batches:
            # Keep the established error code. Each physical attempt has one outcome.
            self.emit("model_failed", code="batch_requires_tool_loop", **usage)
            raise RunStopped("model_error")
        if not isinstance(action, (ToolCall, ToolBatch, Reply)):
            self.emit("model_failed", code="invalid_action", **usage)
            raise RunStopped("model_error")
        self.emit("model_decided", action=type(action).__name__,
                  tool=action.name if isinstance(action, ToolCall) else None, **usage)
        return action

    def delegate_many(self, branches, *, workers=4):
        """Run bounded reads in input order. Tools must declare read and parallel_safe."""
        if type(workers) is not int or workers < 1:
            raise ValueError("Expected positive worker limit")
        entries = tuple(branches)
        if len({task.task_id for _, task in entries}) != len(entries):
            raise ValueError("Child task IDs must be unique")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            def run(item):
                return self.delegate(*item, _parallel=True)
            return tuple(pool.map(run, entries))

    def delegate(self, profile, task: Task, *, resume=None, event=None, _parallel=False) -> RunResult:
        """Run one synchronous child with independent state and an explicit tool scope."""
        self._checked = None
        self.control.check()
        if self._tree.limits is None or profile.access.allow is None:
            raise ToolFailure("delegation_scope_required")
        if len(self._lineage) > self._tree.limits.max_depth or profile.name in self._lineage:
            raise ToolFailure("delegation_depth")
        if self.control.authorize is not None and not self.control.authorize("delegate", (profile, task)):
            raise ToolFailure("delegation_denied")
        self.emit("child_started", profile=profile.name)
        child = profile.build(self._harness.trace).run(
            task, control=self.control, _parent=self, resume=resume, event=event, _parallel=_parallel,
        )
        with self._tree.lock:
            self._effects.extend(child.effects)
        self.emit("child_finished", child_run_id=child.run_id, status=child.status,
                  steps=child.steps, tool_calls=child.tool_calls)
        return child

    def _charge_action(self) -> None:
        if self._tool_actions >= self._harness.limits.tool_actions:
            raise RunStopped("tool_limit")
        self._tool_actions += 1

    def call_tool(self, call: ToolCall) -> Observation:
        self._checked = None
        self._boundary = 'tool'
        self.control.check()
        if self._recover_tool is None:
            self._charge_action()
        observation = self._execute_tool(call)
        for extension in self._components.extensions:
            if extension.after_tool is not None:
                observation = extension.after_tool(observation)
                self.emit("extension_applied", step=self._steps, point="after_tool", name=extension.name)
        if call.call_id:
            observation = LinkedObservation(observation.tool, observation.result, observation.failure,
                                            call.call_id, call.name, deepcopy(call.arguments))
        self._append_history(observation)
        return observation

    def _reject(self, call: ToolCall, failure: Failure) -> Observation:
        if self._recover_tool is not None:
            self._charge_action()
        self.emit("tool_rejected", step=self._steps, tool=call.name, code=failure.code)
        return Observation(call.name, failure=failure)

    def _execute_tool(self, call: ToolCall) -> Observation:
        harness = self._harness
        step = self._steps
        for extension in self._components.extensions:
            if extension.before_tool is not None:
                outcome = extension.before_tool(call)
                self.emit("extension_applied", step=step, point="before_tool", name=extension.name)
                if isinstance(outcome, Failure):
                    return self._reject(call, outcome)
                call = outcome
        tool = self._components.tools.get(call.name)
        if tool is None:
            return self._reject(call, Failure("unknown_tool"))
        if self._parallel and (tool.effect != "read" or not tool.parallel_safe):
            return self._reject(call, Failure("parallel_tool_forbidden"))
        if not harness.access.permits(call.name) or (self._selected_tools is not None and call.name not in self._selected_tools):
            return self._reject(call, Failure("tool_forbidden"))
        call = deepcopy(call)
        if not valid_arguments(tool, call) or (tool.validate_input is not None
                                               and not tool.validate_input(deepcopy(call.arguments))):
            return self._reject(call, Failure("invalid_arguments"))
        if self.control.authorize is not None and not self.control.authorize("tool", deepcopy(call)):
            return self._reject(call, Failure("tool_forbidden"))
        if self._recover_tool is not None:
            result = self._recover_tool(tool, dict(call.arguments))
            if result is not None:
                self.emit("tool_recovered", step=step, tool=call.name, fields=sorted(result))
                return Observation(call.name, result=dict(result))
            self._charge_action()

        if isinstance(tool.execute, Delegation):
            delegate = tool.execute

            def dispatch(arguments, invocation):
                child = self.delegate(delegate.profile, delegate.task(arguments, invocation))
                if child.status in ("cancelled", "timeout"):
                    raise RunStopped(child.status)
                return delegate.project(child)

            tool = replace(tool, execute=dispatch)
        for attempt in range(1, harness.limits.tool_attempts + 1):
            self.control.check()
            started = perf_counter()
            operation = f"{self.run_id}.{self._tool_actions}" if tool.effect in ("write", "idempotent") else None
            invocation = ToolInvocation(self.run_id, step, attempt, operation)
            self._tree.check_tool()
            self.emit("tool_started", step=step, tool=call.name, attempt=attempt, fields=sorted(call.arguments))
            invoked = False
            try:
                # Admission precedes one-use approvals and side effects.
                with reserve("tool", call.name) as ticket:
                    self.control.check()
                    if self.control.authorize and not self.control.authorize("tool", deepcopy(call)):
                        self.emit("tool_aborted", step=step, tool=call.name, attempt=attempt, invoked=False,
                                  code="tool_forbidden")
                        return Observation(call.name, failure=Failure("tool_forbidden"))
                    if attempt == 1 and self.control.admit and not self.control.admit(deepcopy(call)):
                        self.emit("tool_aborted", step=step, tool=call.name, attempt=attempt, invoked=False,
                                  code="approval_required")
                        return Observation(call.name, failure=Failure("approval_required"))
                    self._tree.charge_tool()
                    ticket.dispatch()
                    invoked = True
                    self._tool_calls += 1
                    if self._root._on_checkpoint is not None:
                        self.emit("tool_dispatched", tool=call.name, step=step, attempt=attempt)
                    receipt = None
                    if operation:
                        receipt = {"tool": call.name, "operation": operation, "status": "unknown"}
                        self._effects.append(receipt)
                    try:
                        result = dict(harness.executor.invoke(tool, deepcopy(dict(call.arguments)), invocation))
                        if tool.validate_output is not None and not tool.validate_output(deepcopy(result)):
                            raise ToolFailure("invalid_tool_result")
                    except ToolFailure as error:
                        failure = error.failure
                        self.emit(
                            "tool_failed", step=step, tool=call.name, attempt=attempt,
                            code=failure.code, retryable=failure.retryable, elapsed_ms=elapsed_ms(started),
                        )
                        if (attempt == harness.limits.tool_attempts or tool.effect == "write" or
                                not failure.retryable or not harness.retry_policy.should_retry(failure, attempt)):
                            return Observation(call.name, failure=failure)
                        self.emit("tool_retrying", step=step, tool=call.name, attempt=attempt, code=failure.code)
                    except BaseException as error:
                        self.emit("tool_aborted", step=step, tool=call.name, attempt=attempt, invoked=True,
                                  code=type(error).__name__)
                        raise
                    else:
                        if receipt:
                            receipt["status"] = "acknowledged"
                        self.emit(
                            "tool_completed", step=step, tool=call.name, attempt=attempt,
                            fields=sorted(result), elapsed_ms=elapsed_ms(started),
                        )
                        return Observation(call.name, result=result)
            except RunStopped as error:
                if not invoked:
                    self.emit("tool_aborted", step=step, tool=call.name, attempt=attempt,
                              invoked=False, code=str(error))
                raise
        raise AssertionError("Positive tool-attempt limit guarantees a result.")

    def _accept_delivery(self, reply: Reply) -> bool:
        """Consume an explicit verdict once, in the same run and dispatch only."""
        self.control.check()
        if not isinstance(reply, Reply):
            raise TypeError("A loop must return a Reply")
        checked, self._checked = self._checked, None
        if not self._components.finish_checks:
            return True
        if checked is not None and checked[0] == reply:
            if not checked[1]:
                return False
            if checked[2] is not None and checked[2] == self.state:
                return True
        return self._check_reply(self.state, reply)

    def check_finish(self, reply: Reply) -> bool:
        """Check explicitly from a driver. No new dispatch may reuse this verdict."""
        self.control.check()
        self._checked = None
        if not self._components.finish_checks:
            return True
        state = self.state
        # Frozen observations can still contain mutable result dictionaries.
        # Only an explicit, root-level check can be reused at handoff.
        try:
            snapshot = deepcopy(state) if not self._path else None
        except (TypeError, ValueError, RecursionError):
            # An opaque tool value may not support copying. Recheck on return.
            snapshot = None
        accepted = self._check_reply(state, reply)
        if not self._path:
            self._checked = (reply, accepted, snapshot if accepted else None)
        return accepted

    def _check_reply(self, state: State, reply: Reply) -> bool:
        for check in self._components.finish_checks:
            feedback = check.check(state, reply)
            self.emit("finish_checked", step=self._steps, check=check.name, accepted=feedback is None)
            if feedback is not None:
                self._append_history(feedback)
                return False
        return True


def valid_arguments(tool: Tool, call: ToolCall) -> bool:
    declared = {argument.name: argument for argument in tool.spec.arguments}
    if call.arguments.keys() - declared.keys():
        return False
    for name, argument in declared.items():
        if name not in call.arguments:
            if argument.required:
                return False
        elif type(call.arguments[name]) is not argument.type:
            return False
    return True


def elapsed_ms(started: float) -> float:
    return round((perf_counter() - started) * 1000, 3)
