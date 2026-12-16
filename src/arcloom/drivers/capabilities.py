"""Optional driver declarations. Features describe control flow, never user permissions."""

from dataclasses import dataclass

from .. import keep_wire_names


@dataclass(frozen=True)
class DriverCapabilities:
    """Declare supported model actions and loop checkpoint boundaries.

    Set driver_capabilities on a driver instance or class. tool_batches accepts
    ordered ToolBatch proposals. step_checkpoints opts a run-style loop into
    step(session, stage) for checkpointed execution. Strategies always use step.
    """

    tool_batches: bool = False
    step_checkpoints: bool = False

    def __post_init__(self):
        if type(self.tool_batches) is not bool or type(self.step_checkpoints) is not bool:
            raise TypeError("Driver capabilities must be booleans")


_DEFAULT = DriverCapabilities()


def capabilities_of(driver) -> DriverCapabilities:
    """Fail closed on malformed declarations, retain single-action defaults."""
    features = getattr(driver, "driver_capabilities", _DEFAULT)
    if not isinstance(features, DriverCapabilities):
        raise TypeError("driver_capabilities must be a DriverCapabilities instance")
    if features.step_checkpoints and not callable(getattr(driver, "step", None)):
        raise TypeError("Step checkpoints require step(session, stage)")
    return features


keep_wire_names("drivers", DriverCapabilities)
