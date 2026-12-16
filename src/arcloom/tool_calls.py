"""Physical tool attempts after argument validation and optional recovery."""

from copy import deepcopy
from time import perf_counter

from .contracts import Failure, Observation, ToolFailure, ToolInvocation
from .control import RunStopped
from .shared.admission import reserve
from .shared.attempts import elapsed_ms


def invoke_tool(executor, tool, arguments, invocation):
    """Pass one approved physical attempt to the selected executor."""
    result = dict(executor.invoke(tool, deepcopy(dict(arguments)), invocation))
    if tool.validate_output is not None and not tool.validate_output(deepcopy(result)):
        raise ToolFailure("invalid_tool_result")
    return result


def execute_tool(tool, call, *, log, executor, budget, receipts, check, reject, retry):
    """Recheck live policy for every attempt, consume approval only on the first."""
    step = log.step
    for attempt in range(1, budget.limits.tool_attempts + 1):
        check()
        started = perf_counter()
        operation = f"{log.run_id}.{budget.tool_actions}" if tool.effect in ("write", "idempotent") else None
        invocation = ToolInvocation(log.run_id, step, attempt, operation)
        budget.tree.check_tool()
        log.emit("tool_started", step=step, tool=call.name, attempt=attempt, fields=sorted(call.arguments))
        invoked = False
        try:
            # Admission precedes one-use approvals and side effects.
            with reserve("tool", call.name) as ticket:
                check()
                rejection = reject(call, attempt)
                if rejection is not None:
                    log.emit("tool_aborted", step=step, tool=call.name, attempt=attempt, invoked=False,
                              code=rejection)
                    return Observation(call.name, failure=Failure(rejection))
                budget.tree.charge_tool()
                ticket.dispatch()
                budget.record_tool()
                invoked = True
                if log.durable:
                    log.emit("tool_dispatched", tool=call.name, step=step, attempt=attempt)
                receipt = receipts.begin(call.name, operation)
                try:
                    result = invoke_tool(executor, tool, call.arguments, invocation)
                except ToolFailure as error:
                    failure = error.failure
                    log.emit(
                        "tool_failed", step=step, tool=call.name, attempt=attempt,
                        code=failure.code, retryable=failure.retryable, elapsed_ms=elapsed_ms(started),
                    )
                    if (attempt == budget.limits.tool_attempts or tool.effect == "write" or
                            not failure.retryable or not retry(failure, attempt)):
                        return Observation(call.name, failure=failure)
                    log.emit("tool_retrying", step=step, tool=call.name, attempt=attempt, code=failure.code)
                except BaseException as error:
                    log.emit("tool_aborted", step=step, tool=call.name, attempt=attempt, invoked=True,
                              code=type(error).__name__)
                    raise
                else:
                    receipts.acknowledge(receipt)
                    log.emit(
                        "tool_completed", step=step, tool=call.name, attempt=attempt,
                        fields=sorted(result), elapsed_ms=elapsed_ms(started),
                    )
                    return Observation(call.name, result=result)
        except RunStopped as error:
            if not invoked:
                log.emit("tool_aborted", step=step, tool=call.name, attempt=attempt,
                          invoked=False, code=str(error))
            raise
    raise AssertionError("Positive tool-attempt limit guarantees a result.")
