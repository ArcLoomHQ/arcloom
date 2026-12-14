import unittest
from arcloom import Profile
from arcloom.contracts import Decision, Task, Tool, ToolBatch, ToolCall, ToolSpec, Reply


class BatchTests(unittest.TestCase):
    def test_order_and_denials(self):
        class Model:
            name="batch"
            def decide(self, view):
                if view.history:
                    return Decision(Reply("ok"))
                return Decision(ToolBatch((ToolCall("a", {}, "one"), ToolCall("b", {}, "two"))))

        tool = Tool(ToolSpec("a","",()),"1",lambda args, invocation: {"x":1})
        profile = Profile("test",Model(),(tool,))
        result = profile.build().run(Task("id","ask"))
        self.assertEqual((result.steps,result.tool_calls),(2,1))
        self.assertEqual([o.call_id for o in result.state.history],["one","two"])
        self.assertEqual(result.state.history[1].failure.code,"unknown_tool")

    def test_repeated_id_is_invalid(self):
        call = ToolCall("a", {}, "id")
        with self.assertRaises(ValueError):
            ToolBatch((call,call))
