"""Public imports. Resolve their original objects only when first requested."""

from importlib import import_module as _import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .contracts import Checkpoint
    from .control import Delegation, RunControl, ToolAccess, TreeLimits, current_control
    from .drivers import DriverCapabilities
    from .managed import Managed
    from .plugins import Plugin, PluginContext
    from .profiles import Profile
    from .runtime import Harness, Run
    from .strategies import ExecutionStrategy, Stage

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
    "ExecutionStrategy": "strategies",
    "Harness": "runtime",
    "Managed": "managed",
    "Plugin": "plugins",
    "PluginContext": "plugins",
    "Profile": "profiles",
    "Run": "runtime",
    "Stage": "strategies",
}
# Earlier eager imports also exposed module attributes such as arcloom.loops.
_MODULES = frozenset(_EXPORTS.values()) | {"catalog", "discovery", "host", "ports", "loops", "quota", "services", "trace"}


def __getattr__(name):
    if name in _EXPORTS:
        value = getattr(_import_module("." + _EXPORTS[name], __name__), name)
    elif name in _MODULES:
        value = _import_module("." + name, __name__)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__) | _MODULES)
