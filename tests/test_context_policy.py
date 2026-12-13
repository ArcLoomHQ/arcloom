import unittest
from dataclasses import replace

from arcloom import Profile
from arcloom.contracts import ContextOverflow, ContextPlan, Decision, Reply, Task, Tool, ToolSpec
from arcloom.services import Extension


class ContextPolicyTests(unittest.TestCase):
    def test_policy_sees_late_additions_and_cannot_reenable_hidden_tools(self):
        seen = []
        tool = Tool(ToolSpec("read", "read", ()), "1", lambda args, invocation: {})

        class Policy:
            name = "test@1"

            def prepare(self, context, *, model, run_id):
                seen.append((context.references, context.tools, model.name, run_id))
                return ContextPlan(replace(context, references={}, tools=(tool.spec,)), {"used": 10})

        class Model:
            name = "mock"

            def decide(self, context):
                seen.append((context.references, context.tools))
                return Decision(Reply("done"))

        class Simple:
            name = "simple"

            def step(self, session, stage):
                return session.decide(include_tools=False)

        def inject(context):
            return replace(context, references={"data": "private"})

        events = []
        profile = Profile("one", Model(), strategy=Simple(), context_policy=Policy(),
                          extensions=(Extension("late", before_model=inject),))
        result = profile.build(events.append).run(Task("id", "request"))
        self.assertEqual(seen, [({"data": "private"}, (), "mock", result.run_id), ({}, ())])
        info = next(item.details for item in events if item.kind == "context_built")
        self.assertEqual(info["budget"], {"used": 10})
        self.assertNotIn("private", repr(events))

    def test_refusal_happens_before_counting_or_calling_model(self):
        class Policy:
            name = "limited"

            def prepare(self, context, *, model, run_id):
                raise ContextOverflow({"limit": 40})

        class Never:
            name = "never"

            def decide(self, context):
                raise AssertionError("unexpected model call")

        events = []
        host = Profile("one", Never(), context_policy=Policy()).build(events.append)
        result = host.run(Task("id", "request"))
        self.assertEqual((result.status, result.steps), ("context_limit", 0))
        self.assertEqual(events[-2].kind, "context_rejected")
        self.assertEqual(events[-2].details["budget"]["limit"], 40)
        self.assertEqual(events[-1].details["status"], "context_limit")
