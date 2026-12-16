"""Tool selection follows the deciding strategy, including across checkpoints."""

from dataclasses import replace
import unittest

from arcloom import Profile, RunControl, Stage
from arcloom.contracts import Decision, Reply, Task, Tool, ToolCall, ToolSpec


TASK = Task("task", "parent")


class Model:
    name = "propose"

    def decide(self, view):
        return Decision(ToolCall("read", {}))


class Deferred:
    name = "deferred"

    def step(self, run, stage):
        if stage.name == "start":
            return Stage("apply", run.decide().name)
        row = run.call_tool(ToolCall(stage.data, {}))
        return Reply(row.failure.code if row.failure else "ok")


class Nested:
    name = "nested"

    def step(self, run, stage):
        def advance(point):
            return run.step_child(Deferred(), point, request="child", slot="one", history_start=0)

        if stage.name == "start":
            run.decide()
            return Stage("both", advance(Stage("start")))
        child = advance(stage.data)
        parent = Deferred().step(run, Stage("apply", "read"))
        return Reply(child.text + "/" + parent.text)


class DecisionScopeTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        tool = Tool(ToolSpec("read", "", ()), "1", self.read, effect="read")
        self.profile = Profile("app", Model(), (tool,), strategy=Deferred())

    def read(self, args, invocation):
        self.calls.append(invocation.run_id)
        return {}

    def control(self, visible):
        return RunControl(select_tools=lambda task, specs: ("read",) if task.request in visible else ())

    def test_parent_and_child_retain_disjoint_choices_before_and_after_resume(self):
        host = replace(self.profile, strategy=Nested()).build()
        for allowed, expected in [("parent", "tool_forbidden/ok"), ("child", "ok/tool_forbidden")]:
            with self.subTest(allowed=allowed):
                saved = []
                result = host.run(TASK, control=self.control({allowed}), on_checkpoint=saved.append)
                resumed = host.run(TASK, control=self.control({allowed}), resume=saved[-1])
                self.assertEqual((result.answer, resumed.answer), (expected, expected))
                self.assertEqual((result.tool_calls, resumed.tool_calls), (1, 1))

    def test_resumed_decision_cannot_gain_tools_or_ignore_revocation(self):
        host = self.profile.build()
        for before, after in [(set(), set()), (set(), {"parent"}), ({"parent"}, set())]:
            with self.subTest(before=before, after=after):
                saved = []
                host.run(TASK, control=self.control(before), on_checkpoint=saved.append)
                self.calls.clear()
                result = host.run(TASK, control=self.control(after), resume=saved[-1])
                self.assertEqual((result.answer, self.calls), ("tool_forbidden", []))

    def test_child_exception_restores_parent(self):
        class Fault:
            name = "fault"

            def step(self, run, stage):
                run.decide()
                raise LookupError()

        class Parent:
            name = "parent"

            def step(self, run, stage):
                run.decide()
                try:
                    run.step_child(Fault(), stage, request="child", slot="one", history_start=0)
                except LookupError:
                    return Deferred().step(run, Stage("apply", "read"))

        host = replace(self.profile, strategy=Parent()).build()
        self.assertEqual(host.run(TASK, control=self.control({"parent"})).answer, "ok")

    def test_restoring_requires_selection_evidence_and_current_policy(self):
        saved = []
        host = self.profile.build()
        host.run(TASK, control=self.control(set()), on_checkpoint=saved.append)
        with self.assertRaises(ValueError):
            host.run(TASK, resume=saved[-1])
        with self.assertRaises(ValueError):
            host.run(TASK, resume=replace(saved[-1], tool_selections=None), control=self.control(set()))

    def test_legacy_unfiltered_tasks_and_no_model_tools(self):
        host = self.profile.build()
        saved = []
        host.run(TASK, on_checkpoint=saved.append)
        self.assertEqual(host.run(TASK, resume=saved[-1]).answer, "ok")

        class Direct:
            name = "direct"

            def step(self, run, stage):
                return Deferred().step(run, Stage("apply", "read"))

        direct = replace(self.profile, strategy=Direct(), model=None).build()
        self.assertEqual(direct.run(TASK, control=self.control(set())).answer, "ok")
