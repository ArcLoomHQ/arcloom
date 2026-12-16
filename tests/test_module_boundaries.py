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
        from arcloom.shared.attempts import measure_attempt

        with measure_attempt() as parent:
            with measure_attempt() as child:
                record_transport("a" * 32, transfer_ms=3)
            record_transport("b" * 32, transfer_ms=4)
        self.assertEqual((parent["transfer_ms"], child["transfer_ms"]), (4, 3))
