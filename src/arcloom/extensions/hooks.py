"""Run extension handlers in order. A before-tool refusal ends rewriting."""

from ..contracts import Failure


def handlers(extensions, point):
    for extension in extensions:
        handler = getattr(extension, point)
        if handler is not None:
            yield extension.name, handler


def extend(extensions, point, value, step, emit):
    """Transform a model input, model decision or tool observation."""
    for name, handler in handlers(extensions, point):
        value = handler(value)
        emit("extension_applied", step=step, point=point, name=name)
    return value


def prepare_tool(extensions, call, step, emit):
    """Return the last proposed call if a later handler rejects it."""
    for name, handler in handlers(extensions, "before_tool"):
        outcome = handler(call)
        if isinstance(outcome, Failure):
            return call, outcome
        call = outcome
        emit("extension_applied", step=step, point="before_tool", name=name)
    return call, None
