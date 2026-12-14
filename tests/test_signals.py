import unittest
from arcloom import Profile, RunControl
from arcloom.contracts import Task, Reply, Decision, Limits


class Signals(unittest.TestCase):
    def test_known_sources(self):
        class Caller:
            name = "s"
            def decide(self, ctx):
                signal.cancel(source=source)
                return Decision(Reply("ignored"))
        for source in ("user","parent","shutdown"):
            signal = RunControl()
            events = []
            profile = Profile("check", Caller())
            profile.build(events.append).run(Task("t","go"),control=signal)
            stop = events[-1].details
            self.assertEqual((stop["stop_source"],stop["boundary"]),(source,"model"))

    def test_budget_and_attempts(self):
        class Repeat:
            name = "s"
            def run(self, session):
                session.decide()
                return session.decide()
        class Model:
            name = "m"
            def decide(self, ctx):
                return Decision(Reply("ok"))
        events = []
        Profile("check", Model(), loop=Repeat(),limits=Limits(steps=1)).build(events.append).run(Task("t","go"))
        self.assertEqual(events[-1].details["stop_source"],"budget")
