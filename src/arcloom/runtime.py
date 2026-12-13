"""Run a task using an explicitly assembled set of components."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
from time import perf_counter
from typing import Callable, Optional
from uuid import uuid4

from .contracts import (
    Action, ContextBuilder, Failure, FinishCheck, FullContext, Limits, Model, ModelFailure,
    Observation, Reply, RetryPolicy, RunResult, State, Task, Tool, ToolCall, ToolFailure,
    ToolInvocation,
)
from .loops import AgentLoop, ToolLoop
from .plugins import PluginSelection, RunComponents, mount_plugins, resolve_plugins
from .services import Extension, LocalExecutor, MemoryStore, StateStoreFactory, ToolExecutor
from .trace import TraceEvent

HARNESS_VERSION = "arcloom@3"


def no_retry(failure: Failure, attempt: int) -> bool:
    return False


NO_RETRY = RetryPolicy("no-retry@1", no_retry)


class RunStopped(Exception):
    """An expected end condition enforced by the runtime."""


class Harness:
    def __init__(
        self,
        model: Model,
        tools: tuple[Tool, ...],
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
    ) -> None:
        self.model = model
        self.tools = {tool.spec.name: tool for tool in tools}
        if len(self.tools) != len(tools):
            raise ValueError("Tool names must be unique within a harness.")
        self.specs = tuple(tool.spec for tool in tools)
        self.context_builder = context_builder if context_builder is not None else FullContext()
        self.retry_policy = retry_policy
        self.finish_checks = finish_checks
        self.limits = limits
        self.trace = trace
        self.loop = loop if loop is not None else ToolLoop()
        self.state_store = state_store if state_store is not None else MemoryStore()
        self.executor = executor if executor is not None else LocalExecutor()
        self.extensions = extensions
        self.profile = profile
        self.plugins = resolve_plugins(plugins)

    def run(self, task: Task) -> RunResult:
        session = Run(self, task)
        session.emit(
            "run_started", harness=HARNESS_VERSION, profile=self.profile, model=self.model.name,
            context=self.context_builder.name, retry_policy=self.retry_policy.name,
            tools={name: tool.version for name, tool in self.tools.items()},
            finish_checks=[check.name for check in self.finish_checks],
            loop=self.loop.name, state_store=self.state_store.name, executor=self.executor.name,
            extensions=[extension.name for extension in self.extensions],
            plugins=[
                {"name": plugin.name, "version": plugin.version, "api_version": plugin.api_version,
                 "provides": list(plugin.provides), "requires": list(plugin.requires)}
                for plugin in self.plugins
            ],
            max_steps=self.limits.steps, max_tool_attempts=self.limits.tool_attempts,
            max_tool_actions=self.limits.tool_actions,
        )
        try:
            with ExitStack() as lifetime:
                if self.plugins:
                    session._mount_plugins(lifetime)
                reply = self.loop.run(session)
        except RunStopped as stopped:
            return session.finish(str(stopped))
        except Exception as error:
            session.emit("component_error", code=type(error).__name__)
            session.emit_end("component_error")
            raise
        return session.finish(reply.status, reply.text)


class Run:
    """Expose bounded operations to a loop without requiring it to assemble services."""

    def __init__(self, harness: Harness, task: Task) -> None:
        self._harness = harness
        self.run_id = uuid4().hex
        self.task = task
        self._sequence = 0
        self._started = perf_counter()
        self._store = harness.state_store(self.run_id, task)
        self._steps = self._tool_calls = 0
        self._tool_actions = 0
        self._components = RunComponents(
            dict(harness.tools), list(harness.extensions), list(harness.finish_checks),
        )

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
        return self._store.load()

    def emit(self, kind: str, **details: object) -> None:
        if self._harness.trace is not None:
            self._sequence += 1
            self._harness.trace(TraceEvent(
                self.run_id, self.task.task_id, self._sequence,
                datetime.now(timezone.utc).isoformat(), kind, details,
            ))

    def emit_end(self, status: str) -> None:
        self.emit(
            "run_finished", status=status, steps=self._steps, tool_calls=self._tool_calls,
            elapsed_ms=elapsed_ms(self._started),
        )

    def finish(self, status: str, answer: Optional[str] = None) -> RunResult:
        self.emit_end(status)
        return RunResult(self.run_id, status, self.state, self._steps, self._tool_calls, answer)

    def decide(self) -> Action:
        harness = self._harness
        if self._steps >= harness.limits.steps:
            raise RunStopped("step_limit")
        self._steps += 1
        step = self._steps
        specs = tuple(tool.spec for tool in self._components.tools.values())
        context = harness.context_builder(self.state, specs)
        for extension in self._components.extensions:
            if extension.before_model is not None:
                context = extension.before_model(context)
                self.emit("extension_applied", step=step, point="before_model", name=extension.name)
        self.emit("context_built", step=step, entries=len(context.history))
        started = perf_counter()
        try:
            decision = harness.model.decide(context)
        except ModelFailure as error:
            self.emit("model_failed", step=step, code=str(error), elapsed_ms=elapsed_ms(started))
            raise RunStopped("model_error") from error
        for extension in self._components.extensions:
            if extension.after_model is not None:
                decision = extension.after_model(decision)
                self.emit("extension_applied", step=step, point="after_model", name=extension.name)
        action = decision.action
        self.emit(
            "model_decided", step=step, action=type(action).__name__,
            tool=action.name if isinstance(action, ToolCall) else None,
            input_tokens=decision.input_tokens, output_tokens=decision.output_tokens,
            elapsed_ms=elapsed_ms(started),
        )
        if not isinstance(action, (ToolCall, Reply)):
            self.emit("model_failed", step=step, code="invalid_action")
            raise RunStopped("model_error")
        return action

    def call_tool(self, call: ToolCall) -> Observation:
        if self._tool_actions >= self._harness.limits.tool_actions:
            raise RunStopped("tool_limit")
        self._tool_actions += 1
        observation = self._execute_tool(call)
        for extension in self._components.extensions:
            if extension.after_tool is not None:
                observation = extension.after_tool(observation)
                self.emit("extension_applied", step=self._steps, point="after_tool", name=extension.name)
        state = self.state
        self._store.save(replace(state, history=state.history + (observation,)))
        self.emit("state_updated", step=self._steps, entries=len(state.history) + 1)
        return observation

    def _execute_tool(self, call: ToolCall) -> Observation:
        harness = self._harness
        step = self._steps
        for extension in self._components.extensions:
            if extension.before_tool is not None:
                outcome = extension.before_tool(call)
                self.emit("extension_applied", step=step, point="before_tool", name=extension.name)
                if isinstance(outcome, Failure):
                    self.emit("tool_rejected", step=step, tool=call.name, code=outcome.code)
                    return Observation(call.name, failure=outcome)
                call = outcome
        tool = self._components.tools.get(call.name)
        if tool is None:
            self.emit("tool_rejected", step=step, tool=call.name, code="unknown_tool")
            return Observation(call.name, failure=Failure("unknown_tool"))
        if not valid_arguments(tool, call):
            self.emit("tool_rejected", step=step, tool=call.name, code="invalid_arguments")
            return Observation(call.name, failure=Failure("invalid_arguments"))

        for attempt in range(1, harness.limits.tool_attempts + 1):
            started = perf_counter()
            self.emit("tool_started", step=step, tool=call.name, attempt=attempt, fields=sorted(call.arguments))
            invocation = ToolInvocation(self.run_id, step, attempt)
            self._tool_calls += 1
            try:
                result = dict(harness.executor.invoke(tool, dict(call.arguments), invocation))
            except ToolFailure as error:
                failure = error.failure
                self.emit(
                    "tool_failed", step=step, tool=call.name, attempt=attempt,
                    code=failure.code, retryable=failure.retryable, elapsed_ms=elapsed_ms(started),
                )
                if attempt == harness.limits.tool_attempts or not harness.retry_policy.should_retry(failure, attempt):
                    return Observation(call.name, failure=failure)
                self.emit("tool_retrying", step=step, tool=call.name, attempt=attempt, code=failure.code)
            else:
                self.emit(
                    "tool_completed", step=step, tool=call.name, attempt=attempt,
                    fields=sorted(result), elapsed_ms=elapsed_ms(started),
                )
                return Observation(call.name, result=result)
        raise AssertionError("Positive tool-attempt limit guarantees a result.")

    def check_finish(self, reply: Reply) -> bool:
        state = self.state
        for check in self._components.finish_checks:
            feedback = check.check(state, reply)
            self.emit("finish_checked", step=self._steps, check=check.name, accepted=feedback is None)
            if feedback is not None:
                self._store.save(replace(state, history=state.history + (feedback,)))
                self.emit("state_updated", step=self._steps, entries=len(state.history) + 1)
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
