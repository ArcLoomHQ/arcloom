from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
import unittest

from arcloom import DriverCapabilities, Plugin, Profile, Stage
from arcloom.contracts import Reply, Task
from arcloom.host import StrategyFactory


TASK = Task("one", "count")


class Counter:
    name = "counter@1"

    def __init__(self):
        self.calls = 0

    def step(self, run, stage):
        self.calls += 1
        if stage.name == "start":
            return Stage("answer", self.calls)
        return Reply(f"{stage.data}/{self.calls}")


class FactoryTests(unittest.TestCase):
    def test_one_instance_per_execution_existing_instance_still_shared(self):
        direct = Profile("app", strategy=Counter())
        host = direct.build()
        self.assertEqual([host.run(TASK).answer for _ in range(2)], ["1/2", "3/4"])
        isolated = replace(direct, strategy=StrategyFactory(Counter.name, Counter))
        host = isolated.build()
        self.assertNotEqual(host.fingerprint, direct.build().fingerprint)
        self.assertEqual([host.run(TASK).answer for _ in range(2)], ["1/2", "1/2"])
        points = []
        host.run(TASK, on_checkpoint=points.append)
        # Only the saved stage survives recovery. Instance counters are transient.
        self.assertEqual(isolated.build().run(TASK, resume=points[-1]).answer, "1/1")

    def test_concurrent_roots_do_not_share_strategy_state(self):
        barrier = Barrier(2, timeout=5)

        class Parallel(Counter):
            def step(self, run, stage):
                barrier.wait()
                return super().step(run, stage)

        host = Profile("app", strategy=StrategyFactory(Counter.name, Parallel)).build()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(host.run, (TASK, Task("two", "count"))))
        self.assertEqual([result.answer for result in results], ["1/2", "1/2"])

    def test_mismatches_close_registered_plugins_before_propagating(self):
        closed = []
        plugin = Plugin("fixture", "1", lambda ctx: ctx.on_close(lambda: closed.append(True)))
        for factory in (StrategyFactory("wrong", Counter),
                        StrategyFactory(Counter.name, Counter, DriverCapabilities(tool_batches=True))):
            with self.assertRaisesRegex(ValueError, "declaration"):
                Profile("app", strategy=factory, plugins=(plugin,)).build().run(TASK)
        self.assertEqual(closed, [True, True])

    def test_mutating_the_input_collection_cannot_install_new_plugins(self):
        plugins = []
        profile = Profile("app", strategy=Counter(), plugins=plugins)
        plugins.append(Plugin("late", "1", lambda ctx: self.fail()))
        self.assertEqual(profile.plugins, ())
        self.assertEqual(profile.build().run(TASK).answer, "1/2")
