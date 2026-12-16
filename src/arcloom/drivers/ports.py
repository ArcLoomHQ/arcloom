"""Data exchanged with synchronous managed drivers. No runtime imports."""

from dataclasses import dataclass
from typing import Callable, NamedTuple, Optional, Union

from .. import keep_wire_names


DRIVER_API_VERSION = 1


class Value(NamedTuple):
    """A host-selected service result, small enough to store in a checkpoint."""

    kind: str
    text: str


class View(NamedTuple):
    """Only the projected request, current phase, last value and verified signal name."""

    request: str
    phase: str
    previous: Optional[Value] = None
    signal: Optional[str] = None


class Call(NamedTuple):
    """Ask the host to call one declared service, then advance to the named phase."""

    service: str
    argument: str
    then: str


class Wait(NamedTuple):
    """Yield at a checkpoint until the host verifies a matching external event."""

    signal: str
    then: str


class Finish(NamedTuple):
    """Propose a final answer for the host to review."""

    answer: str


Intent = Union[Call, Wait, Finish]


@dataclass(frozen=True)
class Driver:
    """Versioned implementation. Keep request state in the view, not on the driver."""

    name: str
    version: str
    requires: tuple[str, ...]
    signals: tuple[str, ...]
    advance: Callable[[View], Intent]
    api: int = DRIVER_API_VERSION


keep_wire_names("ports", Value, View, Call, Wait, Finish, Driver)
