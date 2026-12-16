"""Public imports. Resolve their original objects only when first requested."""

import sys
from importlib import import_module
from importlib.util import spec_from_loader
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .contracts import Checkpoint
    from .control import Delegation, RunControl, ToolAccess, TreeLimits, current_control
    from .drivers import DriverCapabilities
    from .drivers.managed import Managed
    from .extensions.plugins import Plugin, PluginContext
    from .profiles import Profile
    from .runtime import Harness, Run
    from .drivers.strategies import ExecutionStrategy, Stage

__all__ = [
    "current_control", "Delegation", "RunControl", "ToolAccess", "TreeLimits", "Checkpoint",
    "DriverCapabilities", "ExecutionStrategy", "Harness", "Managed", "Plugin", "PluginContext",
    "Profile", "Run", "Stage",
]

_EXPORTS = {
    "current_control": "control",
    "Delegation": "control",
    "RunControl": "control",
    "ToolAccess": "control",
    "TreeLimits": "control",
    "Checkpoint": "contracts",
    "DriverCapabilities": "drivers",
    "ExecutionStrategy": "drivers.strategies",
    "Harness": "runtime",
    "Managed": "drivers.managed",
    "Plugin": "extensions.plugins",
    "PluginContext": "extensions.plugins",
    "Profile": "profiles",
    "Run": "runtime",
    "Stage": "drivers.strategies",
}

# Exact pre-0.1.19 paths, for applications and stored Python type names.
LEGACY_MODULES = {
    "dispatch": "execution.dispatch",
    "delivery": "execution.delivery",
    "snapshots": "execution.snapshots",
    "ports": "drivers.ports",
    "managed": "drivers.managed",
    "strategies": "drivers.strategies",
    "loops": "drivers.loops",
    "model_calls": "calls.model_calls",
    "tool_calls": "calls.tool_calls",
    "signals": "control.signals",
    "budget": "control.budget",
    "admission": "billing.admission",
    "quota": "billing.quota",
    "plugins": "extensions.plugins",
    "hooks": "extensions.hooks",
    "discovery": "extensions.discovery",
    "catalog": "extensions.catalog",
    "trace": "observability.trace",
    "timing": "observability.timing",
}
MODULES = {
    "runtime", "profiles", "contracts", "services", "host", "drivers", "control", "execution",
    "billing", "observability", "extensions", "calls",
} | set(LEGACY_MODULES)


def keep_wire_names(previous, *types):
    """Preserve versioned type tags even when a package is imported by the new path."""
    alias = f"{__name__}.{previous}"
    for cls in types:
        source = cls.__module__
        if previous in LEGACY_MODULES:
            if source != f"{__name__}.{LEGACY_MODULES[previous]}":
                raise ValueError("Wire identity must reference the same implementation")
            # Dataclass annotations and pickle also need the old module to be resolvable.
            sys.modules.setdefault(alias, sys.modules[source])
        elif not source.startswith(alias + "."):
            raise ValueError("Expected an exported type from this subpackage")
        cls.__module__ = alias


def resolve_export(namespace, exports, name):
    """Resolve one named export. Importing a package must not load its siblings."""
    if name not in exports:
        raise AttributeError(f"module {namespace['__name__']!r} has no attribute {name!r}")
    value = getattr(import_module("." + exports[name], __name__), name)
    namespace[name] = value
    return value


def __getattr__(name):
    if name in MODULES:
        return import_module("." + name, __name__)
    return resolve_export(globals(), _EXPORTS, name)


def __dir__():
    return sorted(set(globals()) | set(__all__) | MODULES)


class LegacyImports:
    """Fallback only for the former direct children of this package."""

    def find_spec(self, fullname, path=None, target=None):
        if path is not __path__:
            return None
        parent, _, name = fullname.rpartition(".")
        if parent == __name__ and name in LEGACY_MODULES:
            return spec_from_loader(fullname, self)
        return None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        # Reuse the canonical object, including its spec, locks and context variables.
        name = module.__name__
        target = LEGACY_MODULES[name.rpartition(".")[2]]
        sys.modules[name] = import_module("." + target, __name__)


# Let ordinary imports win. An importlib.reload must not install a second finder.
if "legacy_imports" not in globals():
    legacy_imports = LegacyImports()
    sys.meta_path.append(legacy_imports)
