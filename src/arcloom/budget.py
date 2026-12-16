"""Local counters for a single run. The tree and the billing window have separate owners."""

from .control import RunStopped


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
