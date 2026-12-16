"""Structured events for inspecting one run without a logging service."""

from dataclasses import dataclass
from datetime import datetime, timezone
from threading import RLock
from typing import Callable, Mapping

from .. import keep_wire_names


@dataclass(frozen=True)
class TraceEvent:
    run_id: str
    task_id: str
    sequence: int
    timestamp: str
    kind: str
    details: Mapping[str, object]


@dataclass(frozen=True)
class AttemptLog:
    """Bind an event sender to an identified model or tool attempt."""

    run_id: str
    step: int
    emit: Callable
    durable: bool


class RunTrace:
    """Order callbacks per tree without lending the observer a budget lock."""

    def __init__(self, sink, run_id, usage, parent=None):
        self.sink = sink
        self.run_id = run_id
        self.sequence = 0
        self.usage = parent.usage if parent is not None else usage
        self.lock = parent.lock if parent is not None else RLock()

    def emit(self, kind, task_id, path, details):
        if self.sink is None:
            return
        with self.lock:
            if self.usage is not None:
                details["usage"] = self.usage()
            if path or kind == "strategy_step":
                details["path"] = list(path)
            self.sequence += 1
            self.sink(TraceEvent(self.run_id, task_id, self.sequence,
                                 datetime.now(timezone.utc).isoformat(), kind, details))


def stop_fields(control, status, root):
    """Describe the cause separately from the stage at which control was returned."""
    source = control.source
    if status == "timeout":
        source = "deadline"
    elif status.endswith("_limit"):
        source = "budget"
    info = dict(stop_reason=control.reason or (status if source else None),
                stop_source=source, stop_requested_at=control.requested_at)
    if root and control.account:
        info["quota"] = {key: value for key, value in control.account.report().items() if key != "services"}
    return info


keep_wire_names("trace", TraceEvent, AttemptLog)
