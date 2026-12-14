"""Trusted adapters for existing provider contracts. No Run or harness imports."""

from copy import deepcopy
from dataclasses import replace

from .contracts import ContextPlan, Failure, ModelFailure, ToolFailure
from .control import Delegation, RunStopped


def route(source, task, attempt, on_fallback):
    """Adapt one model or a finite legacy router. Providers never receive attempt."""
    if getattr(type(source), "candidates", None) is None:
        return attempt(source)
    candidates = tuple(source.candidates(task))
    if not candidates:
        raise RunStopped("no_eligible_model")
    record = getattr(source, "record", None)
    for index, model in enumerate(candidates):
        try:
            action = attempt(model)
        except RunStopped as error:
            cause = error.__cause__
            if not isinstance(cause, ModelFailure):
                raise
            if record is not None:
                record(model, cause)
            if index + 1 == len(candidates) or not source.retryable(cause):
                raise
            delay = source.delay(index) if hasattr(source, "delay") else 0
            on_fallback(model.name, candidates[index + 1].name, delay)
        else:
            if record is not None:
                record(model, None)
            return action
    raise AssertionError("No model decision")


def invoke_model(model, context, forward):
    """Select the provider's transport only after runtime admission."""
    streaming = getattr(model, "decide_stream", None)
    if streaming is not None and getattr(model, "stream", False) is True:
        return streaming(context, forward)
    return model.decide(context)


def extend(extensions, point, value, step, emit):
    for extension in extensions:
        handler = getattr(extension, point)
        if handler is not None:
            value = handler(value)
            emit("extension_applied", step=step, point=point, name=extension.name)
    return value


def _visible(context, names):
    # Providers can reorder or shorten descriptions, but cannot add capabilities.
    visible = tuple(spec for spec in context.tools if spec.name in names)
    return context if visible == context.tools else replace(context, tools=visible)


def prepare_context(builder, policy, state, specs, *, feedback, extensions, model, run_id, step, emit):
    """Build a fresh view for each physical model, including each fallback."""
    names = frozenset(spec.name for spec in specs)
    context = builder(state, specs)
    if feedback is not None:
        context = replace(context, history=context.history + (feedback,))
    context = extend(extensions, "before_model", context, step, emit)
    context = _visible(context, names)
    if policy is None:
        return ContextPlan(context, {})
    plan = policy.prepare(context, model=model, run_id=run_id)
    return ContextPlan(_visible(plan.context, names), plan.report, getattr(plan, "revalidate", None))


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


def invoke_tool(executor, tool, arguments, invocation):
    """Pass one approved physical attempt to the selected executor."""
    result = dict(executor.invoke(tool, deepcopy(dict(arguments)), invocation))
    if tool.validate_output is not None and not tool.validate_output(deepcopy(result)):
        raise ToolFailure("invalid_tool_result")
    return result


def parallel(entries, run, workers):
    """Load the pool only when a workflow actually requests parallel reads."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return tuple(pool.map(run, entries))
