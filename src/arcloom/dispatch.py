"""Scope a decision to one synchronous strategy path, independent of tool grants."""

from dataclasses import dataclass, replace

from .contracts import State, Task
from .drivers import DriverCapabilities, capabilities_of


@dataclass(frozen=True)
class Frame:
    task: Task
    capabilities: DriverCapabilities
    path: tuple[str, ...] = ()
    history_start: int = 0

    def child(self, strategy, request, slot, offset):
        return Frame(replace(self.task, request=request), capabilities_of(strategy),
                     self.path + (slot,), self.history_start + offset)

    def view(self, state):
        if not self.path:
            return state
        return State(self.task, state.history[self.history_start:])


def selected_names(selector, task, specs):
    selected = tuple(selector(task, specs))
    names = frozenset(selected)
    if len(names) != len(selected) or not names.issubset(spec.name for spec in specs):
        raise ValueError("Tool selection must be a subset of visible tools")
    return names


class ToolSelections:
    """One outstanding selection per active path. No model means no selection."""

    def __init__(self, selector, resume):
        saved = resume.tool_selections if resume else None
        if saved is not None and selector is None:
            raise ValueError("Restoring tool selections requires a current selector")
        if saved is None and selector is not None and resume and resume.steps:
            raise ValueError("Checkpoint lacks tool selection evidence")
        self.selector = selector
        self.choices = {path: frozenset(names) for path, names in saved or ()}
        self.pending = set(self.choices)

    def visible(self, frame, specs, include_tools):
        if self.selector is None:
            return specs if include_tools else ()
        names = selected_names(self.selector, frame.task, specs) if include_tools else frozenset()
        self.choices[frame.path] = names
        self.pending.discard(frame.path)
        return tuple(spec for spec in specs if spec.name in names)

    def permits(self, frame, name, access, tools):
        if not access.permits(name):
            return False
        # A resumed child has its own request. Revalidate only once it is active.
        path = frame.path
        if path in self.pending:
            specs = access.visible(tool.spec for tool in tools)
            self.choices[path] &= selected_names(self.selector, frame.task, specs)
            self.pending.remove(path)
        return path not in self.choices or name in self.choices[path]

    def leave(self, path):
        for key in tuple(self.choices):
            if key[:len(path)] == path:
                self.choices.pop(key)
                self.pending.discard(key)

    def snapshot(self):
        if self.selector is None:
            return None
        return tuple((path, tuple(sorted(names))) for path, names in sorted(self.choices.items()))


def parallel(entries, run, workers):
    """Load the pool only when a workflow actually requests parallel reads."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return tuple(pool.map(run, entries))
