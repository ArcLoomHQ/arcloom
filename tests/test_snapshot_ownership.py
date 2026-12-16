"""Callbacks and consumers can annotate their own outputs only."""

from dataclasses import replace
import unittest

from arcloom import Profile, RunControl, Stage, TreeLimits, ToolAccess
from arcloom.contracts import Reply, Task, Tool, ToolCall, ToolSpec


TASK = Task("a", "draft")


class Edit:
    name = "edit"

    def step(self, run, stage):
        if stage.name == "start":
            run.call_tool(ToolCall("draft", {}))
            return Stage("check", {"review": []}, wait_for="ready")
        stage.data["review"].append("done")
        run.state.history[0].result["body"].append("edited")
        return Reply("ok")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.writes = []
        self.tool = Tool(ToolSpec("draft", "", ()), "1", self.write, effect="write")
        self.profile = Profile("snapshot", tools=(self.tool,), strategy=Edit())

    def write(self, args, invocation):
        self.writes.append(invocation.operation_id)
        return {"body": ["draft"]}

    def test_callback_result_and_wait_point_have_distinct_nested_data(self):
        saved = []

        def save(point):
            if point.stage.wait_for:
                saved.append(point)
                point.stage.data["review"].append("note")
                point.state.history[0].result["body"].append("note")
                point.effects[0]["status"] = "note"

        result = self.profile.build().run(TASK, on_checkpoint=save)
        result.state.history[0].result["body"].append("result")
        result.effects[0]["status"] = "result"
        self.assertEqual(result.checkpoint.stage.data["review"], [])
        self.assertEqual(result.checkpoint.state.history[0].result["body"], ["draft"])
        self.assertEqual(result.checkpoint.effects[0]["status"], "acknowledged")
        self.assertEqual(saved[0].state.history[0].result["body"], ["draft", "note"])

    def test_resume_cannot_mutate_input_or_repeat_writes(self):
        host = self.profile.build()
        saved = host.run(TASK).checkpoint
        for _ in range(2):
            result = host.run(TASK, resume=saved, event={"kind": "ready"})
            self.assertEqual(result.state.history[0].result["body"], ["draft", "edited"])
        self.assertEqual(saved.state.history[0].result["body"], ["draft"])
        self.assertEqual(saved.stage.data["review"], [])
        self.assertEqual(len(self.writes), 1)

    def test_authorization_cannot_edit_the_original_or_the_active_snapshot(self):
        host = self.profile.build()
        point = host.run(TASK).checkpoint

        def permit(kind, item):
            if kind == "resume":
                item.state.history[0].result["body"].append("note")
            return True

        result = host.run(TASK, resume=point, event={"kind": "ready"}, control=RunControl(authorize=permit))
        self.assertEqual(result.state.history[0].result["body"], ["draft", "edited"])
        self.assertEqual(point.state.history[0].result["body"], ["draft"])

    def test_trace_child_and_parent_receipts_are_independent(self):
        child = replace(self.profile, access=ToolAccess(allow=("draft",)))
        seen = []

        class Parent:
            name = "parent"

            def step(self, run, stage):
                result = run.delegate(child, TASK)
                seen.append(result.effects[0]["status"])
                result.effects[0]["status"] = "child"
                return Reply("ok")

        def trace(event):
            if event.kind == "run_finished":
                event.details["effects"][0]["status"] = "observer"

        host = Profile("parent", strategy=Parent(), tree_limits=TreeLimits()).build(trace)
        result = host.run(TASK)
        self.assertEqual(seen, ["acknowledged"])
        self.assertEqual(result.effects[0]["status"], "acknowledged")
