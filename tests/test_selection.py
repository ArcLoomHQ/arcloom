import unittest

from arcloom import Profile, RunControl
from arcloom.contracts import Decision, Reply, Task, Tool, ToolCall, ToolSpec


class SelectionTests(unittest.TestCase):
    def test_hidden_cannot_be_dispatched(self):
        class Request:
            name = "request"
            def decide(self, view):
                if view.history:
                    return Decision(Reply(view.history[0].failure.code))
                return Decision(ToolCall("hidden", {}))

        tool = Tool(ToolSpec("hidden", "", ()), "test", lambda a, i: self.fail())
        app = Profile("demo", Request(), (tool,)).build()
        result = app.run(Task("q","demo"), control=RunControl(select_tools=lambda task, available: []))
        self.assertEqual((result.answer, result.tool_calls), ("tool_forbidden",0))
        with self.assertRaises(ValueError):
            app.run(Task("q","demo"), control=RunControl(select_tools=lambda task, available: ["other"]))
