"""The host adapts providers. Only the runtime can authorize and count an attempt."""

from dataclasses import replace
import unittest

from arcloom import Profile, RunControl, ToolAccess
from arcloom.contracts import ContextPlan, Decision, ModelFailure, Reply, Task, Tool, ToolSpec
from arcloom.services import Extension


TASK = Task("one", "inspect")


class Model:
    def __init__(self, name, log):
        self.name, self.log = name, log

    def decide(self, context):
        self.log.append((self.name, [t.name for t in context.tools]))
        if self.name == "primary":
            raise ModelFailure("timeout")
        return Decision(Reply("ok"), 3, 1)


class Route:
    name = "route"

    def __init__(self, log):
        self.log = log

    def candidates(self, task):
        return (Model("primary", self.log), Model("backup", self.log))

    def retryable(self, failure):
        return str(failure) == "timeout"

    def record(self, model, cause):
        self.log.append(("record", model.name, str(cause) if cause else None))


class AdapterTests(unittest.TestCase):
    def test_context_contributors_cannot_advertise_missing_or_filtered_tools(self):
        seen = []
        tools = tuple(Tool(ToolSpec(key, "", ()), "1", lambda *_: {})
                      for key in ("visible", "denied", "omitted"))
        offered = tuple(t.spec for t in tools) + (ToolSpec("unregistered", "", ()),)

        class Policy:
            name = "policy"

            def prepare(self, context, **kwargs):
                seen.append(("policy", [s.name for s in context.tools]))
                return ContextPlan(replace(context, tools=offered), {})

        hook = Extension("inject", before_model=lambda c: replace(c, tools=offered))
        profile = Profile("demo", Model("model", seen), tools, context_policy=Policy(),
                          extensions=(hook,), access=ToolAccess(deny=["denied"]))
        for select, allowed in ((None, ["visible", "omitted"]), (lambda *_: ["visible"], ["visible"])):
            seen.clear()
            result = profile.build().run(TASK, control=RunControl(select_tools=select))
            self.assertEqual(result.status, "completed")
            self.assertEqual(seen, [("policy", allowed), ("model", allowed)])

    def test_attempts_are_metered_and_recorded_in_order(self):
        log, events = [], []
        result = Profile("demo", Route(log)).build(events.append).run(TASK)
        self.assertEqual(log, [("primary", []), ("record", "primary", "timeout"),
                               ("backup", []), ("record", "backup", None)])
        self.assertEqual((result.status, result.steps, result.tree_tokens, result.missing_usage),
                         ("completed", 2, 4, 1))
        self.assertEqual([e.kind for e in events if e.kind.startswith("model_")],
                         ["model_failed", "model_fallback", "model_decided"])

    def test_no_eligible_candidate_does_not_dispatch(self):
        log = []
        route = Route(log)
        route.candidates = lambda task: ()
        result = Profile("demo", route).build().run(TASK)
        self.assertEqual((result.status, result.steps, log), ("no_eligible_model", 0, []))

    def test_backup_is_reauthorized_and_can_be_cancelled_during_handoff(self):
        for cancel, expected in ((False, "model_forbidden"), (True, "cancelled")):
            log = []
            control = RunControl(authorize=lambda kind, name: name == "primary")

            def observe(event):
                if cancel and event.kind == "model_fallback":
                    control.cancel()

            result = Profile("demo", Route(log)).build(observe).run(TASK, control=control)
            self.assertEqual((result.status, result.steps), (expected, 1))
            self.assertEqual(log, [("primary", []), ("record", "primary", "timeout")])

    def test_final_authorization_does_not_depend_on_callback_truthiness(self):
        log = []

        class Grant:
            active = True

            def __bool__(self):
                return False

            def __call__(self, kind, name):
                return self.active

        grant = Grant()

        def revoke(event):
            if event.kind == "context_built":
                grant.active = False

        host = Profile("demo", Model("model", log)).build(revoke)
        result = host.run(TASK, control=RunControl(authorize=grant))
        self.assertEqual((result.status, result.steps, log), ("model_forbidden", 0, []))

    def test_no_retry_on_context_revocation(self):
        log = []

        class Revoked:
            name = "late-change"

            def prepare(self, context, **kwargs):
                return ContextPlan(context, {}, lambda: False)

        result = Profile("demo", Route(log), context_policy=Revoked()).build().run(TASK)
        self.assertEqual((result.status, result.steps, log), ("context_revoked", 0, []))
