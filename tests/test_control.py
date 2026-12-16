import unittest
from unittest.mock import patch

from arcloom import Profile, RunControl
from arcloom.contracts import Decision, Reply, Task, ToolCall


class ControlTests(unittest.TestCase):
    def test_cancel_during_model_does_not_dispatch_tool(self):
        control = RunControl()

        class Cancel:
            name = "cancel"

            def decide(self, context):
                control.cancel()
                return Decision(ToolCall("write", {}))

        events = []
        result = Profile("stop", Cancel()).build(events.append).run(Task("id", "go"), control=control)
        self.assertEqual((result.status, result.steps, result.tool_calls), ("cancelled", 1, 0))
        self.assertEqual(events[-1].details["status"], "cancelled")

    def test_deadline_before_setup(self):
        with patch("arcloom.control.control.monotonic", side_effect=[0, 1]):
            result = Profile("stop", StreamModel()).build().run(Task("id", "test"), control=RunControl(0.1))
        self.assertEqual((result.status, result.steps), ("timeout", 0))

    def test_deltas_are_ephemeral(self):
        output, events = [], []
        control = RunControl(on_delta=output.append)
        result = Profile("stream", StreamModel()).build(events.append).run(Task("id", "go"), control=control)
        self.assertEqual((output, result.answer), (["draft"], "end"))
        self.assertNotIn("draft", str(events))


class StreamModel:
    name = "stream"
    stream = True

    def decide_stream(self, context, send):
        send("draft")
        return Decision(Reply("end"))
