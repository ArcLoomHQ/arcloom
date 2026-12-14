import unittest
from dataclasses import replace

from arcloom import Harness, Profile, Stage
from arcloom.contracts import Context, ContextPlan, Decision, Reply, Task, Tool, ToolCall, ToolSpec
from arcloom.host import Defaults
from arcloom.services import LocalExecutor, MemoryStore


class LocalOnly:
    name = "local-only"

    def step(self, run, stage):
        return Reply(run.task.request)


class PresetTests(unittest.TestCase):
    def test_bind_is_explicit_and_preserves_model_free_profiles(self):
        profile = Profile("echo", strategy=LocalOnly())
        bound = Defaults().bind(profile)
        self.assertIsNot(profile, bound)
        self.assertEqual(profile, bound)
        self.assertEqual(profile.build().fingerprint, bound.build().fingerprint)
        one, two = bound.build(), bound.build()
        for attr in ("context_builder", "state_store", "executor"):
            self.assertIsNot(getattr(one, attr), getattr(two, attr))
        self.assertIsNone(one.model)
        result = one.run(Task("t", "ok"))
        self.assertEqual((result.answer, result.steps, result.tool_calls), ("ok", 0, 0))

    def test_explicit_objects_win_even_when_falsey(self):
        class Special(LocalExecutor):
            name = "explicit"

            def __bool__(self):
                return False

        original = Profile("local", strategy=LocalOnly(), executor=Special())
        defaults = Defaults(executor=LocalExecutor())
        bound = defaults.bind(original)
        self.assertIs(bound.executor, original.executor)
        self.assertIs(bound.build().executor, original.executor)
        self.assertIs(Harness(strategy=original.strategy, executor=original.executor).executor, original.executor)
        self.assertEqual(original.build().fingerprint, bound.build().fingerprint)

    def test_shared_services_are_used_in_two_profiles_and_do_not_replace_state(self):
        log = []

        class Builder:
            name = "brief@1"

            def __call__(self, state, specs):
                log.append(("context", state.task.task_id, len(state.history)))
                return Context(state.task, state.history, specs)

        class Policy:
            name = "cap@1"

            def prepare(self, context, *, model, run_id):
                log.append(("policy", model.name))
                return ContextPlan(context, {})

        class Reader:
            name = "reader"

            def decide(self, context):
                if context.history:
                    return Decision(Reply(context.history[0].result["id"]))
                return Decision(ToolCall(context.tools[0].name, {}))

        class Executor(LocalExecutor):
            name = "audit@1"

            def invoke(self, tool, args, invocation):
                log.append(("invoke", tool.spec.name))
                return super().invoke(tool, args, invocation)

        preset = Defaults(context_builder=Builder(), context_policy=Policy(),
                          executor=Executor(), state_store=MemoryStore())
        for name in ("document", "shipment"):
            tool = Tool(ToolSpec(name, "", ()), "1", lambda args, inv: {"id": name}, effect="read")
            base = Profile(name, Reader(), (tool,))
            bound = preset.bind(base)
            self.assertIsNone(base.executor)
            self.assertIs(bound.state_store, preset.state_store)
            self.assertEqual(preset.bind(bound), bound)
            result = bound.build().run(Task(name, "find"))
            self.assertEqual((result.answer, result.steps, result.tool_calls), (name, 2, 1))
            self.assertEqual(log, [("context", name, 0), ("policy", "reader"), ("invoke", name),
                                   ("context", name, 1), ("policy", "reader")])
            log.clear()

    def test_replacement_is_resolved_before_checkpoint_identity(self):
        class Wait:
            name = "wait"

            def step(self, run, stage):
                return Stage("ready", wait_for="ok") if stage.name == "start" else Reply("ok")

        class Other(LocalExecutor):
            name = "other@1"

        task = Task("t", "read")
        base = Profile("demo", strategy=Wait())
        first = Defaults(executor=Other())
        bound = first.bind(base)
        point = bound.build().run(task).checkpoint
        result = first.bind(base).build().run(task, resume=point, event={"kind": "ok"})
        self.assertEqual(result.status, "completed")
        with self.assertRaisesRegex(ValueError, "identity"):
            replace(first, executor=LocalExecutor()).bind(base).build().run(
                task, resume=point, event={"kind": "ok"})


if __name__ == "__main__":
    unittest.main()
