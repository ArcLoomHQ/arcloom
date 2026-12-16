"""Invoke a shared hook chain in its declared order."""


def extend(extensions, point, value, step, emit):
    for extension in extensions:
        handler = getattr(extension, point)
        if handler is not None:
            value = handler(value)
            emit("extension_applied", step=step, point=point, name=extension.name)
    return value
