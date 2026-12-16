"""Execution policy values. No business logic or external dependencies."""

from __future__ import annotations

import math
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from threading import RLock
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
    tokens: Optional[int] = None
    max_depth: int = 1

    def __post_init__(self):
        if any(type(n) is not int or n <= 0 for n in (self.steps, self.tool_calls, self.max_depth)):
            raise ValueError("Expected positive integer tree limits")
        if self.tokens is not None and (type(self.tokens) is not int or self.tokens < 1):
            raise ValueError("Expected positive integer tree limits")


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


class TreeBudget:
    """A synchronous run tree owns a single ledger, including retries and restored work."""

    def __init__(self, limits, resume):
        self.lock = RLock()
        self.limits = limits
        self.tokens = resume.tree_tokens if resume else 0
        self.unknown = resume.missing_usage if resume else 0
        self.steps = max(resume.steps, resume.tree_steps) if resume else 0
        self.tool_calls = max(resume.tool_calls, resume.tree_tool_calls) if resume else 0
        if limits and (self.steps > limits.steps or self.tool_calls > limits.tool_calls):
            raise ValueError("Checkpoint exceeds tree budget")

    def check_model(self):
        with self.lock:
            if self.limits and self.limits.tokens and (self.tokens >= self.limits.tokens or self.unknown):
                raise RunStopped("tree_token_limit")
            if self.limits and self.steps >= self.limits.steps:
                raise RunStopped("tree_step_limit")

    def charge_model(self):
        with self.lock:
            self.check_model()
            self.steps += 1

    def settle(self, *usage):
        with self.lock:
            known = [n for n in usage if type(n) is int and n >= 0]
            self.tokens += sum(known)
            self.unknown += int(len(known) != len(usage))

    def settle_summary(self, report):
        """Aggregate summaries can represent more than one unmetered request."""
        counts = (report["input_tokens"], report["output_tokens"], report["missing_usage"])
        if any(type(n) is not int or n < 0 for n in counts):
            raise ValueError("Expected nonnegative summary usage")
        with self.lock:
            self.tokens += counts[0] + counts[1]
            self.unknown += counts[2]

    def snapshot(self):
        with self.lock:
            return dict(tree_steps=self.steps, tree_tool_calls=self.tool_calls,
                        tree_tokens=self.tokens, missing_usage=self.unknown)

    def check_tool(self):
        with self.lock:
            if self.limits and self.tool_calls >= self.limits.tool_calls:
                raise RunStopped("tree_tool_limit")

    def charge_tool(self):
        with self.lock:
            self.check_tool()
            self.tool_calls += 1
