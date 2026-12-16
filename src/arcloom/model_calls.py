"""One physical model request. Settle provider usage before exposing the decision."""

from .contracts import ModelFailure
from .control import RunStopped, measure_attempt
from .shared.admission import reserve
from .shared.attempts import elapsed_ms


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
