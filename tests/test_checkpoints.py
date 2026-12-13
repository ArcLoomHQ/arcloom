import unittest
from dataclasses import replace

from arcloom import Profile, Stage
from arcloom.contracts import Decision, Limits, Reply, Task, Tool, ToolCall, ToolSpec


class Track:
    name = "track@1"

    def step(self, session, stage):
        if stage.name == "start":
            session.call_tool(ToolCall("lookup", {}))
            return Stage("notify", {"id": 42}, wait_for="delivered")
        return Reply(f"{stage.data['id']}:{session.event['message']}")


class CheckpointTests(unittest.TestCase):
    def test_custom_loop_uses_one_entry_checkpoint(self):
        class Direct:
            name = "direct@1"

            def run(self, session):
                return Reply(session.task.request)

        host = Profile("custom", loop=Direct()).build()
        saved = []
        host.run(self.task, on_checkpoint=saved.append)
        self.assertEqual(len(saved), 1)
        self.assertEqual(host.run(self.task, resume=saved[0]).answer, self.task.request)
        with self.assertRaises(ValueError):
            host.run(self.task, resume=replace(saved[0], stage=Stage("other")))

    def setUp(self):
        self.task = Task("key", "request")
        self.calls = []
        self.event = {"kind": "delivered", "message": "received"}

        def lookup(args, invocation):
            self.calls.append(invocation)
            return {"ok": True}

        tool = Tool(ToolSpec("lookup", "", ()), "1", lookup)
        self.profile = Profile("test", tools=(tool,), strategy=Track())

    def test_wake_preserves_evidence_and_usage_and_links_two_runs(self):
        saved = []
        waiting = self.profile.build().run(self.task, on_checkpoint=saved.append)
        self.assertEqual(waiting.status, "waiting")
        self.assertEqual(saved[-1], waiting.checkpoint)
        self.assertEqual(saved[-1].stage.wait_for, "delivered")
        events = []
        result = self.profile.build(events.append).run(self.task, resume=saved[-1], event=self.event)
        self.assertEqual(result.answer, "42:received")
        self.assertNotEqual(result.run_id, waiting.run_id)
        self.assertEqual((result.strategy_steps, result.tool_calls), (2, 1))
        self.assertEqual(result.state, waiting.state)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(events[1].kind, "run_resumed")
        self.assertEqual(events[1].details["previous_run_id"], waiting.run_id)

    def test_cannot_reset_budgets_or_resume_the_wrong_workflow(self):
        host = replace(self.profile, limits=Limits(strategy_steps=1)).build()
        saved = host.run(self.task).checkpoint
        for task, event in [(Task("other", "request"), self.event), (self.task, {"kind": "wrong"})]:
            with self.assertRaises(ValueError):
                host.run(task, resume=saved, event=event)
        with self.assertRaises(ValueError):
            self.profile.build().run(self.task, resume=saved, event=self.event)
        with self.assertRaises(ValueError):
            host.run(self.task, resume=replace(saved, strategy="other"), event=self.event)
        result = host.run(self.task, resume=saved, event=self.event)
        self.assertEqual(result.status, "strategy_step_limit")
        self.assertEqual(len(self.calls), 1)

    def test_tool_loop_recovers_from_a_stop_between_decisions(self):
        class LookupModel:
            name = "lookup"

            def decide(self, context):
                if context.history:
                    return Decision(Reply("ok"))
                return Decision(ToolCall("lookup", {}))

        checkpoints = []

        def stop(point):
            checkpoints.append(point)
            if point.stage.name == "observe":
                raise RuntimeError("stopped")

        host = replace(self.profile, model=LookupModel(), strategy=None).build()
        with self.assertRaisesRegex(RuntimeError, "stopped"):
            host.run(self.task, on_checkpoint=stop)
        result = host.run(self.task, resume=checkpoints[-1])
        self.assertEqual((result.answer, result.steps, result.tool_calls), ("ok", 2, 1))
        self.assertEqual(len(self.calls), 1)

    def test_confirmed_tool_result_does_not_charge_twice(self):
        host = self.profile.build()
        points = []
        host.run(self.task, on_checkpoint=points.append)
        interrupted = replace(points[0], tool_actions=1, tool_calls=1)
        result = host.run(self.task, resume=interrupted, recover_tool=lambda tool, args: {"ok": True})
        self.assertEqual((result.tool_calls, result.checkpoint.tool_actions), (1, 1))
        self.assertEqual(len(result.state.history), 1)
        self.assertEqual(len(self.calls), 1)
