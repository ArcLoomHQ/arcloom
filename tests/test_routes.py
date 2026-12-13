import unittest

from arcloom import Profile
from arcloom.contracts import ContextPlan, Decision, Limits, ModelFailure, Reply, Task


class RouteTests(unittest.TestCase):
    def test_reprepare_each_attempt_and_enforce_limits(self):
        seen = []

        class Policy:
            name = "check"

            def prepare(self, context, *, model, run_id):
                seen.append(model.name)
                return ContextPlan(context, {})

        class Candidate:
            def __init__(self, name):
                self.name = name

            def decide(self, context):
                if self.name == "one":
                    raise ModelFailure("request_timeout")
                return Decision(Reply("ok"))

        class Route:
            name = "route"

            def candidates(self, task):
                return (Candidate("one"), Candidate("two"))

            def retryable(self, failure):
                return str(failure) == "request_timeout"

        for steps, expected in ((1, "step_limit"), (2, "completed")):
            seen.clear()
            profile = Profile("route", Route(), limits=Limits(steps=steps), context_policy=Policy())
            result = profile.build().run(Task("a", "x"))
            self.assertEqual((result.status, result.steps), (expected, steps))
            self.assertEqual(seen, ["one", "two"][:steps])
