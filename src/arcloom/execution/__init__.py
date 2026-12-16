"""Coordinate the state, steps, checkpoints and delivery of one run."""

from typing import TYPE_CHECKING

from .. import resolve_export

if TYPE_CHECKING:
    from .run import Run, ToolRecovery
    from .delivery import Delivery
    from .dispatch import Frame, Scheduler, ToolSelections
    from .snapshots import Receipts, snapshot


EXPORTS = {
    "Run": "execution.run",
    "ToolRecovery": "execution.run",
    "Delivery": "execution.delivery",
    "Frame": "execution.dispatch",
    "Scheduler": "execution.dispatch",
    "ToolSelections": "execution.dispatch",
    "Receipts": "execution.snapshots",
    "snapshot": "execution.snapshots",
}
__all__ = list(EXPORTS)


def __getattr__(name):
    return resolve_export(globals(), EXPORTS, name)


def __dir__():
    return sorted(set(globals()) | set(__all__))
