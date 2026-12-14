"""Account implementations can participate without loading the bundled ledger."""

from contextlib import contextmanager
import unittest

from arcloom import Profile, RunControl
from arcloom.contracts import Decision, Reply, Task, Tool, ToolCall, ToolSpec


class AccountTests(unittest.TestCase):
    def test_external_account_gets_one_ticket_per_attempt_and_final_usage(self):
        events = []

        class External:
            deadline = None

            @contextmanager
            def reserve(self, kind, name):
                events.append((kind, name))
                try:
                    yield self
                finally:
                    events.append("settle")

            def dispatch(self):
                events.append("sent")

            def usage(self, *counts):
                events.append(counts)

            def report(self):
                return {"slots": 3, "services": {"internal": True}}

        class Model:
            name = "stub"

            def decide(self, view):
                if not view.history:
                    return Decision(ToolCall("read", {}), 3, 2)
                return Decision(Reply("done"), 6, 1)

        trace = []
        tool = Tool(ToolSpec("read", "", ()), "1", lambda args, inv: {}, effect="read")
        host = Profile("demo", Model(), (tool,)).build(trace.append)
        result = host.run(Task("t", "go"), control=RunControl(account=External()))
        self.assertEqual((result.status, result.steps, result.tool_calls), ("completed", 2, 1))
        self.assertEqual(events, [("model", "stub"), "sent", (3, 2), "settle",
                                  ("tool", "read"), "sent", "settle",
                                  ("model", "stub"), "sent", (6, 1), "settle"])
        self.assertEqual(trace[-1].details["quota"], {"slots": 3})
