"""Request identity and event delivery shared by model and tool attempts."""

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
