import unittest
from dataclasses import replace

from arcloom import Profile, RunControl, Stage
from arcloom.contracts import Decision, ModelFailure, Reply, Task, Tool, ToolCall, ToolSpec


class Boundaries(unittest.TestCase):
    def setUp(self):
        self.task = Task("one", "demo")
        self.signal = RunControl()
        self.events = []
        self.calls = []
        self.tool = Tool(ToolSpec("save", "", ()), "1", self.write)

    def write(self, args, invocation):
        self.calls.append(invocation)
        return {"version": 1}

    def exercise(self, cancel_at):
        calls = []

        class Ask:
            name = "ask"

            def decide(model, context):
                calls.append(1)
                return Decision(ToolCall("save", {}))

        def observe(event):
            if event.kind == cancel_at:
                self.signal.cancel()
            self.events.append(event)

        result = Profile("demo", Ask(), (self.tool,)).build(observe).run(self.task, control=self.signal)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.steps, len(calls))
        self.assertEqual((result.tool_calls, len(self.calls)), (0, 0))

    def test_cancel_during_context_dispatch(self):
        self.exercise("context_built")

    def test_cancel_in_start_observer(self):
        self.exercise("tool_started")

    def test_settle_usage_before_dropping_cancelled_reply(self):
        class Stop:
            name = "stop"

            def decide(model, context):
                self.signal.cancel()
                return Decision(Reply("private"), 17, 3)

        result = Profile("demo", Stop()).build(self.events.append).run(self.task, control=self.signal)
        self.assertEqual((result.status, result.answer), ("cancelled", None))
        self.assertEqual(sum(e.details.get("input_tokens", 0) for e in self.events), 17)
        self.assertNotIn("private", repr(self.events))

    def test_cancellation_wins_a_transport_race(self):
        class Race:
            name = "race"

            def decide(model, context):
                self.signal.cancel()
                raise ModelFailure("request_timeout")

        result = Profile("demo", Race()).build(self.events.append).run(self.task, control=self.signal)
        self.assertEqual(result.status, "cancelled")
        self.assertTrue(any(e.details.get("code") == "request_timeout" for e in self.events))

    def test_replaced_component_must_not_resume(self):
        class Wait:
            name = "wait"

            def step(model, run, stage):
                return Stage("more", wait_for="go") if stage.name == "start" else Reply("ok")

        original = Profile("same", tools=(self.tool,), strategy=Wait())
        check = original.build().run(self.task).checkpoint
        changed = replace(original, tools=(replace(self.tool, version="2"),))
        with self.assertRaises(ValueError):
            changed.build().run(self.task, resume=check, event={"kind": "go"})
