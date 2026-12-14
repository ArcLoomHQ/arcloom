from unittest import TestCase
from arcloom import Profile, RunControl, ToolAccess
from arcloom.catalog import Catalog, Entry
from arcloom.contracts import Decision, Reply, Task, ToolCall, ToolSpec


class CatalogTests(TestCase):
    def test_thousand_entries_only_open_one_per_run(self):
        log = []

        def provider(stack):
            log.append("open")
            stack.callback(log.append, "close")
            return lambda args, inv: {"ok": True}

        entries = [Entry(ToolSpec(f"read{i:04}", "find", ()), "1", provider, "read")
                   for i in range(1000)]
        catalog = Catalog(*entries)
        specs = [item.spec for item in entries]
        self.assertEqual(catalog.page(specs, "find", offset=996, limit=2), (("read0996", "read0997"), 998))
        self.assertEqual(catalog.page(specs, "find", offset=998, limit=2)[1], None)

        class Reader:
            name = "reader"

            def decide(self, ctx):
                if len(ctx.history) == 3:
                    return Decision(Reply("ok"))
                return Decision(ToolCall("read0001" if ctx.history else "read0000", {}))

        profile = Profile("demo", Reader(), access=ToolAccess(deny=("read0000",)), plugins=(catalog.plugin(),))
        for _ in range(2):
            control = RunControl(select_tools=lambda task, specs: catalog.page(specs, task.request, limit=1)[0])
            result = profile.build().run(Task("t", "find"), control=control)
            self.assertEqual(result.tool_calls, 2)
            self.assertEqual(result.state.history[0].failure.code, "tool_forbidden")
        self.assertEqual(log, ["open", "close"] * 2)

    def test_revoke_before_first_open(self):
        def provider(stack):
            self.fail("must not load")

        class Reader:
            name = "reader"

            def decide(self, ctx):
                return Decision(Reply("ok") if ctx.history else ToolCall("read", {}))

        catalog = Catalog(Entry(ToolSpec("read", "", ()), "1", provider))
        control = RunControl(authorize=lambda kind, obj: kind != "tool" or not revoked)

        def trace(event):
            if event.kind == "tool_started":
                revoked.append(True)

        revoked = []
        result = Profile("p", Reader(), plugins=(catalog.plugin(),)).build(trace).run(
            Task("t", "find"), control=control)
        self.assertEqual(result.tool_calls, 0)
        self.assertTrue(revoked)
