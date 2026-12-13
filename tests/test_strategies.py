import unittest
from unittest.mock import patch

from arcloom import Harness, Plugin, Profile, Stage
from arcloom.contracts import Decision, Feedback, FinishCheck, Limits, Reply, Task
from arcloom.loops import ToolLoop


class Normalize:
    name = "normalize@1"

    def step(self, session, stage):
        if stage.name == "start":
            return Stage("render", session.task.request.strip())
        return Reply(stage.data.upper())


class StrategyTests(unittest.TestCase):
    def test_named_strategy_is_resolved_at_build_time(self):
        with patch("arcloom.strategies.load_entry_point", return_value=Normalize()) as loader:
            host = Profile("plain", strategy="normalize").build()
        loader.assert_called_once_with("arcloom.strategies", "normalize")
        self.assertEqual(host.run(Task("example", "abc")).answer, "ABC")
        with patch("arcloom.strategies.load_entry_point", return_value=Normalize):
            with self.assertRaisesRegex(ValueError, "strategy instance"):
                Profile("plain", strategy="normalize").build()

    def test_plain_python_stages_are_local_to_one_run(self):
        events = []
        host = Profile("plain", strategy=Normalize()).build(events.append)
        for text in ("  alpha ", "beta"):
            events.clear()
            result = host.run(Task("example", text))
            self.assertEqual(result.answer, text.strip().upper())
            self.assertEqual((result.strategy_steps, result.steps, result.tool_calls), (2, 0, 0))
            self.assertEqual(result.state.history, ())
            self.assertIsNone(events[0].details["model"])
            self.assertEqual(events[0].details["strategy"], "normalize@1")
            stages = [event.details["stage"] for event in events if event.kind == "strategy_step"]
            self.assertEqual(stages, ["start", "render"])
            self.assertNotIn(text.strip(), str(events))

    def test_strategy_budget_stops_a_cycle_and_releases_plugins(self):
        closed = []

        class Repeat:
            name = "repeat"

            def step(self, session, stage):
                return stage

        def setup(ctx):
            ctx.on_close(lambda: closed.append(True))

        events = []
        host = Harness(
            strategy=Repeat(), limits=Limits(strategy_steps=2), trace=events.append,
            plugins=(Plugin("resource", "1", setup),),
        )
        result = host.run(Task("loop", "repeat"))
        self.assertEqual((result.status, result.strategy_steps), ("strategy_step_limit", 2))
        self.assertEqual(events[-1].details["status"], "strategy_step_limit")
        self.assertEqual(events[-1].details["strategy_steps"], 2)
        self.assertEqual(closed, [True])

    def test_finish_rejection_repeats_the_current_stage_with_feedback(self):
        class Revise(Normalize):
            def step(self, session, stage):
                if session.state.history:
                    return Reply(stage.data[:1])
                return super().step(session, stage)

        def check(state, reply):
            if len(reply.text) > 1:
                return Feedback("Use the first character")

        host = Harness(strategy=Revise(), finish_checks=(FinishCheck("length", check),))
        result = host.run(Task("short", "abc"))
        self.assertEqual((result.answer, result.strategy_steps), ("a", 3))
        self.assertEqual(result.state.history, (Feedback("Use the first character"),))

    def test_model_budget_and_per_call_feedback_are_independent_of_stages(self):
        seen = []

        class Draft:
            name = "draft"

            def decide(self, context):
                seen.append(context.history)
                return Decision(Reply("ok"))

        class Review:
            name = "review"

            def step(self, session, stage):
                if stage.name == "start":
                    session.decide(feedback=Feedback("Draft"))
                    return Stage("check")
                return session.decide()

        task = Task("review", "text")
        result = Harness(Draft(), strategy=Review(), limits=Limits(steps=1)).run(task)
        self.assertEqual((result.status, result.steps, result.strategy_steps), ("step_limit", 1, 2))
        seen.clear()
        result = Harness(Draft(), strategy=Review()).run(task)
        self.assertEqual(seen, [(Feedback("Draft"),), ()])
        self.assertEqual(result.state.history, ())

    def test_invalid_configuration_and_missing_model_are_explicit(self):
        with self.assertRaisesRegex(ValueError, "loop.*strategy"):
            Harness(loop=ToolLoop(), strategy=Normalize())
        with self.assertRaisesRegex(ValueError, "model"):
            Profile("empty").build()
        with self.assertRaisesRegex(ValueError, "positive"):
            Limits(strategy_steps=0)
        with self.assertRaisesRegex(ValueError, "model"):
            Harness(loop=ToolLoop()).run(Task("missing", "model"))

    def test_invalid_step_result_is_a_traced_component_error(self):
        class Broken:
            name = "broken"

            def step(self, session, stage):
                return None

        events = []
        with self.assertRaisesRegex(TypeError, "Stage.*Reply"):
            Harness(strategy=Broken(), trace=events.append).run(Task("bad", "step"))
        self.assertEqual(events[-1].details["status"], "component_error")
