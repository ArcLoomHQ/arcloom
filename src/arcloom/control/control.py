"""Run control, access checks and compatible imports for existing adapters."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass
from threading import Event, RLock
from time import monotonic
from typing import Callable, Optional

# Existing connectors import these names from arcloom.control.
from .. import keep_wire_names
from .budget import TreeBudget, TreeLimits
from .signals import RunStopped, activate, current_control
from ..observability.timing import measure_attempt, record_transport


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


@dataclass
class CallPolicy:
    """Live authorization and the separate, consumable first-attempt approval."""

    authorize: Optional[Callable] = None
    select_tools: Optional[Callable] = None
    admit: Optional[Callable] = None

    def permits(self, kind, value):
        return self.authorize is None or self.authorize(kind, value)

    def permits_tool(self, call):
        return self.authorize is None or self.authorize("tool", deepcopy(call))

    def rejection(self, call, attempt):
        if not self.permits_tool(call):
            return "tool_forbidden"
        if attempt == 1 and self.admit is not None and not self.admit(deepcopy(call)):
            return "approval_required"
        return None


@dataclass
class StreamOutput:
    on_delta: Optional[Callable] = None
    on_frame: Optional[Callable] = None

    def send(self, text, origin):
        if self.on_frame is not None:
            self.on_frame({**(origin or {}), "text": text})
        if self.on_delta is not None:
            self.on_delta(text)


class RunControl:
    """One cancellation signal and deadline shared by a request and its children."""

    def __init__(self, timeout=None, on_delta=None, *, poll=None, authorize=None, select_tools=None, admit=None, on_frame=None, account=None, queue_ms=None):
        if timeout is not None and (type(timeout) not in (int, float)
                                    or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("Timeout must be positive and finite")
        self._cancelled = Event()
        self.deadline = None if timeout is None else monotonic() + timeout
        if queue_ms is not None and (type(queue_ms) not in (int, float) or not math.isfinite(queue_ms)
                                     or queue_ms < 0):
            raise ValueError("Expected nonnegative queue wait in milliseconds")
        self.queue_ms = queue_ms
        self.account = account
        if account is not None and account.deadline is not None:
            self.deadline = min(self.deadline or account.deadline, account.deadline)
        self.output = StreamOutput(on_delta, on_frame)
        self.policy = CallPolicy(authorize, select_tools, admit)
        self.poll = poll
        self._lock = RLock()
        self._pause = Event()
        self.stopped = Event()
        self.reason = self.source = self.requested_at = None
        self.outcome = None
        self._owner = None

    # Source-compatible access for existing connectors and live callback replacement.
    @property
    def authorize(self):
        return self.policy.authorize

    @authorize.setter
    def authorize(self, value):
        self.policy.authorize = value

    @property
    def admit(self):
        return self.policy.admit

    @admit.setter
    def admit(self, value):
        self.policy.admit = value

    @property
    def select_tools(self):
        return self.policy.select_tools

    @select_tools.setter
    def select_tools(self, value):
        self.policy.select_tools = value

    @property
    def on_delta(self):
        return self.output.on_delta

    @on_delta.setter
    def on_delta(self, value):
        self.output.on_delta = value

    @property
    def on_frame(self):
        return self.output.on_frame

    @on_frame.setter
    def on_frame(self, value):
        self.output.on_frame = value

    def claim_root(self):
        """Claim this signal before entering setup. A delegated child never claims it."""
        with self._lock:
            if self.stopped.is_set():
                raise ValueError("A completed control cannot be reused")
            if self._owner is not None:
                raise ValueError("An active control already belongs to a root run")
            self._owner = object()
            return self._owner

    def cancel(self, reason="requested", *, source="user"):
        """First request wins. Terminal acknowledgement follows cleanup."""
        if not all(isinstance(s, str) and s.isascii() and s.replace("_", "").isalnum()
                   and len(s) <= 48 for s in (reason, source)):
            raise ValueError("Use short, non-sensitive reason codes")
        with self._lock:
            if self.stopped.is_set() or self._cancelled.is_set():
                return False
            self.reason, self.source = reason, source
            self.requested_at = monotonic()
            self._cancelled.set()
            return True

    def pause(self):
        """Pause at the next resumable strategy boundary, not mid-write."""
        self._pause.set()

    @property
    def pausing(self):
        return self._pause.is_set()

    def remaining(self, limit=None):
        if self.deadline is None:
            return limit
        left = max(0.0, self.deadline - monotonic())
        return left if limit is None else min(left, limit)

    def wait(self, seconds):
        self.check()
        self._cancelled.wait(self.remaining(seconds))
        self.check()

    def check(self):
        if self.poll is not None and not self._cancelled.is_set():
            command = self.poll()
            if command == "cancel":
                self.cancel(source="supervisor")
            elif command == "pause":
                self.pause()
        if self._cancelled.is_set():
            raise RunStopped("cancelled")
        if self.deadline is not None and monotonic() >= self.deadline:
            raise RunStopped("timeout")

    def acknowledge(self, status, *, owner=None):
        with self._lock:
            if self._owner is not owner or self.stopped.is_set():
                raise ValueError("Only the active root can acknowledge completion")
            self.outcome = status
            self.stopped.set()

    def delta(self, text, *, origin=None):
        self.check()
        self.output.send(text, origin)
        self.check()


@dataclass(frozen=True)
class Delegation:
    """Tool implementation bound by Run. The projector controls data returned to the parent."""

    profile: object
    task: Callable
    project: Callable

    def __call__(self, arguments, invocation):
        raise RuntimeError("Delegation requires an active Run")


keep_wire_names("control", ToolAccess, CallPolicy, StreamOutput, Delegation)
