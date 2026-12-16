"""Limits and counters for a run and its synchronous descendants."""

from dataclasses import dataclass
from threading import RLock
from typing import Optional

from .. import keep_wire_names
from .signals import RunStopped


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


class RunBudget:
    def __init__(self, limits, tree, resume):
        self.limits = limits
        self.tree = tree
        self.steps = resume.steps if resume else 0
        self.tool_calls = resume.tool_calls if resume else 0
        self.tool_actions = resume.tool_actions if resume else 0
        self.strategy_steps = resume.strategy_steps if resume else 0

    def charge_strategy(self):
        if self.strategy_steps >= self.limits.strategy_steps:
            raise RunStopped("strategy_step_limit")
        self.strategy_steps += 1
        return self.strategy_steps

    def next_model_step(self):
        if self.steps >= self.limits.steps:
            raise RunStopped("step_limit")
        self.tree.check_model()
        return self.steps + 1

    def charge_model(self):
        self.tree.charge_model()
        self.steps += 1

    def charge_action(self):
        if self.tool_actions >= self.limits.tool_actions:
            raise RunStopped("tool_limit")
        self.tool_actions += 1

    def record_tool(self):
        self.tool_calls += 1

    def snapshot(self):
        return dict(steps=self.steps, tool_calls=self.tool_calls, tool_actions=self.tool_actions,
                    strategy_steps=self.strategy_steps, **self.tree.snapshot())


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


keep_wire_names("budget", TreeLimits)
