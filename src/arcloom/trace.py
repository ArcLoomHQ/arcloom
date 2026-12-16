"""Structured events for inspecting one run without a logging service."""

from dataclasses import dataclass
from datetime import datetime, timezone
from threading import RLock
from typing import Mapping


@dataclass(frozen=True)
class TraceEvent:
    run_id: str
    task_id: str
    sequence: int
    timestamp: str
    kind: str
    details: Mapping[str, object]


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
