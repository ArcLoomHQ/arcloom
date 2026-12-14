"""The active driver, not its parent, decides whether it can consume a batch."""

from dataclasses import replace
import unittest

from arcloom import DriverCapabilities, Profile, RunControl, Stage
from arcloom.contracts import Decision, Limits, Reply, Task, Tool, ToolBatch, ToolCall, ToolSpec
from arcloom.loops import ToolLoop


class BatchModel:
    name = "batch@1"

    def decide(self, context):
        if context.history:
            return Decision(Reply("done"), 1, 1)
        return Decision(ToolBatch((ToolCall("read", {}, "a"), ToolCall("read", {}, "b"))), 3, 1)


class Parent:
    name = "outer@1"

    def step(self, run, stage):
        return run.step_child(ToolLoop(), stage, request=run.task.request, slot="reader", history_start=0)


class BatchDispatch(unittest.TestCase):
    def setUp(self):
        self.task = Task("case", "read")
        self.calls = []

        def read(args, invocation):
            self.calls.append(invocation.run_id)
            return {"value": "ok"}

        tool = Tool(ToolSpec("read", "example", ()), "1", read, effect="read")
        self.profile = Profile("demo", BatchModel(), (tool,))

    def test_all_tool_loop_paths_charge_the_same_physical_work(self):
        for driver, save, count in (({}, False, 0), ({"loop": ToolLoop()}, False, 0),
                                    ({}, True, 2), ({"strategy": ToolLoop()}, False, 2),
                                    ({"strategy": Parent()}, False, 4)):
            with self.subTest(driver=driver, save=save):
                self.calls.clear()
                points = []
                result = replace(self.profile, **driver).build().run(
                    self.task, on_checkpoint=points.append if save else None)
                self.assertEqual(result.status, "completed")
                self.assertEqual((result.steps, result.tool_calls, result.strategy_steps), (2, 2, count))
                self.assertEqual(result.tree_tokens, 6)
                self.assertEqual(self.calls, [result.run_id, result.run_id])
                self.assertEqual([obs.call_id for obs in result.state.history], ["a", "b"])
                self.assertEqual([p.stage.name for p in points], ["start", "observe"] if save else [])

    def test_nested_batch_still_obeys_individual_action_limits(self):
        result = replace(self.profile, strategy=Parent(), limits=Limits(tool_actions=1)).build().run(self.task)
        self.assertEqual((result.status, result.tool_calls, len(self.calls)), ("tool_limit", 1, 1))
        self.assertEqual(result.state.history[0].call_id, "a")

    def test_third_party_opt_in_does_not_bypass_permissions(self):
        class External:
            name = "external"
            driver_capabilities = DriverCapabilities(tool_batches=True)

            def step(self, run, stage):
                action = run.decide()
                if isinstance(action, ToolBatch):
                    for item in action.calls:
                        run.call_tool(item)
                    return Stage("more")
                return action

        control = RunControl(authorize=lambda kind, item: kind != "tool" or item.call_id == "a")
        result = replace(self.profile, strategy=External()).build().run(self.task, control=control)
        self.assertEqual((result.status, result.tool_calls), ("completed", 1))
        self.assertEqual(result.state.history[1].failure.code, "tool_forbidden")

    def test_child_cannot_borrow_parent_features(self):
        class Single:
            name = "single"

            def step(self, run, stage):
                return run.decide()

        class Outer:
            name = "outer"
            driver_capabilities = DriverCapabilities(tool_batches=True)

            def step(self, run, stage):
                return run.step_child(Single(), stage, request="test", slot="single", history_start=0)

        events = []
        result = replace(self.profile, strategy=Outer()).build(events.append).run(self.task)
        self.assertEqual((result.status, result.tree_tokens, result.tool_calls), ("model_error", 4, 0))
        outcomes = [e for e in events if e.kind in ("model_decided", "model_failed")]
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0].details["code"], "batch_requires_tool_loop")
        self.assertEqual(outcomes[0].details["input_tokens"], 3)
        self.assertEqual(outcomes[0].details["path"], ["single"])

    def test_child_scope_unwinds_on_return_and_exception(self):
        class Child:
            name = "accepts"
            driver_capabilities = DriverCapabilities(tool_batches=True)

            def step(self, run, stage):
                if stage.name == "error":
                    raise LookupError()
                return Reply("intermediate")

        class Outer:
            name = "outer"

            def step(self, run, stage):
                try:
                    run.step_child(Child(), Stage(mode), request="inner", slot="inner", history_start=0)
                except LookupError:
                    pass
                return run.decide()

        for mode in ("normal", "error"):
            result = replace(self.profile, strategy=Outer()).build().run(self.task)
            self.assertEqual((result.status, result.tool_calls), ("model_error", 0))

    def test_declaration_must_be_explicit_and_well_formed(self):
        for value in (1, "yes", None):
            with self.assertRaises(TypeError):
                DriverCapabilities(tool_batches=value)
        bad = Parent()
        bad.driver_capabilities = {"tool_batches": True}
        with self.assertRaisesRegex(TypeError, "DriverCapabilities"):
            replace(self.profile, strategy=bad).build()

        class NoStep:
            name = "no-step"
            driver_capabilities = DriverCapabilities(step_checkpoints=True)

            def run(self, run):
                return Reply("ok")

        with self.assertRaisesRegex(TypeError, "step"):
            replace(self.profile, loop=NoStep()).build()


class ExternalLoop:
    name = "external-loop@1"
    driver_capabilities = DriverCapabilities(step_checkpoints=True)

    def step(self, run, stage):
        if stage.name == "start":
            run.call_tool(ToolCall("read", {}))
            return Stage("after-read")
        return Reply("done")

    def run(self, run):
        stage = Stage("start")
        while True:
            run.loop_boundary(stage)
            outcome = self.step(run, stage)
            if isinstance(outcome, Reply):
                return outcome
            stage = outcome


class CheckpointContract(unittest.TestCase):
    def setUp(self):
        self.calls = []
        tool = Tool(ToolSpec("read", "", ()), "1", lambda a, i: self.calls.append(1) or {}, effect="read")
        self.profile = Profile("external", tools=(tool,), loop=ExternalLoop())
        self.task = Task("t", "ask")

    def test_cooperative_pause_then_resume_without_redo(self):
        control = RunControl()

        def trace(e):
            if e.kind == "tool_completed":
                control.pause()

        paused = self.profile.build(trace).run(self.task, control=control)
        self.assertEqual((paused.status, paused.checkpoint.stage.name), ("paused", "after-read"))
        resumed = self.profile.build().run(self.task, resume=paused.checkpoint)
        self.assertEqual((resumed.answer, resumed.tool_calls, resumed.strategy_steps), ("done", 1, 1))
        self.assertEqual(self.calls, [1])

    def test_checkpointed_loop_uses_step_and_detects_changed_contract(self):
        points = []
        self.profile.build().run(self.task, on_checkpoint=points.append)
        self.assertEqual([p.stage.name for p in points], ["start", "after-read"])
        for changed in (DriverCapabilities(), DriverCapabilities(tool_batches=True, step_checkpoints=True)):
            loop = ExternalLoop()
            loop.driver_capabilities = changed
            with self.assertRaisesRegex(ValueError, "identity"):
                replace(self.profile, loop=loop).build().run(self.task, resume=points[-1])

    def test_incidental_step_does_not_opt_legacy_loop_in(self):
        class Legacy:
            name = "legacy"

            def run(self, run):
                return Reply("legacy")

            def step(self, run, stage):
                raise AssertionError("step should not run")

        host = replace(self.profile, loop=Legacy()).build()
        points = []
        result = host.run(self.task, on_checkpoint=points.append)
        self.assertEqual((result.answer, result.strategy_steps, len(points)), ("legacy", 0, 1))
        control = RunControl()
        control.pause()
        with self.assertRaisesRegex(ValueError, "safe pause"):
            host.run(self.task, control=control)
