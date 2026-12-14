"""Optional, process-local admission accounting for a host-defined billing window."""

from contextlib import contextmanager
from dataclasses import dataclass, field
import math
from threading import RLock
from time import monotonic
from typing import Optional

from .control import current_control, RunStopped


def _amount(value):
    return type(value) is int and value >= 0


@dataclass(frozen=True)
class Limit:
    """Total tokens, integer cost units, simultaneous requests and elapsed seconds."""

    tokens: int
    cost: int
    parallel: int
    seconds: Optional[float] = None

    def __post_init__(self):
        if not all(map(_amount, (self.tokens, self.cost, self.parallel))) or not self.parallel:
            raise ValueError("Expected nonnegative balances and positive concurrency")
        if self.seconds is not None and (type(self.seconds) not in (int, float)
                                         or not math.isfinite(self.seconds) or self.seconds <= 0):
            raise ValueError("Expected positive seconds")


@dataclass(frozen=True)
class Rate:
    """Reserve a certified token ceiling plus a fixed per-dispatch cost."""

    tokens: int = 0
    per_token: int = 0
    fixed: int = 0

    def __post_init__(self):
        if not all(map(_amount, (self.tokens, self.per_token, self.fixed))):
            raise ValueError("Expected nonnegative integer rates")

    def cost(self, tokens):
        return self.fixed + tokens * self.per_token


@dataclass
class _Balance:
    cap: Limit
    start: float = field(default_factory=monotonic)
    tokens: int = 0
    cost: int = 0
    active: int = 0
    blocked: bool = False
    services: dict = field(default_factory=dict)


class Ledger:
    """One instance per billing window. Never construct a new ledger on each request."""

    def __init__(self, *, tenant, user, run, rates):
        self.limits = (tenant, user, run)
        self.rates = dict(rates)
        if not all(isinstance(item, Limit) for item in self.limits):
            raise TypeError("Expected three Limits")
        if not all(isinstance(rate, Rate) for rate in self.rates.values()):
            raise TypeError("Expected Rate per (kind, name)")
        self._balances = {}
        self._lock = RLock()

    def account(self, tenant, user, run):
        """Bind trusted identifiers. Reusing the same path retains prior spending."""
        key = (tenant, user, run)
        if not all(isinstance(part, str) and part.strip() for part in key):
            raise ValueError("Expected stable scope identifiers")
        with self._lock:
            path = tuple(self._balances.setdefault(key[:i], _Balance(cap))
                         for i, cap in enumerate(self.limits, 1))
            return Account(self, path)


class _Ticket:
    sent = False
    tokens = None

    def dispatch(self):
        self.sent = True

    def usage(self, *counts):
        if counts and all(map(_amount, counts)):
            self.tokens = sum(counts)


class Account:
    def __init__(self, ledger, path):
        self._ledger, self._path = ledger, path
        self.deadline = min((b.start + b.cap.seconds for b in path if b.cap.seconds is not None),
                            default=None)

    def report(self, scope="run"):
        """Return a copy. Top-level totals include outstanding and unknown reservations."""
        with self._ledger._lock:
            balance = self._path[("tenant", "user", "run").index(scope)]
            return dict(tokens=balance.tokens, cost=balance.cost, active=balance.active,
                        blocked=balance.blocked,
                        services={k: dict(v) for k, v in balance.services.items()})

    @contextmanager
    def reserve(self, kind, name):
        """Refund an unsent request. Missing usage consumes the full reservation."""
        key = (kind, name)
        rate = self._ledger.rates.get(key)
        if rate is None:
            raise RunStopped("unpriced_service")
        estimate = rate.cost(rate.tokens)
        ticket = _Ticket()
        with self._ledger._lock:
            if self.deadline is not None and monotonic() >= self.deadline:
                raise RunStopped("timeout")
            for b in self._path:
                if b.blocked:
                    raise RunStopped("quota_overrun_limit")
                if b.active >= b.cap.parallel:
                    raise RunStopped("concurrency_limit")
                if b.tokens + rate.tokens > b.cap.tokens:
                    raise RunStopped("quota_token_limit")
                if b.cost + estimate > b.cap.cost:
                    raise RunStopped("quota_cost_limit")
            for b in self._path:
                b.active += 1
                b.tokens += rate.tokens
                b.cost += estimate
        try:
            yield ticket
        finally:
            known = ticket.tokens is not None or (not rate.tokens and kind not in ("model", "summary"))
            actual = ticket.tokens if ticket.tokens is not None else rate.tokens
            with self._ledger._lock:
                for b in self._path:
                    b.active -= 1
                    b.tokens -= rate.tokens
                    b.cost -= estimate
                    if ticket.sent:
                        # Never truncate a provider overrun to preserve a fictitious limit.
                        b.blocked |= actual > rate.tokens
                        b.tokens += actual
                        b.cost += rate.cost(actual)
                        row = b.services.setdefault(key, dict(calls=0, tokens=0, cost=0, unknown=0))
                        row["calls"] += 1
                        row["tokens"] += actual
                        row["cost"] += rate.cost(actual)
                        row["unknown"] += int(not known)


@contextmanager
def reserve(kind, name):
    """Use in a connector around a separately billed operation inside an active run."""
    signal = current_control()
    if signal is None or signal.account is None:
        yield _Ticket()
    else:
        signal.check()
        with signal.account.reserve(kind, name) as ticket:
            yield ticket
