"""Execution policy values. No business logic or external dependencies."""

from __future__ import annotations

import math
from dataclasses import dataclass
from threading import Event
from time import monotonic
from typing import Callable, Optional


@dataclass(frozen=True)
class ToolAccess:
    """None inherits all tools, an empty allow list hides all, deny takes precedence."""

    allow: Optional[tuple[str, ...]] = None
    deny: tuple[str, ...] = ()

    def __post_init__(self):
        for field in ("allow", "deny"):
            names = getattr(self, field)
            if field == "allow" and names is None:
                continue
            if not isinstance(names, (tuple, list)) or not all(
                isinstance(name, str) and name.strip() for name in names
            ) or len(set(names)) != len(names):
                raise ValueError("Expected unique tool names")
            object.__setattr__(self, field, tuple(sorted(names)))

    def permits(self, name):
        return name not in self.deny and (self.allow is None or name in self.allow)

    def visible(self, specs):
        return tuple(spec for spec in specs if self.permits(spec.name))


@dataclass(frozen=True)
class TreeLimits:
    """Independent ceilings for model requests and actual tool attempts in a run tree."""

    steps: int = 10
    tool_calls: int = 10

    def __post_init__(self):
        if any(type(n) is not int or n <= 0 for n in (self.steps, self.tool_calls)):
            raise ValueError("Expected positive integer tree limits")


class RunStopped(Exception):
    """Expected end condition at a runtime boundary."""


class RunControl:
    """One cancellation signal and deadline shared by a request and its children."""

    def __init__(self, timeout=None, on_delta=None):
        if timeout is not None and (type(timeout) not in (int, float)
                                    or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("Timeout must be positive and finite")
        self._cancelled = Event()
        self.deadline = None if timeout is None else monotonic() + timeout
        self.on_delta = on_delta

    def cancel(self):
        self._cancelled.set()

    def check(self):
        if self._cancelled.is_set():
            raise RunStopped("cancelled")
        if self.deadline is not None and monotonic() >= self.deadline:
            raise RunStopped("timeout")

    def delta(self, text):
        self.check()
        if self.on_delta is not None:
            self.on_delta(text)
        self.check()


@dataclass(frozen=True)
class Delegation:
    """Tool implementation bound by Run. The projector controls data returned to the parent."""

    profile: object
    task: Callable
    project: Callable

    def __call__(self, arguments, invocation):
        raise RuntimeError("Delegation requires an active Run")


class TreeBudget:
    """A synchronous run tree owns a single ledger, including retries and restored work."""

    def __init__(self, limits, resume):
        self.limits = limits
        self.steps = max(resume.steps, resume.tree_steps) if resume else 0
        self.tool_calls = max(resume.tool_calls, resume.tree_tool_calls) if resume else 0
        if limits and (self.steps > limits.steps or self.tool_calls > limits.tool_calls):
            raise ValueError("Checkpoint exceeds tree budget")

    def check_model(self):
        if self.limits and self.steps >= self.limits.steps:
            raise RunStopped("tree_step_limit")

    def charge_tool(self):
        if self.limits and self.tool_calls >= self.limits.tool_calls:
            raise RunStopped("tree_tool_limit")
        self.tool_calls += 1
