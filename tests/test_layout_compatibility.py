"""Freeze representative 0.1.18 wire identities before changing the source layout."""

import pickle
import unittest

from arcloom import Managed, Profile, Stage, ToolAccess, TreeLimits
from arcloom.loops import ToolLoop
from arcloom.ports import Driver, Finish


class LayoutCompatibilityTests(unittest.TestCase):
    def test_control_and_observation_paths_share_live_state(self):
        from arcloom import RunControl, current_control
        from arcloom.control.signals import activate
        from arcloom.control import record_transport
        from arcloom.observability import measure_attempt
        from arcloom.timing import record_transport as previous

        signal = RunControl()
        with activate(signal), measure_attempt() as phases:
            self.assertIs(current_control(), signal)
            self.assertIs(record_transport, previous)
            record_transport("a" * 32, connect_ms=1)
        self.assertEqual(phases["connect_ms"], 1)

    def test_driver_and_plugin_contracts_have_one_identity(self):
        from arcloom import DriverCapabilities, Plugin
        from arcloom.drivers import DriverCapabilities as Capabilities, Stage as DriverStage
        from arcloom.extensions import Plugin as ExtensionPlugin
        from arcloom.plugins import Plugin as LegacyPlugin
        self.assertIs(DriverCapabilities, Capabilities)
        self.assertIs(Stage, DriverStage)
        self.assertIs(ExtensionPlugin, LegacyPlugin)
        self.assertIs(Plugin, LegacyPlugin)

    def test_legacy_checkpoint_tags_resolve_to_the_public_types(self):
        self.assertEqual(Stage.__module__, "arcloom.strategies")
        self.assertEqual(ToolLoop.__module__, "arcloom.loops")
        self.assertEqual(Managed.__module__, "arcloom.managed")
        stage = Stage("review", {"notes": ["ok"]})
        self.assertEqual(pickle.loads(pickle.dumps(stage)), stage)

    def test_optional_record_tags_match_previous_codec_keys(self):
        from typing import get_type_hints
        from arcloom import DriverCapabilities
        from arcloom.billing import Limit, Rate
        from arcloom.observability import TraceEvent

        for cls, module in [(ToolAccess, "control"), (TreeLimits, "budget"),
                            (DriverCapabilities, "drivers"), (Limit, "quota"),
                            (Rate, "quota"), (TraceEvent, "trace")]:
            with self.subTest(cls=cls):
                self.assertEqual(cls.__module__, f"arcloom.{module}")
                self.assertTrue(get_type_hints(cls))
                self.assertIs(pickle.loads(pickle.dumps(cls)), cls)

    def test_default_and_explicit_loop_fingerprints(self):
        self.assertEqual(
            Profile("demo", object()).build().fingerprint,
            "fb20521deb5410a0d6b39fe17a4c5e0d1071aa1b3c8afe8f273df9abaad214a8",
        )
        self.assertEqual(
            Profile("demo", strategy=ToolLoop()).build().fingerprint,
            "13c31aca0a23ec189a5927d043176d9f6e8645c51e30c804c3735ad69c55481f",
        )
        locked = Profile("demo", object(), tree_limits=TreeLimits(), access=ToolAccess(allow=()))
        self.assertEqual(locked.build().fingerprint,
                         "8332897cd3b050b23cb46ada3dea5811cd958eb0b7211ebd5f2fbdbb9d579bf5")

    def test_managed_driver_fingerprint(self):
        driver = Driver("driver", "1", (), (), lambda view: Finish("ok"))
        strategy = Managed(driver, (), scope="demo", policy="1", deliver=lambda run, view, answer: True)
        self.assertEqual(
            Profile("managed", strategy=strategy).build().fingerprint,
            "e73255e8e6bef50b276ff3d1a5fa86f1de699958a2b9434112ff2c2ff33ab345",
        )
