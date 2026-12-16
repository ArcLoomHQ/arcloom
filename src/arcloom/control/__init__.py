"""Control one running request and its tree of delegates."""

# Historical dataclass annotations use these names in the public namespace.
from typing import TYPE_CHECKING, Callable, Optional

from .. import resolve_export

if TYPE_CHECKING:
    from .control import RunControl, ToolAccess, Delegation, CallPolicy, StreamOutput
    from .budget import RunBudget, TreeBudget, TreeLimits
    from .signals import RunStopped, activate, current_control
    from ..observability.timing import measure_attempt, record_transport


EXPORTS = {
    "RunControl": "control.control",
    "ToolAccess": "control.control",
    "Delegation": "control.control",
    "CallPolicy": "control.control",
    "StreamOutput": "control.control",
    "RunBudget": "control.budget",
    "TreeBudget": "control.budget",
    "TreeLimits": "control.budget",
    "RunStopped": "control.signals",
    "activate": "control.signals",
    "current_control": "control.signals",
    "measure_attempt": "observability.timing",
    "record_transport": "observability.timing",
}
__all__ = list(EXPORTS)


def __getattr__(name):
    return resolve_export(globals(), EXPORTS, name)


def __dir__():
    return sorted(set(globals()) | set(__all__))
