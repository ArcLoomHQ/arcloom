import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from arcloom import Plugin, Profile
from arcloom.contracts import Decision, FinishCheck, Reply, Task, Tool, ToolCall, ToolSpec
from arcloom.services import Extension


class LookupModel:
    name = "lookup@1"

    def decide(self, context):
        if not context.history:
            if "lookup" not in {tool.name for tool in context.tools}:
                raise AssertionError("Contributed tool was missing from model context")
            return Decision(ToolCall("lookup", {}))
        return Decision(Reply(context.history[-1].result["answer"]))


BASE_PROFILE = Profile("test", LookupModel(), (
    Tool(ToolSpec("lookup", "Read a value", ()), "1", lambda args, invocation: {"answer": "ok"}),
))


class PluginTests(unittest.TestCase):
    def test_service_dependency_adds_capabilities_and_closes_each_run(self):
        lifecycle = []
        events = []

        def start_provider(ctx):
            lifecycle.append("open provider")
            ctx.on_close(lambda: lifecycle.append("close provider"))
            ctx.provide("policy.search@1", lambda: "30 days")

        def start_consumer(ctx):
            lifecycle.append("open consumer")
            ctx.on_close(lambda: lifecycle.append("close consumer"))
            lookup = ctx.require("policy.search@1")
            spec = ToolSpec("lookup", "Find the policy", ())
            ctx.add_tool(Tool(spec, "1", lambda args, invocation: {"answer": lookup()}))
            ctx.add_extension(Extension("context@1", before_model=lambda context: context))
            ctx.add_finish_check(FinishCheck("check@1", lambda state, reply: None))

        consumer = Plugin("lookup", "0.3", start_consumer, requires=("policy.search@1",))
        provider = Plugin("policy", "2.0", start_provider, provides=("policy.search@1",))
        profile = Profile("test", LookupModel(), (), plugins=(consumer, provider))
        harness = profile.build(trace=events.append)
        for _ in range(2):
            self.assertEqual(harness.run(Task("id", "question")).answer, "30 days")
        self.assertEqual(lifecycle, ["open provider", "open consumer", "close consumer", "close provider"] * 2)
        self.assertEqual([item["name"] for item in events[0].details["plugins"]], ["policy", "lookup"])
        ready = next(event for event in events if event.kind == "plugins_ready")
        self.assertEqual(ready.details, {
            "tools": {"lookup": "1"}, "extensions": ["context@1"], "finish_checks": ["check@1"],
        })
        self.assertEqual(harness.tools, {})

    def test_invalid_graphs_fail_before_setup(self):
        setup = Mock()
        provider = Plugin("provider", "1", setup, provides=("lookup@1",))
        consumer = Plugin("consumer", "1", setup, requires=("lookup@1",))
        bad_graphs = (
            ((consumer,), "missing services"),
            ((replace(consumer, requires=("lookup@2",)), provider), "lookup@2"),
            ((provider, provider), "Duplicate plugin name"),
            ((provider, replace(provider, name="other")), "Conflicting providers"),
            ((replace(provider, requires=("result@1",)), replace(consumer, provides=("result@1",))), "cycle"),
            ((replace(consumer, api_version=9),), "unsupported plugin API"),
            ((replace(consumer, requires=("no-version",)),), "versioned service key"),
        )
        for plugins, expected in bad_graphs:
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
                replace(BASE_PROFILE, plugins=plugins).build()
        setup.assert_not_called()

    def test_partial_setup_releases_resources_and_reports_failure(self):
        closed = []

        def provider(ctx):
            ctx.on_close(lambda: closed.append("provider"))
            ctx.provide("a@1", object())

        def broken(ctx):
            ctx.on_close(lambda: closed.append("consumer"))
            raise RuntimeError("invalid configuration")

        plugins = (
            Plugin("provider", "1", provider, provides=("a@1",)),
            Plugin("consumer", "1", broken, requires=("a@1",)),
        )
        events = []
        harness = replace(BASE_PROFILE, plugins=plugins).build(events.append)
        with self.assertRaisesRegex(RuntimeError, "invalid configuration"):
            harness.run(Task("id", "question"))
        self.assertEqual(closed, ["consumer", "provider"])
        self.assertEqual(events[-1].details["status"], "component_error")

    def test_plugin_registration_contract_is_enforced(self):
        cases = (
            (Plugin("p", "1", lambda ctx: None, provides=("a@1",)), "did not provide"),
            (Plugin("p", "1", lambda ctx: ctx.provide("a@1", 1)), "did not declare"),
            (Plugin("p", "1", lambda ctx: ctx.require("a@1")), "did not declare"),
            (Plugin("p", "1", lambda ctx: ctx.add_tool(BASE_PROFILE.tools[0])), "Duplicate tool"),
        )
        for plugin, error in cases:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                replace(BASE_PROFILE, plugins=(plugin,)).build().run(Task("id", "question"))

    def test_cleanup_after_model_exception_and_budget_exhaustion(self):
        closed = Mock()
        plugin = Plugin("fixture", "1", lambda ctx: ctx.on_close(closed))
        profile = replace(BASE_PROFILE, plugins=(plugin,))
        model = Mock(name="failing_model")
        model.decide.side_effect = RuntimeError("model broken")
        with self.assertRaisesRegex(RuntimeError, "model broken"):
            replace(profile, model=model).build().run(Task("id", "test"))
        self.assertEqual(closed.call_count, 1)
        short = replace(profile, limits=replace(profile.limits, steps=1))
        self.assertEqual(short.build().run(Task("id", "Read a value")).status, "step_limit")
        self.assertEqual(closed.call_count, 2)

    def test_entry_point_selection_loads_only_the_named_plugin(self):
        plugin = Plugin("fixture", "1", lambda ctx: None)
        with patch("arcloom.plugins.load_entry_point", return_value=plugin) as loader:
            harness = replace(BASE_PROFILE, plugins=("fixture-entry",)).build()
        loader.assert_called_once_with("arcloom.plugins", "fixture-entry")
        self.assertEqual(harness.plugins, (plugin,))
