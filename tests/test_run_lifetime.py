"""One control owner per tree, one service lookup lifetime per mount."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest

from arcloom import Plugin, Profile, RunControl, ToolAccess, TreeLimits
from arcloom.contracts import Reply, Task


TASK = Task("run", "hello")


class Echo:
    name = "echo"

    def step(self, run, stage):
        return Reply(run.task.request)


class RootLifetimeTests(unittest.TestCase):
    def test_second_root_is_rejected_before_setup_and_cannot_signal_completion(self):
        entered, release = Event(), Event()
        control = RunControl()
        setups = []

        def setup(ctx):
            setups.append("installed")
            if len(setups) == 1:
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("did not release setup")

        host = Profile("echo", strategy=Echo(), plugins=(Plugin("p", "1", setup),)).build()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(host.run, TASK, control=control)
            try:
                self.assertTrue(entered.wait(10))
                with self.assertRaisesRegex(ValueError, "active"):
                    host.run(TASK, control=control)
                self.assertEqual(setups, ["installed"])
                self.assertFalse(control.stopped.is_set())
                self.assertIsNone(control.outcome)
                self.assertTrue(control.cancel())
            finally:
                release.set()
            self.assertEqual(future.result().status, "cancelled")
        self.assertEqual(control.outcome, "cancelled")
        with self.assertRaisesRegex(ValueError, "completed"):
            host.run(TASK, control=control)

    def test_child_does_not_acknowledge_and_cleanup_precedes_stop(self):
        seen = []
        signal = RunControl()
        child = Profile("child", strategy=Echo(), access=ToolAccess(allow=()))

        class Parent:
            name = "parent"

            def step(self, run, stage):
                run.delegate(child, TASK)
                seen.append(signal.stopped.is_set())
                return Reply("ok")

        def setup(ctx):
            ctx.on_close(lambda: seen.append(signal.stopped.is_set()))

        host = Profile("root", strategy=Parent(), plugins=(Plugin("p", "1", setup),), tree_limits=TreeLimits())
        host.build().run(TASK, control=signal)
        self.assertEqual(seen, [False, False])
        self.assertTrue(signal.stopped.is_set())

    def test_cancel_before_claim_and_cleanup_error(self):
        signal = RunControl()
        signal.cancel()
        Profile("p", strategy=Echo()).build().run(TASK, control=signal)
        self.assertEqual(signal.outcome, "cancelled")

        def fail():
            raise RuntimeError("cleanup")

        plugin = Plugin("fail", "1", lambda ctx: ctx.on_close(fail))
        signal = RunControl()
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            Profile("p", strategy=Echo(), plugins=(plugin,)).build().run(TASK, control=signal)
        self.assertTrue(signal.stopped.is_set())
        self.assertEqual(signal.outcome, "component_error")


class PluginLifetimeTests(unittest.TestCase):
    def test_retained_context_expires_on_success_and_partial_setup(self):
        key = "query@1"
        contexts, closed = [], []

        def provide(ctx):
            ctx.on_close(lambda: closed.append("provider"))
            ctx.provide(key, "service")

        def consume(ctx):
            contexts.append(ctx)
            ctx.on_close(lambda: closed.append(ctx.require(key)))
            if fail:
                raise ValueError("setup")

        plugins = (Plugin("a", "1", provide, provides=(key,)),
                   Plugin("b", "1", consume, requires=(key,)))
        host = Profile("sample", plugins=plugins, strategy=Echo()).build()
        for fail in (False, True):
            with self.subTest(fail=fail):
                if fail:
                    with self.assertRaisesRegex(ValueError, "setup"):
                        host.run(TASK)
                else:
                    host.run(TASK)
                self.assertEqual(closed[-2:], ["service", "provider"])
                with self.assertRaisesRegex(RuntimeError, "closed"):
                    contexts[-1].require(key)
