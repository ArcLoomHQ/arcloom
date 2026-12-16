"""Prepare, authorize and execute attempts for one tool request."""

from copy import deepcopy
from dataclasses import replace
from time import perf_counter

from .contracts import Failure, Observation, Tool, ToolCall, ToolFailure, ToolInvocation
from .control import Delegation, RunStopped
from .shared.admission import reserve
from .shared.attempts import elapsed_ms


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


def prepare_tool(extensions, call, step, emit):
    """Keep the last rewritten name if a subsequent extension refuses the call."""
    for extension in extensions:
        if extension.before_tool is not None:
            outcome = extension.before_tool(call)
            if isinstance(outcome, Failure):
                return call, outcome
            call = outcome
            emit("extension_applied", step=step, point="before_tool", name=extension.name)
    return call, None


def bind_tool(tool, delegate):
    """Bind a child workflow without giving the executor a Run."""
    target = tool.execute
    if not isinstance(target, Delegation):
        return tool

    def dispatch(arguments, invocation):
        child = delegate(target.profile, target.task(arguments, invocation))
        if child.status in ("cancelled", "timeout"):
            raise RunStopped(child.status)
        return target.project(child)

    return replace(tool, execute=dispatch)


def validated_call(tool, call, *, parallel, permits, authorize):
    """Only copy the arguments after name and scope checks have passed."""
    if tool is None:
        return call, Failure("unknown_tool")
    if parallel and (tool.effect != "read" or not tool.parallel_safe):
        return call, Failure("parallel_tool_forbidden")
    if not permits(call.name):
        return call, Failure("tool_forbidden")
    call = deepcopy(call)
    if not valid_arguments(tool, call) or (tool.validate_input is not None
                                           and not tool.validate_input(deepcopy(call.arguments))):
        return call, Failure("invalid_arguments")
    if not authorize(call):
        return call, Failure("tool_forbidden")
    return call, None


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
