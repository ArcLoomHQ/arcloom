"""The untrusted decision surface receives only value objects, never a Run."""

import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import unittest
from unittest.mock import patch

from arcloom import Managed, Plugin, Profile, RunControl, current_control
from arcloom.contracts import Feedback, FinishCheck, Limits, Task
from arcloom.control import RunStopped
from arcloom.managed import Service
from arcloom.ports import Call, Driver, Finish, Value, View, Wait


KEY = "text.trim@1"
TASK = Task("id", "  hello  ", "host-instructions")


def allow(*args):
    return True


def choose(view):
    if view.phase == "start":
        return Call(KEY, view.request, "result")
    return Finish(view.previous.text)


DRIVER = Driver("trim", "1", (KEY,), (), choose)
SERVICE = Service(KEY, lambda run, text: Value("clean", text.strip()))


def bind(driver=DRIVER, services=(SERVICE,), **options):
    options.setdefault("deliver", allow)
    return Managed(driver, services, scope="example-user", policy="host@1", **options)


def execute(strategy, *, trace=None, authorize=allow, **options):
    return Profile("demo", strategy=strategy, **options).build(trace).run(
        TASK, control=RunControl(authorize=authorize))


class ManagedTests(unittest.TestCase):
    def test_projected_view_and_saved_context_have_no_control(self):
        private = contextvars.ContextVar("private", default=None)
        views, delayed, events = [], [], []

        def advance(view):
            self.assertIsNone(current_control())
            self.assertIsNone(private.get())
            delayed.append(contextvars.copy_context())
            views.append(view)
            return choose(view)

        def read(run, arg):
            self.assertIs(current_control(), run.control)
            self.assertEqual(private.get(), "private-credential")
            return Value("ref", "restricted-output")

        token = private.set("private-credential")
        try:
            strategy = bind(replace(DRIVER, advance=advance), [Service(KEY, read)],
                            project=lambda task: "public-request")
            result = execute(strategy, trace=events.append)
            self.assertEqual(private.get(), "private-credential")
        finally:
            private.reset(token)
        self.assertEqual(views, [View("public-request", "start"),
                                 View("public-request", "result", Value("ref", "restricted-output"))])
        self.assertTrue(all(ctx.run(current_control) is None for ctx in delayed))
        self.assertEqual((result.answer, result.strategy_steps, result.steps, result.tool_calls),
                         ("restricted-output", 2, 0, 0))
        self.assertEqual([e.kind for e in events if e.kind.startswith("service_")],
                         ["service_requested", "service_completed"])
        for marker in ("public-request", "private-credential", "host-instructions", "restricted-output",
                       "example-user"):
            self.assertNotIn(marker, str(events))

    def test_entry_point_selection(self):
        with patch("arcloom.managed.load_entry_point", return_value=DRIVER) as loader:
            self.assertEqual(execute(bind("trim")).answer, "hello")
            loader.assert_called_once_with("arcloom.drivers", "trim")

    def test_invalid_declarations_fail_before_execution(self):
        for bad in (replace(DRIVER, api=True), replace(DRIVER, api=2),
                    replace(DRIVER, requires=("missing@1",)),
                    replace(DRIVER, requires=("unknown",)),
                    replace(DRIVER, requires=(KEY, KEY)), replace(DRIVER, signals=("review",))):
            with self.subTest(driver=bad), self.assertRaises(ValueError):
                bind(bad)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            bind(services=(SERVICE, SERVICE))
        with self.assertRaises(ValueError):
            bind(services=[replace(SERVICE, invoke=None)])
        with self.assertRaises(ValueError):
            bind(replace(DRIVER, signals=("review",)), allowed_signals=("review",))
        with self.assertRaises(ValueError):
            bind(deliver=None)

    def test_only_explicitly_declared_and_approved_services_execute(self):
        calls = []
        counted = replace(SERVICE, invoke=lambda run, value: calls.append(1))
        host = bind(services=[counted])
        for authorize in (None, lambda *_: False, lambda *_: 1):
            self.assertEqual(execute(host, authorize=authorize).status, "service_denied")
        self.assertEqual(execute(bind(replace(DRIVER, requires=()), [counted])).status, "undeclared_service")
        self.assertFalse(calls)

    def test_recheck_after_trace_and_before_revealing_the_previous_value(self):
        for boundary, expected in (("service_requested", 0), ("service_completed", 1)):
            views, calls = [], []
            granted = {KEY}

            def trace(event):
                if event.kind == boundary:
                    granted.clear()

            driver = replace(DRIVER, advance=lambda view: views.append(view) or choose(view))
            service = replace(SERVICE, invoke=lambda run, text: calls.append(text) or Value("ref", "hidden"))
            result = execute(bind(driver, [service]), trace=trace, authorize=lambda _, name: name in granted)
            self.assertEqual((result.status, result.answer), ("service_denied", None))
            self.assertEqual((len(views), len(calls)), (1, expected))

    def test_transitive_revocation_and_delivery_race(self):
        second = Service("second@1", lambda run, text: Value("out", text))

        def advance(view):
            if view.phase == "result":
                return Call(second.key, view.previous.text, "return")
            return choose(view)

        def deliver(*args):
            grants.remove(KEY)
            return True

        grants = {KEY, second.key}
        driver = replace(DRIVER, requires=(KEY, second.key), advance=advance)
        result = execute(bind(driver, [SERVICE, second], deliver=deliver),
                         authorize=lambda _, k: k in grants)
        self.assertEqual((result.status, result.answer), ("service_denied", None))

    def test_delivery_and_finish_checks_are_independent(self):
        for denied in (False, 1, None):
            result = execute(bind(deliver=lambda *_: denied))
            self.assertEqual((result.status, result.answer), ("delivery_denied", None))
        guessing = Driver("guess", "1", (), (), lambda view: Finish("guess"))
        gate = FinishCheck("evidence", lambda state, reply: Feedback("not verified"))
        result = execute(bind(guessing), finish_checks=(gate,), limits=Limits(strategy_steps=2))
        self.assertEqual((result.status, result.answer), ("strategy_step_limit", None))

    def test_plain_data_and_complete_intents_only(self):
        for obj in (None, Finish({}), Wait("other", "next"), Call(KEY, object(), "next"),
                    Call(KEY, "a", " "), Call(KEY, "a", "private text"), {"service": KEY}):
            driver = replace(DRIVER, advance=lambda view: obj)
            result = execute(bind(driver))
            self.assertIn(result.status, {"invalid_intent", "undeclared_signal"})
        self.assertEqual(execute(bind(project=lambda task: task)).status, "invalid_projection")
        leak = Service(KEY, lambda run, text: Value("unsafe", run))
        self.assertEqual(execute(bind(services=[leak])).status, "invalid_service_result")

    def test_driver_cannot_return_a_terminal_status_by_raising(self):
        def stop(view):
            raise RunStopped("completed")
        self.assertEqual(execute(bind(replace(DRIVER, advance=stop))).status, "invalid_intent")

    def test_cancel_and_error_cleanup(self):
        closed = []

        def install(ctx):
            ctx.on_close(lambda: closed.append("closed"))

        plugin = Plugin("resource", "1", install)
        service = replace(SERVICE, invoke=lambda run, value: self.fail("dispatched"))
        control = RunControl(authorize=allow)

        def trace(event):
            if event.kind == "service_requested":
                control.cancel()

        profile = Profile("test", strategy=bind(services=[service]), plugins=(plugin,))
        result = profile.build(trace).run(TASK, control=control)
        self.assertEqual(result.status, "cancelled")
        self.assertTrue(control.stopped.is_set())

        def broken(run, value):
            raise RuntimeError("failure")

        events = []
        with self.assertRaisesRegex(RuntimeError, "failure"):
            execute(bind(services=[Service(KEY, broken)]), trace=events.append, plugins=(plugin,))
        self.assertEqual(closed, ["closed", "closed"])
        self.assertEqual(events[-1].details["status"], "component_error")
        self.assertIn("service_failed", [e.kind for e in events])

    def test_reject_async_callbacks_and_deferred_work(self):
        async def later(view):
            self.fail("not a synchronous action")
        with self.assertRaises(ValueError):
            bind(replace(DRIVER, advance=later))
        wrapped = replace(DRIVER, advance=lambda view: later(view))
        self.assertEqual(execute(bind(wrapped)).status, "invalid_intent")
        calls = []

        async def check_late_callback():
            def schedule(view):
                asyncio.get_running_loop().call_soon(lambda: calls.append(current_control()))
                return Finish("ok")
            self.assertEqual(execute(bind(replace(DRIVER, advance=schedule))).answer, "ok")
            await asyncio.sleep(0)

        asyncio.run(check_late_callback())
        self.assertEqual(calls, [None])

    def test_one_shared_strategy_keeps_views_per_run(self):
        host = Profile("demo", strategy=bind()).build()

        def submit(n):
            return host.run(Task(str(n), " " + str(n)), control=RunControl(authorize=allow))

        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(submit, range(24)))
        self.assertEqual([r.answer for r in results], [str(i) for i in range(24)])
        self.assertEqual(len({r.run_id for r in results}), 24)
