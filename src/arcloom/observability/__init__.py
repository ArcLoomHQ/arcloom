"""Record ordered events and transport durations without loading the host."""

from typing import TYPE_CHECKING

from .. import resolve_export

if TYPE_CHECKING:
    from .trace import AttemptLog, TraceEvent, RunTrace
    from .timing import elapsed_ms, measure_attempt, record_transport


EXPORTS = {
    "AttemptLog": "observability.trace",
    "TraceEvent": "observability.trace",
    "RunTrace": "observability.trace",
    "elapsed_ms": "observability.timing",
    "measure_attempt": "observability.timing",
    "record_transport": "observability.timing",
}
__all__ = list(EXPORTS)


def __getattr__(name):
    return resolve_export(globals(), EXPORTS, name)


def __dir__():
    return sorted(set(globals()) | set(__all__))
