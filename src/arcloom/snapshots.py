"""Copy only data crossing a run boundary. Never copy a driver or an open service."""

from copy import deepcopy
from threading import Lock


def snapshot(value):
    """Uncopyable checkpoint data must fail before reaching a persistence callback."""
    try:
        return deepcopy(value)
    except (TypeError, ValueError, RecursionError) as error:
        raise TypeError("Checkpoint data must support independent copies") from error


class Receipts:
    """Own writes in this run and merge detached receipts from completed branches."""

    def __init__(self, previous=()):
        self.entries = list(previous)
        self.lock = Lock()

    def begin(self, name, operation):
        if not operation:
            return None
        entry = {"tool": name, "operation": operation, "status": "unknown"}
        with self.lock:
            self.entries.append(entry)
        return entry

    def acknowledge(self, entry):
        if entry is not None:
            with self.lock:
                entry["status"] = "acknowledged"

    def merge(self, receipts):
        batch = deepcopy(receipts)
        with self.lock:
            self.entries.extend(batch)

    def export(self):
        with self.lock:
            return deepcopy(tuple(self.entries))
