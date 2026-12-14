"""Trusted adapters for existing provider contracts. No Run or harness imports."""

from dataclasses import replace

from .contracts import ContextPlan, ModelFailure
from .control import RunStopped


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
