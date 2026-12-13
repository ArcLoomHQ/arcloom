import unittest
from dataclasses import replace

from arcloom import Delegation, Profile, Stage, ToolAccess, TreeLimits
from arcloom.contracts import Decision, Reply, Task, Tool, ToolCall, ToolSpec


class Ask:
    name = "test"

    def decide(self, context):
        if context.history:
            entry = context.history[0]
            return Decision(Reply(entry.failure.code if entry.failure else entry.result["answer"]))
        return Decision(ToolCall(context.tools[0].name, {}))


def parent(limits, access=ToolAccess(allow=("read",))):
    read = Tool(ToolSpec("read", "read", ()), "1", lambda args, inv: {"answer": "found"})
    child = Profile("child", Ask(), (read,), access=access)
    handler = Delegation(child, lambda args, inv: Task("child", "get"),
                         lambda r: {"answer": r.answer or r.status})
    delegate = Tool(ToolSpec("lookup", "delegate", ()), "1", handler)
    return Profile("parent", Ask(), (delegate,), tree_limits=limits)


class DelegationTests(unittest.TestCase):
    def test_linkage_independent_histories_and_aggregate_counts(self):
        events = []
        result = parent(TreeLimits(4, 2)).build(events.append).run(Task("p", "get"))
        self.assertEqual((result.answer, result.steps, result.tool_calls), ("found", 2, 1))
        self.assertEqual((result.tree_steps, result.tree_tool_calls), (4, 2))
        self.assertEqual(len(result.state.history), 1)
        child = next(e for e in events if e.kind == "run_started" and e.run_id != result.run_id)
        self.assertEqual(child.details["parent_run_id"], result.run_id)
        self.assertTrue(any(e.details.get("child_run_id") == child.run_id for e in events))

    def test_child_cannot_spend_last_tool_or_exceed_model_budget(self):
        result = parent(TreeLimits(4, 1)).build().run(Task("p", "get"))
        self.assertEqual((result.answer, result.tree_tool_calls), ("tree_tool_limit", 1))
        result = parent(TreeLimits(3, 2)).build().run(Task("p", "get"))
        self.assertEqual((result.status, result.tree_steps), ("tree_step_limit", 3))

    def test_explicit_child_scope_is_required(self):
        result = parent(TreeLimits(), ToolAccess()).build().run(Task("p", "get"))
        self.assertEqual(result.answer, "delegation_scope_required")

    def test_resume_preserves_shared_ledger_and_policy(self):
        class Wait:
            name = "wait"

            def step(self, session, stage):
                if stage.name == "start":
                    session.call_tool(ToolCall("lookup", {}))
                    return Stage("again", wait_for="go")
                session.call_tool(ToolCall("lookup", {}))
                return Reply("ok")

        profile = replace(parent(TreeLimits(4, 2)), strategy=Wait())
        task = Task("p", "get")
        point = profile.build().run(task).checkpoint
        result = profile.build().run(task, resume=point, event={"kind": "go"})
        self.assertEqual((result.status, result.tree_tool_calls), ("tree_tool_limit", 2))
        with self.assertRaises(ValueError):
            replace(profile, access=ToolAccess(allow=[])).build().run(task, resume=point, event={"kind": "go"})
