import unittest

from arcloom import Harness, Stage
from arcloom.contracts import Decision, Limits, Reply, Task, Tool, ToolCall, ToolSpec


class ReadInput:
    name = "read@1"

    def step(self, session, stage):
        return session.decide()


class Prefix:
    name = "prefix@1"

    def step(self, session, stage):
        if stage.name == "start":
            session.call_tool(ToolCall("read", {}))
            return Stage("next", len(session.state.history))
        return session.step_child(
            ReadInput(), Stage("start"), request="transformed", slot="second",
            history_start=stage.data,
        )


class ChildStepTests(unittest.TestCase):
    def setUp(self):
        self.task = Task("one", "original", "instructions")
        self.tool = Tool(ToolSpec("read", "", ()), "1", lambda args, invocation: {"value": "first"})

    def test_child_sees_its_input_and_history_but_root_keeps_evidence(self):
        contexts = []

        class Echo:
            name = "echo"

            def decide(self, context):
                contexts.append(context)
                return Decision(Reply(context.task.request))

        events = []
        host = Harness(Echo(), (self.tool,), strategy=Prefix(), trace=events.append)
        result = host.run(self.task)
        self.assertEqual(result.answer, "transformed")
        self.assertEqual(contexts[0].task, Task("one", "transformed", "instructions"))
        self.assertEqual(contexts[0].history, ())
        self.assertEqual(result.state.task, self.task)
        self.assertEqual(result.state.history[0].result["value"], "first")
        self.assertEqual((result.strategy_steps, result.steps, result.tool_calls), (3, 1, 1))
        calls = [event.details for event in events if event.kind == "strategy_step"]
        self.assertEqual([call["path"] for call in calls], [[], [], ["second"]])
        self.assertEqual(calls[-1]["strategy"], "read@1")
        self.assertNotIn("transformed", str(events))

    def test_dispatch_limit_applies_before_child_model_call(self):
        result = Harness(
            tools=(self.tool,), strategy=Prefix(), limits=Limits(strategy_steps=2),
        ).run(self.task)
        self.assertEqual((result.status, result.steps), ("strategy_step_limit", 0))
        self.assertEqual(result.state.task, self.task)

    def test_tool_evidence_survives_child_exit_and_input_is_restored(self):
        class Child:
            name = "lookup"

            def step(self, session, stage):
                session.call_tool(ToolCall("read", {}))
                return Reply(session.state.task.request)

        class Parent:
            name = "parent"

            def step(self, session, stage):
                reply = session.step_child(Child(), stage, request="child", slot="one", history_start=0)
                return Reply(f"{reply.text}/{session.task.request}")

        result = Harness(tools=(self.tool,), strategy=Parent()).run(self.task)
        self.assertEqual(result.answer, "child/original")
        self.assertEqual(result.state.task, self.task)
        self.assertEqual(len(result.state.history), 1)
