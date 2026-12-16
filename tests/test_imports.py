"""Keep the package facade lazy while preserving the public type identities."""

from pathlib import Path
import subprocess
import sys
import unittest

import arcloom


class ImportTests(unittest.TestCase):
    def check_fresh(self, source):
        # Match the exact source tree or installed wheel imported by the parent.
        directory = str(Path(arcloom.__file__).resolve().parents[1])
        script = f"import sys\nsys.path.insert(0, {directory!r})\n" + source
        process = subprocess.run([sys.executable, "-I", "-B", "-c", script],
                                 capture_output=True, text=True, timeout=15)
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_contract_import_does_not_load_execution_modules(self):
        self.check_fresh("""
import sys
import arcloom.contracts
modules = sorted(n for n in sys.modules if n.startswith('arcloom.'))
assert modules == ['arcloom.contracts'], modules
""")

    def test_driver_author_needs_only_the_port_types(self):
        self.check_fresh("""
import sys
from arcloom.ports import Call, Driver, Finish, Value, View, Wait
modules = {n for n in sys.modules if n.startswith("arcloom.")}
assert modules == {"arcloom.drivers", "arcloom.drivers.ports", "arcloom.ports"}, modules
assert sys.modules["arcloom.ports"] is sys.modules["arcloom.drivers.ports"]
driver = Driver('direct', '1', (), (), lambda view: Finish(view.request))
assert driver.advance(View('demo', 'start')).answer == 'demo'
""")

    def test_billing_protocol_does_not_load_control_or_the_ledger(self):
        self.check_fresh("""
import sys
from arcloom.admission import reserve
with reserve("model", "demo") as ticket:
    ticket.dispatch()
    ticket.usage(2, 3)
assert ticket.sent and ticket.tokens == 5
forbidden = {"arcloom.control.control", "arcloom.control.budget", "arcloom.billing.quota",
             "arcloom.quota", "arcloom.runtime", "arcloom.execution"}
assert not forbidden.intersection(sys.modules), forbidden.intersection(sys.modules)
from arcloom.quota import reserve as connector_reserve
assert connector_reserve is reserve
assert "arcloom.control.control" not in sys.modules
""")

    def test_old_and_new_billing_paths_are_one_module_in_either_order(self):
        for order in [("arcloom.admission", "arcloom.billing.admission"),
                      ("arcloom.billing.admission", "arcloom.admission")]:
            self.check_fresh(f"""
from importlib import import_module
first, second = map(import_module, {order!r})
assert first is second
assert first.__spec__.name == "arcloom.billing.admission"
assert first.reserve is import_module("arcloom.billing").reserve
""")

    def test_event_and_timing_helpers_are_independent_of_execution(self):
        self.check_fresh("""
import sys
from arcloom.trace import AttemptLog
from arcloom.timing import elapsed_ms, measure_attempt
forbidden = {"arcloom.control", "arcloom.execution", "arcloom.runtime", "arcloom.model_calls",
             "arcloom.tool_calls", "arcloom.quota", "arcloom.admission", "arcloom.calls", "arcloom.billing"}
assert not forbidden.intersection(sys.modules), forbidden.intersection(sys.modules)
""")

    def test_hooks_need_only_the_value_contracts(self):
        self.check_fresh("""
import sys
from arcloom.hooks import extend, prepare_tool
modules = {name for name in sys.modules if name.startswith("arcloom.")}
assert modules == {"arcloom.extensions", "arcloom.extensions.hooks", "arcloom.hooks",
                   "arcloom.contracts"}, modules
""")

    def test_parts_can_be_imported_without_loading_the_host(self):
        self.check_fresh("""
import sys
from arcloom.budget import TreeBudget
from arcloom.delivery import Delivery
from arcloom.dispatch import Scheduler
from arcloom.model_calls import request_model
from arcloom.tool_calls import execute_tool
assert "arcloom.execution.run" not in sys.modules
assert "arcloom.runtime" not in sys.modules
from arcloom.execution import Run
assert "arcloom.runtime" not in sys.modules
assert "arcloom.profiles" not in sys.modules
from arcloom.runtime import Run as legacy_run
assert legacy_run is Run
""")

    def test_symbol_lookup_and_introspection_are_lazy(self):
        self.check_fresh("""
import sys
import arcloom
assert set(arcloom.__all__) <= set(dir(arcloom))
assert 'arcloom.runtime' not in sys.modules
from arcloom import DriverCapabilities
assert 'arcloom.runtime' not in sys.modules
assert DriverCapabilities is arcloom.drivers.DriverCapabilities
assert arcloom.contracts.Task.__module__ == 'arcloom.contracts'
assert 'arcloom.runtime' not in sys.modules
assert not hasattr(arcloom, 'not_an_export')
assert arcloom.runtime.Run is arcloom.Run
""")

    def test_offline_task_does_not_load_pool_catalog_ledger_or_model_packages(self):
        self.check_fresh("""
import sys
from arcloom.host import Defaults
assert "arcloom.runtime" not in sys.modules
from arcloom import Profile
from arcloom.contracts import Task, Reply
class Direct:
    name = "echo"
    def step(self, run, stage):
        return Reply(run.task.request)
bound = Defaults().bind(Profile("demo", strategy=Direct()))
assert bound.build().run(Task("test", "ok")).answer == "ok"
unused = {"concurrent.futures.thread", "arcloom.catalog", "arcloom.quota",
          "arcloom.extensions.catalog", "arcloom.billing.quota",
          "arcloom_router", "arcloom_chat_completions", "arcloom_context"}
assert not unused.intersection(sys.modules), unused.intersection(sys.modules)
""")

    def test_stage_metadata_before_any_legacy_imports(self):
        self.check_fresh("""
import inspect, pickle, typing
from arcloom.drivers.strategies import Stage
assert typing.get_type_hints(Stage)["name"] is str
assert inspect.getmodule(Stage).Stage is Stage
assert pickle.loads(pickle.dumps(Stage("start"))) == Stage("start")
from arcloom.strategies import Stage as legacy
assert legacy is Stage
""")

    def test_all_previous_modules_resolve_to_the_canonical_object(self):
        for reverse in (False, True):
            self.check_fresh(f"""
import arcloom, importlib, sys
before = len(sys.meta_path)
importlib.reload(arcloom)
assert len(sys.meta_path) == before
for old, new in arcloom.LEGACY_MODULES.items():
    names = ['arcloom.' + old, 'arcloom.' + new]
    first, second = map(importlib.import_module, reversed(names) if {reverse} else names)
    assert first is second is getattr(arcloom, old), names
    assert first.__spec__.name == names[1]
assert arcloom.legacy_imports.find_spec("example.loops", []) is None
assert arcloom.legacy_imports.find_spec("arcloom.unknown", arcloom.__path__) is None
""")

    def test_package_exports_do_not_import_sibling_packages_on_startup(self):
        self.check_fresh("""
from importlib import import_module
from sys import modules
names = ("execution", "drivers", "calls", "control", "billing", "extensions", "observability")
packages = [import_module("arcloom." + name) for name in names]
assert {name for name in modules if name.startswith("arcloom.")} == {p.__name__ for p in packages}
for package in packages:
    assert package.__all__
    for name in package.__all__:
        obj = getattr(package, name)
        target = import_module("arcloom." + package.EXPORTS[name])
        assert obj is getattr(target, name), (package, name)
""")

    def test_public_imports_are_still_the_original_objects(self):
        self.check_fresh("""
import arcloom
from arcloom import *
from importlib import import_module
for name in arcloom.__all__:
    obj = globals()[name]
    assert obj is getattr(arcloom, name)
    assert obj is getattr(import_module(obj.__module__), name)
assert Stage.__module__ == 'arcloom.strategies'
assert Checkpoint.__module__ == 'arcloom.contracts'
assert type(Profile('p', object()).build().loop).__module__ == 'arcloom.loops'
""")
