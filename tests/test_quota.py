from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from arcloom import Profile, RunControl, ToolAccess, TreeLimits
from arcloom.contracts import Decision, ModelFailure, Reply, Task, Tool, ToolCall, ToolSpec
from arcloom.control import RunStopped
from arcloom.quota import Ledger, Limit, Rate, reserve


class Model:
    name = "m"

    def decide(self, context):
        return Decision(Reply("ok"), 2, 1)


def ledger(tenant=Limit(30, 90, 4), user=Limit(20, 60, 3), run=Limit(15, 30, 2)):
    return Ledger(tenant=tenant, user=user, run=run, rates={
        ("model", "m"): Rate(10, 2), ("tool", "lookup"): Rate(fixed=3),
        ("embedding", "v"): Rate(fixed=1)})


def execute(account, model=None, **options):
    events = []
    profile = Profile("reader", model or Model())
    result = profile.build(events.append).run(Task("t", "go"), control=RunControl(account=account, **options))
    return result, events[-1].details


class Quotas(TestCase):
    def test_tenant_is_atomic_and_other_tenants_continue(self):
        pool = ledger(tenant=Limit(10, 20, 1))
        started, release = Event(), Event()

        class Blocking(Model):
            def decide(self, context):
                started.set()
                if not release.wait(5):
                    raise AssertionError("blocked")
                return super().decide(context)

        with ThreadPoolExecutor(1) as executor:
            first = executor.submit(execute, pool.account("a", "u", "x"), Blocking())
            try:
                self.assertTrue(started.wait(2))
                denied, _ = execute(pool.account("a", "v", "y"))
                self.assertEqual((denied.status, denied.steps), ("concurrency_limit", 0))
                self.assertEqual(execute(pool.account("b", "u", "z"))[0].status, "completed")
            finally:
                release.set()
            self.assertEqual(first.result()[1]["quota"]["cost"], 6)
        self.assertEqual(execute(pool.account("a", "u", "other"))[0].status, "quota_token_limit")

    def test_user_limit_across_runs_and_deadline(self):
        pool = ledger(user=Limit(20, 24, 3))
        self.assertEqual(execute(pool.account("a", "u", "1"))[0].status, "completed")
        self.assertEqual(execute(pool.account("a", "u", "2"))[0].status, "quota_cost_limit")
        self.assertEqual(execute(pool.account("a", "v", "1"))[0].status, "completed")
        account = ledger(run=Limit(10, 20, 1, 5)).account("a", "u", "r")
        with patch("arcloom.control.control.monotonic", return_value=account.deadline + 1):
            self.assertEqual(execute(account)[0].status, "timeout")

    def test_missing_and_excess_usage(self):
        class Broken(Model):
            def decide(self, context):
                raise ModelFailure("disconnected")

        class Over(Model):
            def decide(self, context):
                return Decision(Reply("ok"), 12, 3)

        user = ledger().account("a", "u", "t")
        self.assertEqual(execute(user, Broken())[0].status, "model_error")
        row = user.report()["services"]["model", "m"]
        self.assertEqual(row, dict(calls=1, unknown=1, tokens=10, cost=20))
        user = ledger().account("a", "u", "t")
        self.assertEqual(execute(user, Over())[1]["quota"]["tokens"], 15)
        self.assertEqual(execute(user)[0].status, "quota_overrun_limit")

    def test_refund_before_dispatch_and_missing_rate(self):
        user = ledger().account("a", "u", "t")
        with user.reserve("model", "m"):
            self.assertEqual(user.report()["active"], 1)
        self.assertEqual(user.report()["cost"], 0)
        with self.assertRaisesRegex(RunStopped, "unpriced_service"):
            with user.reserve("tool", "unknown"):
                self.fail()
        self.assertEqual(user.report()["services"], {})

    def test_tree_shares_account_and_approval_refusal_is_free(self):
        account = ledger().account("a", "u", "t")
        tool = Tool(ToolSpec("lookup", "", ()), "1", lambda a, i: {"ok": True})
        child = Profile("child", Model(), access=ToolAccess(allow=()))

        class Parent:
            name = "parent"

            def step(self, run, stage):
                run.delegate(child, Task("child", "go"))
                run.call_tool(ToolCall("lookup", {}))
                with reserve("embedding", "v") as request:
                    request.dispatch()
                return run.decide()

        profile = Profile("parent", Model(), (tool,), strategy=Parent(), tree_limits=TreeLimits())
        result = profile.build().run(Task("root", "go"), control=RunControl(
            account=account, admit=lambda call: False))
        report = account.report()
        self.assertEqual((result.tree_steps, result.tree_tool_calls), (2, 0))
        self.assertEqual((report["active"], report["tokens"], report["cost"]), (0, 6, 13))
        self.assertNotIn(("tool", "lookup"), report["services"])
        self.assertEqual(report["services"]["model", "m"]["calls"], 2)
