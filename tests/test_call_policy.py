import unittest

from arcloom import Profile, RunControl
from arcloom.contracts import Decision, Reply, Task, Tool, ToolCall, ToolSpec


class PolicyTests(unittest.TestCase):
    def test_replacing_grant_at_tool_start_still_denies_before_approval(self):
        signal = RunControl(authorize=lambda kind, value: True, admit=lambda call: self.fail())

        def observe(event):
            if event.kind == "tool_started":
                signal.authorize = lambda kind, value: kind != "tool"

        class Reader:
            name = "reader"

            def step(self, run, stage):
                return Reply(run.call_tool(ToolCall("read", {})).failure.code)

        tool = Tool(ToolSpec("read", "", ()), "1", lambda args, invocation: self.fail())
        host = Profile("app", strategy=Reader(), tools=(tool,)).build(observe)
        self.assertEqual(host.run(Task("one", "read"), control=signal).answer, "tool_forbidden")

    def test_stream_preserves_callback_order_and_origin(self):
        events = []
        signal = RunControl(on_delta=events.append)
        signal.on_frame = events.append

        class Echo:
            name = "echo"
            stream = True

            def decide_stream(self, context, send):
                send("hello")
                return Decision(Reply("done"))

        result = Profile("echo", model=Echo()).build().run(Task("one", "go"), control=signal)
        self.assertEqual(events, [
            {"text": "hello", "model": "echo", "run_id": result.run_id, "step": 1}, "hello"
        ])
