"""Every public delivery is checked, including a trusted run-style driver's return."""

from dataclasses import replace
import unittest

from arcloom import Plugin, Profile, RunControl, Stage
from arcloom.contracts import Feedback, FinishCheck, Limits, Reply, Task, Tool, ToolCall, ToolSpec


class Loop:
    name = "direct@1"

    def run(self, session):
        return Reply("guess")


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.task = Task("one", "read")
        self.seen = []

        def guard(state, reply):
            self.seen.append(reply.text)
            if reply.text != "ok":
                return Feedback("evidence required")

        self.check = FinishCheck("guard", guard)
        self.profile = Profile("app", loop=Loop(), finish_checks=(self.check,))

    def test_unchecked_direct_answer_never_leaves_the_host(self):
        result = self.profile.build().run(self.task)
        self.assertEqual((result.status, result.answer), ("failed", None))
        self.assertEqual(self.seen, ["guess"])
        self.assertEqual(result.state.history, (Feedback("evidence required"),))

    def test_check_from_plugin_runs_inside_its_lifetime(self):
        def setup(ctx):
            ctx.add_finish_check(self.check)
            ctx.on_close(lambda: self.seen.append("closed"))

        host = replace(self.profile, finish_checks=(), plugins=(Plugin("policy", "1", setup),))
        result = host.build().run(self.task)
        self.assertIsNone(result.answer)
        self.assertEqual(self.seen, ["guess", "closed"])

    def test_same_explicit_verdict_used_once_even_if_loop_ignores_a_rejection(self):
        class Checked(Loop):
            def run(self, session):
                proposal = Reply(text)
                session.check_finish(proposal)
                return Reply(text)

        for text, answer in (("ok", "ok"), ("guess", None)):
            self.seen.clear()
            result = replace(self.profile, loop=Checked()).build().run(self.task)
            self.assertEqual(result.answer, answer)
            self.assertEqual(self.seen, [text])

    def test_replacement_answer_needs_a_new_check(self):
        class Changed(Loop):
            def run(self, session):
                session.check_finish(Reply("ok"))
                return Reply("guess")

        result = replace(self.profile, loop=Changed()).build().run(self.task)
        self.assertEqual((result.status, result.answer), ("failed", None))
        self.assertEqual(self.seen, ["ok", "guess"])

    def test_new_history_invalidates_an_earlier_acceptance(self):
        class ReadMore(Loop):
            def run(self, session):
                answer = Reply("ok")
                session.check_finish(answer)
                session.call_tool(ToolCall("read", {}))
                return answer

        tool = Tool(ToolSpec("read", "", ()), "1", lambda args, invocation: {}, effect="read")
        profile = replace(self.profile, loop=ReadMore(), tools=(tool,))
        result = profile.build().run(self.task)
        self.assertEqual((result.answer, result.tool_calls), ("ok", 1))
        self.assertEqual(self.seen, ["ok", "ok"])

    def test_mutating_an_observation_invalidates_acceptance(self):
        class Mutable(Loop):
            def run(self, session):
                row = session.call_tool(ToolCall("read", {}))
                reply = Reply("ok")
                session.check_finish(reply)
                row.result["valid"] = False
                return reply

        def guard(state, reply):
            if not state.history[0].result["valid"]:
                return Feedback("changed")

        tool = Tool(ToolSpec("read", "", ()), "1", lambda args, invocation: {"valid": True}, effect="read")
        app = Profile("test", tools=(tool,), loop=Mutable(), finish_checks=(FinishCheck("valid", guard),))
        self.assertIsNone(app.build().run(self.task).answer)

    def test_uncopyable_results_are_checked_again_instead_of_trusted(self):
        from types import MappingProxyType

        class Checked(Loop):
            def run(self, session):
                session.call_tool(ToolCall("read", {}))
                session.check_finish(Reply("ok"))
                return Reply("ok")

        tool = Tool(ToolSpec("read", "", ()), "1",
                    lambda args, invocation: {"data": MappingProxyType({})}, effect="read")
        app = replace(self.profile, loop=Checked(), tools=(tool,))
        self.assertEqual(app.build().run(self.task).answer, "ok")
        self.assertEqual(self.seen, ["ok", "ok"])

    def test_nested_check_cannot_approve_the_root_task(self):
        class Child:
            name = "child"

            def step(self, run, stage):
                run.check_finish(Reply("ok"))
                return Reply("ok")

        class Outer(Loop):
            def run(self, run):
                return run.step_child(Child(), Stage("start"), slot="child",
                                      request="inner", history_start=0)

        def guard(state, reply):
            self.seen.append(state.task.request)
            if state.task.request != "inner":
                return Feedback("outer review needed")

        profile = Profile("nested", loop=Outer(), finish_checks=(FinishCheck("scope", guard),))
        self.assertIsNone(profile.build().run(self.task).answer)
        self.assertEqual(self.seen, ["inner", "read"])

    def test_one_check_per_managed_step_with_feedback_and_retry(self):
        class Correct:
            name = "correct"

            def step(self, run, stage):
                candidate = Reply("ok" if run.state.history else "guess")
                run.check_finish(candidate)
                return candidate

        app = replace(self.profile, strategy=Correct(), loop=None, limits=Limits(strategy_steps=2))
        result = app.build().run(self.task)
        self.assertEqual((result.answer, result.strategy_steps), ("ok", 2))
        self.assertEqual(self.seen, ["guess", "ok"])

    def test_cancel_within_check_still_takes_precedence(self):
        control = RunControl()

        def stop(state, reply):
            control.cancel()
            return Feedback("stop")

        profile = replace(self.profile, finish_checks=(FinishCheck("stop", stop),))
        result = profile.build().run(self.task, control=control)
        self.assertEqual((result.status, result.answer), ("cancelled", None))
