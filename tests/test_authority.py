import unittest

from arcloom import Profile, RunControl, ToolAccess, TreeLimits
from arcloom.contracts import Argument, Reply, Task, Tool, ToolCall, ToolSpec, ToolFailure


class Authority(unittest.TestCase):
    def test_recheck_after_observer_and_consume_once(self):
        allowed = {"a"}
        actual = []
        approvals = []
        def permit(kind, item):
            return kind != "tool" or item.arguments["doc"] in allowed
        def observe(event):
            if event.kind == "tool_started":
                allowed.clear()
        class Read:
            name = "read"
            def step(self, run, stage):
                row = run.call_tool(ToolCall("open", {"doc":run.task.request}))
                return Reply(row.failure.code if row.failure else "ok")
        spec = ToolSpec("open", "read", (Argument("doc",str,""),))
        handler = Tool(spec,"1",lambda args, inv: actual.append(args["doc"]) or {},effect="read")
        profile = Profile("read", tools=(handler,),strategy=Read())
        for doc, trace, expected in [("a",None,"ok"),("b",None,"tool_forbidden"),("a",observe,"tool_forbidden")]:
            ctrl = RunControl(authorize=permit, admit=lambda call: approvals.append(call.name) or True)
            self.assertEqual(profile.build(trace).run(Task("id",doc),control=ctrl).answer, expected)
        self.assertEqual(actual,["a"])
        self.assertEqual(approvals,["open"])

    def test_child_scope_approval(self):
        class Delegator:
            name = "delegate"
            def step(self, run, stage):
                child = Profile("child",strategy=self,access=ToolAccess(allow=["read","write"]))
                try:
                    run.delegate(child, Task("c","read"))
                except ToolFailure as exc:
                    return Reply(exc.failure.code)
        ctrl = RunControl(authorize=lambda kind, pair:
                          kind != "delegate" or set(pair[0].access.allow) <= {"read"})
        p = Profile("p",strategy=Delegator(),tree_limits=TreeLimits())
        self.assertEqual(p.build().run(Task("p","go"),control=ctrl).answer,"delegation_denied")
