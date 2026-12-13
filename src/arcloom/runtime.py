"""Run a task using an explicitly assembled set of components."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from time import perf_counter
from typing import Callable, Optional
from uuid import uuid4

from .contracts import (
    ContextBuilder, Failure, FinishCheck, FullContext, Limits, Model, ModelFailure,
    Observation, Reply, RetryPolicy, RunResult, State, Task, Tool, ToolCall, ToolFailure,
    ToolInvocation,
)
from .trace import TraceEvent

HARNESS_VERSION = "arcloom@1"


def no_retry(failure: Failure, attempt: int) -> bool:
    return False


NO_RETRY = RetryPolicy("no-retry@1", no_retry)
Emit = Callable[..., None]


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

    def run(self, task: Task) -> RunResult:
        run_id = uuid4().hex
        sequence = 0
        started = perf_counter()
        state = State(task)
        steps = tool_calls = 0

        def emit(kind: str, **details: object) -> None:
            nonlocal sequence
            if self.trace is not None:
                sequence += 1
                self.trace(TraceEvent(
                    run_id, task.task_id, sequence, datetime.now(timezone.utc).isoformat(),
                    kind, details,
                ))

        def finish(status: str, answer: Optional[str] = None) -> RunResult:
            emit(
                "run_finished", status=status, steps=steps, tool_calls=tool_calls,
                elapsed_ms=elapsed_ms(started),
            )
            return RunResult(run_id, status, state, steps, tool_calls, answer)

        emit(
            "run_started", harness=HARNESS_VERSION, model=self.model.name,
            context=self.context_builder.name, retry_policy=self.retry_policy.name,
            tools={name: tool.version for name, tool in self.tools.items()},
            finish_checks=[check.name for check in self.finish_checks],
            max_steps=self.limits.steps, max_tool_attempts=self.limits.tool_attempts,
        )

        for steps in range(1, self.limits.steps + 1):
            context = self.context_builder(state, self.specs)
            emit("context_built", step=steps, entries=len(context.history))
            model_started = perf_counter()
            try:
                decision = self.model.decide(context)
            except ModelFailure as error:
                emit("model_failed", step=steps, code=str(error), elapsed_ms=elapsed_ms(model_started))
                return finish("model_error")
            action = decision.action
            emit(
                "model_decided", step=steps, action=type(action).__name__,
                tool=action.name if isinstance(action, ToolCall) else None,
                input_tokens=decision.input_tokens, output_tokens=decision.output_tokens,
                elapsed_ms=elapsed_ms(model_started),
            )
            if isinstance(action, ToolCall):
                observation, attempts = self._call_tool(action, run_id, steps, emit)
                tool_calls += attempts
                state = replace(state, history=state.history + (observation,))
            elif isinstance(action, Reply):
                for check in self.finish_checks:
                    feedback = check.check(state, action)
                    emit("finish_checked", step=steps, check=check.name, accepted=feedback is None)
                    if feedback is not None:
                        state = replace(state, history=state.history + (feedback,))
                        break
                else:
                    return finish(action.status, action.text)
            else:
                emit("model_failed", step=steps, code="invalid_action")
                return finish("model_error")
            emit("state_updated", step=steps, entries=len(state.history))

        return finish("step_limit")

    def _call_tool(
        self, call: ToolCall, run_id: str, step: int, emit: Emit,
    ) -> tuple[Observation, int]:
        tool = self.tools.get(call.name)
        if tool is None:
            emit("tool_rejected", step=step, tool=call.name, code="unknown_tool")
            return Observation(call.name, failure=Failure("unknown_tool")), 0
        if not valid_arguments(tool, call):
            emit("tool_rejected", step=step, tool=call.name, code="invalid_arguments")
            return Observation(call.name, failure=Failure("invalid_arguments")), 0

        for attempt in range(1, self.limits.tool_attempts + 1):
            started = perf_counter()
            emit("tool_started", step=step, tool=call.name, attempt=attempt, fields=sorted(call.arguments))
            try:
                result = dict(tool.execute(dict(call.arguments), ToolInvocation(run_id, step, attempt)))
            except ToolFailure as error:
                failure = error.failure
                emit(
                    "tool_failed", step=step, tool=call.name, attempt=attempt,
                    code=failure.code, retryable=failure.retryable, elapsed_ms=elapsed_ms(started),
                )
                if attempt == self.limits.tool_attempts or not self.retry_policy.should_retry(failure, attempt):
                    return Observation(call.name, failure=failure), attempt
                emit("tool_retrying", step=step, tool=call.name, attempt=attempt, code=failure.code)
            else:
                emit(
                    "tool_completed", step=step, tool=call.name, attempt=attempt,
                    fields=sorted(result), elapsed_ms=elapsed_ms(started),
                )
                return Observation(call.name, result=result), attempt
        raise AssertionError("Positive tool-attempt limit guarantees a result.")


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
