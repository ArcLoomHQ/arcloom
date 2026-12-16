"""One task's live execution. The reusable host creates an instance for each run."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from time import perf_counter
from typing import TYPE_CHECKING, Callable, Mapping, Optional, Union
from uuid import uuid4

from ..control.budget import RunBudget, TreeBudget
from ..contracts import (
    Action, Checkpoint, Failure, Feedback, HistoryEntry, LinkedObservation, Model,
    Observation, Reply, RunResult, State, Task, Tool, ToolCall, ToolFailure,
)
from ..control.control import RunControl, RunStopped
from .delivery import Delivery
from .dispatch import Frame, Scheduler, ToolSelections, parallel
from ..extensions.hooks import extend, prepare_tool
from ..host import StrategyFactory
from ..calls.model_calls import build_plan, check_plan, model_action, request_model, route
from ..extensions.plugins import RunComponents
from .snapshots import Receipts, snapshot
from ..drivers.strategies import ExecutionStrategy, Stage
from ..observability.timing import elapsed_ms
from ..calls.tool_calls import bind_tool, execute_tool, validated_call
from ..observability.trace import AttemptLog, RunTrace, stop_fields

if TYPE_CHECKING:
    from ..runtime import Harness


ToolRecovery = Callable[[Tool, Mapping[str, object]], Optional[Mapping[str, object]]]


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
        self.frame = Frame(task, harness.driver_capabilities)
        self.run_id = uuid4().hex
        self.event = event
        self._recover_tool = recover_tool
        self.selections = ToolSelections(self.control.select_tools, resume)
        self.receipts = Receipts(resume.effects if resume else ())
        self.is_root = _parent is None
        self._parallel = _parallel or bool(_parent and _parent._parallel)
        self._lineage = (*(_parent._lineage if _parent else ()), harness.profile)
        tree = _parent.budget.tree if _parent else TreeBudget(harness.tree_limits, resume)
        self.budget = RunBudget(harness.limits, tree, resume)
        self.trace = RunTrace(harness.trace, self.run_id, self.budget.snapshot if on_checkpoint is not None else None,
                              _parent.trace if _parent else None)
        self._started = perf_counter()
        self._boundary = 'start'
        self._store = harness.state_store(self.run_id, task)
        if resume is not None:
            self._store.save(resume.state)
        self._components = RunComponents(
            dict(harness.tools), list(harness.extensions), list(harness.finish_checks),
        )

        self.scheduler = Scheduler(self.control, capture=self._point, save=on_checkpoint,
                                   charge=self.budget.charge_strategy, emit=self.emit)
        self.delivery = Delivery(self._components.finish_checks, read_state=lambda: self.state,
                                 append=self._append_history, emit=self.emit)

    @property
    def task(self) -> Task:
        return self.frame.task

    def _point(self, driver: str, stage: Stage) -> Checkpoint:
        return Checkpoint(
            self.run_id, self._harness.profile, driver, snapshot(self.state), snapshot(stage),
            self._harness.limits, identity=self._harness.fingerprint, effects=self.receipts.export(),
            scope_key=self._harness.scope_key, tool_selections=self.selections.snapshot(),
            **self.budget.snapshot(),
        )

    def loop_boundary(self, stage: Stage) -> None:
        """Check cancellation and acknowledge pauses only at a declared safe step."""
        self.scheduler.loop_boundary(self._harness.loop, self.frame, stage)

    def execute(self, driver, resume, lifetime) -> Reply:
        self._components.mount(self._harness.plugins, lifetime, self.emit)
        if driver is not None:
            instance = driver.build() if isinstance(driver, StrategyFactory) else driver
            return self.scheduler.drive(instance, resume, advance=self._dispatch, accept=self._accept_delivery)
        loop = self._harness.loop
        assert loop is not None
        return self.scheduler.run_loop(loop.name, boundary=self.loop_boundary,
                                       invoke=lambda: loop.run(self), accept=self._accept_delivery)

    def _dispatch(self, strategy: ExecutionStrategy, stage: Stage) -> Union[Stage, Reply]:
        self.delivery.clear()
        self._boundary = 'strategy'
        return self.scheduler.step(strategy, stage, batches=self.frame.capabilities.tool_batches,
                                   invoke=lambda: strategy.step(self, stage))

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
        parent = self.frame
        self.frame = parent.child(strategy, request, slot, history_start)
        outcome = None
        try:
            outcome = self._dispatch(strategy, stage)
            return outcome
        finally:
            if not isinstance(outcome, Stage):
                self.selections.leave(self.frame.path)
            self.frame = parent

    @property
    def state(self) -> State:
        return self.frame.view(self._store.load())

    def _append_history(self, entry: HistoryEntry) -> None:
        state = self._store.load()
        self._store.save(replace(state, history=state.history + (entry,)))
        self.emit("state_updated", step=self.budget.steps, entries=len(state.history) + 1)

    def emit(self, kind: str, **details: object) -> None:
        self.trace.emit(kind, self.task.task_id, self.frame.path, details)

    def emit_end(self, status: str, cleanup_ms=None) -> None:
        self.emit(
            "run_finished", cleanup_ms=cleanup_ms, status=status, boundary=self._boundary,
            effects=list(self.receipts.export()), steps=self.budget.steps, tool_calls=self.budget.tool_calls,
            strategy_steps=self.budget.strategy_steps, elapsed_ms=elapsed_ms(self._started),
            **self.budget.tree.snapshot(), **stop_fields(self.control, status, self.is_root),
        )


    def finish(self, status: str, answer: Optional[str] = None, *, cleanup_ms=None) -> RunResult:
        self.emit_end(status, cleanup_ms)
        return RunResult(
            self.run_id, status, self.state, self.budget.steps, self.budget.tool_calls, answer,
            strategy_steps=self.budget.strategy_steps, checkpoint=self.scheduler.waiting,
            effects=self.receipts.export(), stop_reason=self.control.reason,
            **self.budget.tree.snapshot(),
        )

    def decide(self, *, feedback: Optional[Feedback] = None, include_tools: bool = True) -> Action:
        """Ask the model with per-call guidance and optional tool descriptions.

        The strategy still decides whether to execute a returned tool request.
        """
        self.delivery.clear()
        harness = self._harness
        self.control.check()
        if harness.model is None:
            raise ValueError("Run.decide requires a model in the profile.")

        def fallback(previous, following, delay):
            self.control.check()
            self.emit("model_fallback", previous=previous, next=following, delay=delay)
            if delay:
                self.control.wait(delay)

        def attempt(model):
            return self._decide_with(model, feedback, include_tools)

        return route(harness.model, self.task, attempt, fallback)

    def _decide_with(self, model: Model, feedback, include_tools) -> Action:
        harness = self._harness
        self._boundary = "model"
        self.control.check()
        step = self.budget.next_model_step()
        if not self.control.policy.permits("model", model.name):
            raise RunStopped("model_forbidden")
        specs = harness.access.visible(tool.spec for tool in self._components.tools.values()) if include_tools else ()
        specs = self.selections.visible(self.frame, specs, include_tools)
        log = AttemptLog(self.run_id, step, self.emit, self.trace.usage is not None)
        plan = build_plan(
            model, self.state, specs, builder=harness.context_builder, policy=harness.context_policy,
            feedback=feedback, extensions=self._components.extensions, log=log,
        )
        started = check_plan(plan, metered=harness.context_policy is not None, model=model,
                             tree=self.budget.tree, check=self.control.check, log=log)
        if not self.control.policy.permits("model", model.name):
            raise RunStopped("model_forbidden")
        self.control.check()

        def forward(text):
            self.control.delta(text, origin={"run_id": self.run_id, "step": step, "model": model.name})

        raw, transport = request_model(
            model, plan.context, log=log,
            budget=self.budget, check=self.control.check, forward=forward, started=started,
        )
        return model_action(raw, transport, model=model, log=log, started=started,
                            extensions=self._components.extensions, allow_batches=self.frame.capabilities.tool_batches)

    def delegate_many(self, branches, *, workers=4):
        """Run bounded reads in input order. Tools must declare read and parallel_safe."""
        return parallel(branches, self.delegate, workers)

    def delegate(self, profile, task: Task, *, resume=None, event=None, _parallel=False) -> RunResult:
        """Run one synchronous child with independent state and an explicit tool scope."""
        self.delivery.clear()
        self.control.check()
        if self.budget.tree.limits is None or profile.access.allow is None:
            raise ToolFailure("delegation_scope_required")
        if len(self._lineage) > self.budget.tree.limits.max_depth or profile.name in self._lineage:
            raise ToolFailure("delegation_depth")
        if not self.control.policy.permits("delegate", (profile, task)):
            raise ToolFailure("delegation_denied")
        self.emit("child_started", profile=profile.name)
        child = profile.build(self._harness.trace).run(
            task, control=self.control, _parent=self, resume=resume, event=event, _parallel=_parallel,
        )
        self.receipts.merge(child.effects)
        self.emit("child_finished", child_run_id=child.run_id, status=child.status,
                  steps=child.steps, tool_calls=child.tool_calls)
        return child

    def call_tool(self, call: ToolCall) -> Observation:
        self.delivery.clear()
        self._boundary = 'tool'
        self.control.check()
        if self._recover_tool is None:
            self.budget.charge_action()
        observation = self._execute_tool(call)
        observation = extend(
            self._components.extensions, "after_tool", observation, self.budget.steps, self.emit,
        )
        if call.call_id:
            observation = LinkedObservation(observation.tool, observation.result, observation.failure,
                                            call.call_id, call.name, deepcopy(call.arguments))
        self._append_history(observation)
        return observation

    def _reject(self, call: ToolCall, failure: Failure) -> Observation:
        if self._recover_tool is not None:
            self.budget.charge_action()
        self.emit("tool_rejected", step=self.budget.steps, tool=call.name, code=failure.code)
        return Observation(call.name, failure=failure)

    def _execute_tool(self, call: ToolCall) -> Observation:
        harness = self._harness
        step = self.budget.steps
        call, rejection = prepare_tool(self._components.extensions, call, step, self.emit)
        if rejection is not None:
            return self._reject(call, rejection)
        tool = self._components.tools.get(call.name)

        def permits(name):
            return self.selections.permits(self.frame, name, harness.access, self._components.tools.values())

        call, rejection = validated_call(tool, call, parallel=self._parallel, permits=permits,
                                         authorize=self.control.policy.permits_tool)
        if rejection is not None:
            return self._reject(call, rejection)
        if self._recover_tool is not None:
            result = self._recover_tool(tool, dict(call.arguments))
            if result is not None:
                self.emit("tool_recovered", step=step, tool=call.name, fields=sorted(result))
                return Observation(call.name, result=dict(result))
            self.budget.charge_action()

        tool = bind_tool(tool, self.delegate)
        return execute_tool(
            tool, call, log=AttemptLog(self.run_id, step, self.emit, self.trace.usage is not None),
            executor=harness.executor, budget=self.budget, receipts=self.receipts, check=self.control.check,
            reject=self.control.policy.rejection, retry=harness.retry_policy.should_retry,
        )

    def _accept_delivery(self, reply: Reply) -> bool:
        self.control.check()
        return self.delivery.accept(reply, self.budget.steps)

    def check_finish(self, reply: Reply) -> bool:
        """Only a root check in the current dispatch can be reused at handoff."""
        self.control.check()
        return self.delivery.check(reply, self.budget.steps, remember=not self.frame.path)
