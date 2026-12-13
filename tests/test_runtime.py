import unittest

from arcloom import Harness
from arcloom.contracts import Decision, Limits, Reply, Task, Tool, ToolCall, ToolSpec
from arcloom.loops import ToolLoop


class EchoModel:
    name = "echo"

    def decide(self, context):
        if not context.history:
            return Decision(ToolCall("echo", {}))
        return Decision(Reply(context.history[-1].result["value"]))


class RunTests(unittest.TestCase):
    def setUp(self):
        self.task = Task("sample", "Echo")
        self.tool = Tool(ToolSpec("echo", "Echo", ()), "1", lambda args, invocation: {"value": "ok"})

    def test_new_run_starts_with_fresh_history(self):
        harness = Harness(EchoModel(), (self.tool,))
        first = harness.run(self.task)
        second = harness.run(self.task)
        self.assertNotEqual(first.run_id, second.run_id)
        for result in (first, second):
            self.assertEqual((result.status, result.steps, result.tool_calls), ("completed", 2, 1))
            self.assertEqual(result.answer, "ok")
            self.assertEqual(len(result.state.history), 1)

    def test_step_limit_preserves_observation(self):
        result = Harness(EchoModel(), (self.tool,), limits=Limits(steps=1)).run(self.task)
        self.assertEqual(result.status, "step_limit")
        self.assertIsNone(result.answer)
        self.assertEqual(result.state.history[0].result["value"], "ok")

    def test_tool_loop_can_be_scheduled_incrementally(self):
        direct = Harness(EchoModel(), (self.tool,)).run(self.task)
        scheduled = Harness(EchoModel(), (self.tool,), strategy=ToolLoop()).run(self.task)
        self.assertEqual((direct.strategy_steps, scheduled.strategy_steps), (0, 2))
        self.assertEqual(scheduled.state, direct.state)
        self.assertEqual((scheduled.answer, scheduled.steps, scheduled.tool_calls), ("ok", 2, 1))

    def test_trace_accounts_for_one_tool_execution(self):
        events = []
        result = Harness(EchoModel(), (self.tool,), trace=events.append).run(self.task)
        self.assertEqual({event.run_id for event in events}, {result.run_id})
        self.assertEqual([event.sequence for event in events], list(range(1, len(events) + 1)))
        self.assertEqual(events[0].kind, "run_started")
        self.assertEqual(events[-1].kind, "run_finished")
        self.assertEqual(events[-1].details["tool_calls"], 1)

    def test_direct_tool_dispatch_counts_no_model_turns(self):
        class DirectLoop:
            name = "direct"

            def run(self, session):
                entry = session.call_tool(ToolCall("echo", {}))
                return Reply(entry.result["value"])

        result = Harness(EchoModel(), (self.tool,), loop=DirectLoop()).run(self.task)
        self.assertEqual((result.steps, result.tool_calls, result.answer), (0, 1, "ok"))
