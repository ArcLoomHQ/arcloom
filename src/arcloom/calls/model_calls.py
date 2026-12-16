"""Route a request, verify model inputs and validate the action after extensions."""

from dataclasses import replace
from time import perf_counter

from ..billing.admission import reserve
from ..contracts import ContextOverflow, ContextPlan, ModelFailure, Reply, ToolBatch, ToolCall
from ..extensions.hooks import extend
from ..control.signals import RunStopped
from ..observability.timing import elapsed_ms, measure_attempt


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


def visible_context(context, names):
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
    context = visible_context(context, names)
    if policy is None:
        return ContextPlan(context, {})
    plan = policy.prepare(context, model=model, run_id=run_id)
    return ContextPlan(visible_context(plan.context, names), plan.report, getattr(plan, "revalidate", None))


def build_plan(model, state, specs, *, builder, policy, feedback, extensions, log):
    try:
        return prepare_context(
            builder, policy, state, specs, feedback=feedback, extensions=extensions, model=model,
            run_id=log.run_id, step=log.step, emit=log.emit,
        )
    except ContextOverflow as error:
        log.emit("context_rejected", step=log.step, budget=dict(error.report))
        raise RunStopped("context_limit") from error


def check_plan(plan, *, metered, model, tree, check, log):
    """Account for preparation before checking the request at the last boundary."""
    step = log.step
    context, context_info = plan.context, {}
    if metered:
        context_info["budget"] = dict(plan.report)
        summary = plan.report.get("summary_model")
        if summary:
            tree.settle_summary(summary)
    check()
    if context.messages or context.references:
        context_info.update(messages=len(context.messages), references=len(context.references))
    log.emit("context_built", model=model.name, step=step, entries=len(context.history), **context_info)
    started = perf_counter()
    check()
    if plan.revalidate is not None and not plan.revalidate():
        log.emit("context_revoked", step=step)
        raise RunStopped("context_revoked")
    return started


def invoke_model(model, context, forward):
    """Select the provider's transport only after runtime admission."""
    streaming = getattr(model, "decide_stream", None)
    if streaming is not None and getattr(model, "stream", False) is True:
        return streaming(context, forward)
    return model.decide(context)


def request_model(model, context, *, log, budget, check, forward, started):
    step = log.step
    with reserve("model", model.name) as ticket, measure_attempt() as transport:
        budget.charge_model()
        if log.durable:
            log.emit("model_dispatched", model=model.name, step=step)
        try:
            ticket.dispatch()
            decision = invoke_model(model, context, forward)
        except ModelFailure as error:
            budget.tree.settle(None, None)
            log.emit("model_failed", model=model.name, step=step, code=str(error), elapsed_ms=elapsed_ms(started), **transport)
            check()
            raise RunStopped("model_error") from error
        except BaseException as error:
            budget.tree.settle(None, None)
            log.emit("model_interrupted", model=model.name, step=step, **transport, code=type(error).__name__,
                      elapsed_ms=elapsed_ms(started))
            raise
        ticket.usage(decision.input_tokens, decision.output_tokens)
    budget.tree.settle(decision.input_tokens, decision.output_tokens)
    try:
        check()
    except RunStopped as stopped:
        log.emit("model_interrupted", model=model.name, step=step, **transport, code=str(stopped),
                  input_tokens=decision.input_tokens, output_tokens=decision.output_tokens,
                  cached_input_tokens=decision.cached_input_tokens,
                  elapsed_ms=elapsed_ms(started))
        raise
    return decision, transport


def model_action(raw, transport, *, model, log, started, extensions, allow_batches):
    """A hook can change the action, never the usage of the dispatched request."""
    step = log.step
    try:
        decision = extend(extensions, "after_model", raw, step, log.emit)
        action = decision.action
    except Exception as error:
        log.emit("model_interrupted", model=model.name, step=step, **transport, code=type(error).__name__,
                  input_tokens=raw.input_tokens, output_tokens=raw.output_tokens,
                  cached_input_tokens=raw.cached_input_tokens, elapsed_ms=elapsed_ms(started))
        raise
    usage = dict(model=model.name, step=step, input_tokens=raw.input_tokens,
                 output_tokens=raw.output_tokens, cached_input_tokens=raw.cached_input_tokens,
                 elapsed_ms=elapsed_ms(started), **transport)
    if isinstance(action, ToolBatch) and not allow_batches:
        # Keep the established error code. Each physical attempt has one outcome.
        log.emit("model_failed", code="batch_requires_tool_loop", **usage)
        raise RunStopped("model_error")
    if not isinstance(action, (ToolCall, ToolBatch, Reply)):
        log.emit("model_failed", code="invalid_action", **usage)
        raise RunStopped("model_error")
    log.emit("model_decided", action=type(action).__name__,
              tool=action.name if isinstance(action, ToolCall) else None, **usage)
    return action
