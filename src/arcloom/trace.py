"""Structured events for inspecting one run without a logging service."""

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class TraceEvent:
    run_id: str
    task_id: str
    sequence: int
    timestamp: str
    kind: str
    details: Mapping[str, object]
