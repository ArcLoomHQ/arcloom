"""Old public paths must still select the same contracts after a module split."""

import unittest


class ModuleBoundaryTests(unittest.TestCase):
    def test_runtime_facade_and_checkpoint_tags_stay_compatible(self):
        from arcloom import Checkpoint, Harness, Run, Stage, execution, runtime

        self.assertIs(Harness, runtime.Harness)
        self.assertIs(Run, runtime.Run)
        self.assertIs(Run, execution.Run)
        self.assertEqual(Checkpoint.__module__, "arcloom.contracts")
        self.assertEqual(Stage.__module__, "arcloom.strategies")

    def test_tool_validation_has_one_implementation(self):
        from arcloom import runtime, tool_calls

        self.assertIs(runtime.valid_arguments, tool_calls.valid_arguments)

    def test_control_imports_keep_one_signal_and_one_tree_ledger(self):
        from arcloom import RunControl, TreeLimits, current_control
        from arcloom import budget, control, signals

        self.assertIs(control.TreeBudget, budget.TreeBudget)
        self.assertIs(TreeLimits, budget.TreeLimits)
        self.assertIs(control.RunStopped, signals.RunStopped)
        signal = RunControl()
        with control.activate(signal):
            self.assertIs(signals.current_control(), signal)
            self.assertIs(current_control(), signal)
        self.assertIsNone(current_control())

    def test_transport_hooks_share_the_current_attempt_across_imports(self):
        from arcloom.control import record_transport
        from arcloom.timing import measure_attempt

        with measure_attempt() as parent:
            with measure_attempt() as child:
                record_transport("a" * 32, transfer_ms=3)
            record_transport("b" * 32, transfer_ms=4)
        self.assertEqual((parent["transfer_ms"], child["transfer_ms"]), (4, 3))

    def test_transport_failure_restores_the_outer_recording(self):
        from arcloom import control, timing

        self.assertIs(control.measure_attempt, timing.measure_attempt)
        self.assertIs(control.record_transport, timing.record_transport)
        with control.measure_attempt() as outer:
            with self.assertRaises(ValueError):
                with timing.measure_attempt() as invalid:
                    control.record_transport("a" * 32, transfer_ms=-1)
            timing.record_transport("b" * 32, transfer_ms=5)
        control.record_transport("c" * 32, transfer_ms=7)
        self.assertEqual(outer, {"request_id": "b" * 32, "transfer_ms": 5})
        self.assertNotIn("transfer_ms", invalid)
