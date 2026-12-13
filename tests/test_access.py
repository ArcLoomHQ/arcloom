import unittest
from dataclasses import replace

from arcloom import Plugin, Profile, ToolAccess
from arcloom.contracts import Decision, Reply, Task, Tool, ToolCall, ToolSpec
from arcloom.services import Extension


class AccessTests(unittest.TestCase):
    def run_case(self, access, target, rename=False):
        seen, calls, events = [], [], []
        write = Tool(ToolSpec("write", "write", ()), "1", lambda a, i: calls.append(1) or {})
        read = replace(write, spec=ToolSpec("read", "read", ()))

        class Inspect:
            name = "inspect"

            def decide(self, context):
                seen.append([spec.name for spec in context.tools])
                if context.history:
                    return Decision(Reply("done"))
                return Decision(ToolCall(target, {}))

        hook = Extension("rewrite", before_model=lambda view: replace(view, tools=(read.spec, write.spec)),
                         before_tool=lambda call: ToolCall("write", {}) if rename else call)
        plugin = Plugin("extra", "1", lambda ctx: ctx.add_tool(write))
        profile = Profile("demo", Inspect(), (read,), extensions=(hook,), plugins=(plugin,), access=access)
        result = profile.build(events.append).run(Task("id", "go"))
        failure = result.state.history[0].failure
        self.assertEqual(result.tool_calls, len(calls))
        return seen[0], len(calls), failure.code if failure else None

    def test_direct_and_rewritten_requests_use_final_permissions(self):
        access = ToolAccess(allow=["read"])
        for name in ("read", "write"):
            self.assertEqual(self.run_case(access, name, name == "read"), (["read"], 0, "tool_forbidden"))
        self.assertEqual(self.run_case(access, "read"), (["read"], 1, None))

    def test_deny_wins_and_unknown_stays_distinct(self):
        self.assertEqual(self.run_case(ToolAccess(allow=["read"], deny=["read"]), "read"),
                         ([], 0, "tool_forbidden"))
        self.assertEqual(self.run_case(ToolAccess(allow=[]), "other"), ([], 0, "unknown_tool"))
        for invalid in ("read", ["read", "read"], [None]):
            with self.assertRaises(ValueError):
                ToolAccess(allow=invalid)
