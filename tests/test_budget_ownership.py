import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from arcloom import Profile, Stage, TreeLimits
from arcloom.contracts import ContextPlan, Decision, Reply, Task
from arcloom.control import TreeBudget


TASK = Task("test", "go")


class Model:
    name = "echo"

    def decide(self, context):
        return Decision(Reply("ok"), 4, 5)


class Summary:
    name = "summary"

    def __init__(self, missing=0):
        self.missing = missing

    def prepare(self, context, *, model, run_id):
        return ContextPlan(context, {"summary_model": {
            "input_tokens": 2, "output_tokens": 3, "missing_usage": self.missing,
        }})


class BudgetTests(unittest.TestCase):
    def test_auxiliary_usage_counts_once_and_missing_is_a_count(self):
        for unknown, status, tokens in [(0, "completed", 14), (2, "tree_token_limit", 5)]:
            host = Profile("app", Model(), context_policy=Summary(unknown), tree_limits=TreeLimits(tokens=20))
            result = host.build().run(TASK)
            self.assertEqual((result.status, result.tree_tokens, result.missing_usage), (status, tokens, unknown))

    def test_invalid_aggregate_cannot_credit_the_tree(self):
        host = Profile("app", Model(), context_policy=Summary(-1)).build()
        with self.assertRaisesRegex(ValueError, "usage"):
            host.run(TASK)

    def test_observer_does_not_hold_the_shared_budget_lock(self):
        ledger = TreeBudget(TreeLimits(), None)

        def trace(event):
            if event.kind == "run_started":
                def available():
                    if not ledger.lock.acquire(timeout=1):
                        return False
                    ledger.lock.release()
                    return True
                self.assertTrue(pool.submit(available).result(timeout=3))

        with ThreadPoolExecutor(max_workers=1) as pool:
            with patch("arcloom.execution.run.TreeBudget", return_value=ledger):
                Profile("app", Model()).build(trace).run(TASK)

    def test_usage_projections_agree_across_resume(self):
        class Driver:
            name = "wait"

            def step(self, run, stage):
                if stage.name == "start":
                    run.decide()
                    return Stage("done", wait_for="continue")
                return Reply("ok")

        events = []
        host = Profile("app", Model(), strategy=Driver(), context_policy=Summary()).build(events.append)
        point = host.run(TASK, on_checkpoint=lambda saved: None).checkpoint
        usage = events[-1].details["usage"]
        self.assertEqual(usage, {name: getattr(point, name) for name in usage})
        result = host.run(TASK, resume=point, event={"kind": "continue"}, on_checkpoint=lambda saved: None)
        self.assertEqual((result.steps, result.strategy_steps, result.tree_tokens), (1, 2, 14))
        for name, count in events[-1].details["usage"].items():
            if name != "tool_actions":
                self.assertEqual(count, getattr(result, name))
