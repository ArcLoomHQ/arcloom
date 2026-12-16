"""Request identity and event delivery shared by model and tool attempts."""

import math
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter
from typing import Callable


@dataclass(frozen=True)
class AttemptLog:
    run_id: str
    step: int
    emit: Callable
    durable: bool


def elapsed_ms(started: float) -> float:
    return round((perf_counter() - started) * 1000, 3)


_transport = ContextVar("arcloom_transport", default=None)


@contextmanager
def measure_attempt():
    """Collect an adapter's numeric phases for this model attempt only."""
    data = {}
    token = _transport.set(data)
    try:
        yield data
    finally:
        _transport.reset(token)


def record_transport(request_id, *, connect_ms=None, first_byte_ms=None, transfer_ms=None):
    """Record an opaque outgoing request identifier and nonnegative client durations."""
    data = _transport.get()
    if data is None:
        return
    if not isinstance(request_id, str) or len(request_id) != 32 or any(
            c not in "0123456789abcdef" for c in request_id):
        raise ValueError("Expected a generated request identifier")
    data["request_id"] = request_id
    for key, value in (("connect_ms", connect_ms), ("first_byte_ms", first_byte_ms),
                       ("transfer_ms", transfer_ms)):
        if value is not None:
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("Invalid phase duration")
            data[key] = round(value, 3)
