"""Choose a loop, incremental strategy or managed driver contract."""

from typing import TYPE_CHECKING

from .. import resolve_export

if TYPE_CHECKING:
    from .capabilities import DriverCapabilities, capabilities_of
    from .loops import AgentLoop, ToolLoop, default_loop
    from .strategies import ExecutionStrategy, Stage, StrategySelection, resolve_strategy
    from .ports import Call, Driver, Finish, Value, View, Wait, DRIVER_API_VERSION
    from .managed import Managed, Service


EXPORTS = {
    "DriverCapabilities": "drivers.capabilities",
    "capabilities_of": "drivers.capabilities",
    "AgentLoop": "drivers.loops",
    "ToolLoop": "drivers.loops",
    "default_loop": "drivers.loops",
    "ExecutionStrategy": "drivers.strategies",
    "Stage": "drivers.strategies",
    "StrategySelection": "drivers.strategies",
    "resolve_strategy": "drivers.strategies",
    "Call": "drivers.ports",
    "Driver": "drivers.ports",
    "Finish": "drivers.ports",
    "Value": "drivers.ports",
    "View": "drivers.ports",
    "Wait": "drivers.ports",
    "DRIVER_API_VERSION": "drivers.ports",
    "Managed": "drivers.managed",
    "Service": "drivers.managed",
}
__all__ = list(EXPORTS)


def __getattr__(name):
    return resolve_export(globals(), EXPORTS, name)


def __dir__():
    return sorted(set(globals()) | set(__all__))
