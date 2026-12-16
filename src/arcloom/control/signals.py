"""Bind one root signal for the dynamic extent of each run and adapter call."""

from contextlib import contextmanager
from contextvars import ContextVar


class RunStopped(Exception):
    """Expected end condition at a runtime boundary."""


_active_control = ContextVar("arcloom_control", default=None)


@contextmanager
def activate(signal):
    token = _active_control.set(signal)
    try:
        yield
    finally:
        _active_control.reset(token)


def current_control():
    """Control for the active run. Outside a run return None."""
    return _active_control.get()
