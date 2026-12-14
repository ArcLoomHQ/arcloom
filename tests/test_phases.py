import unittest

from arcloom import Profile, RunControl
from arcloom.contracts import Decision, ModelFailure, Reply, Task
from arcloom.control import record_transport


class Phases(unittest.TestCase):
    def test_trace_phases_reset_between_attempts(self):
        class Client:
            name = "fake"
            failed = False

            def decide(self, view):
                if not self.failed:
                    self.failed = True
                    record_transport("a" * 32, connect_ms=3)
                    raise ModelFailure("failed")
                return Decision(Reply("ok"))

        events = []
        host = Profile("probe", Client()).build(events.append)
        host.run(Task("a", "go"), control=RunControl(queue_ms=8))
        self.assertEqual(events[0].details["queue_ms"], 8)
        self.assertGreaterEqual(events[-1].details["cleanup_ms"], 0)
        failure = next(row for row in events if row.kind == "model_failed")
        self.assertEqual(failure.details["connect_ms"], 3)
        events.clear()
        host.run(Task("a", "go"))
        ok = next(row for row in events if row.kind == "model_decided")
        self.assertNotIn("request_id", ok.details)
        with self.assertRaises(ValueError):
            RunControl(queue_ms=-1)
