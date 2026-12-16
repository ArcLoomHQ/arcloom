"""Schedule strategy steps, preserving each path across child steps and waits."""

from dataclasses import dataclass, replace

from .. import keep_wire_names
from ..contracts import Reply, State, Task
from ..drivers.capabilities import DriverCapabilities, capabilities_of
from ..control.signals import RunStopped
from ..drivers.strategies import Stage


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


class Scheduler:
    """Pause only at a completed boundary. A waiting stage takes precedence over a pause."""

    def __init__(self, control, *, capture, save, charge, emit):
        self.control = control
        self.charge = charge
        self.capture = capture
        self.save = save
        self.emit = emit
        self.waiting = None

    def pause(self, point):
        self.waiting = point
        self.emit("run_paused", stage=point.stage.name)
        raise RunStopped("paused")

    def loop_boundary(self, loop, frame, stage):
        self.control.check()
        if not self.control.pausing:
            return
        if loop is None or frame.path or not frame.capabilities.step_checkpoints:
            raise ValueError("This loop does not provide a safe pause boundary")
        self.pause(self.capture(loop.name, stage))

    def run_loop(self, name, *, boundary, invoke, accept):
        entry = Stage("start")
        if self.save is not None:
            self.save(self.capture(name, entry))
        if self.control.pausing:
            boundary(entry)
        reply = invoke()
        if not accept(reply):
            # A direct loop may have written data. Never restart it on a rejected reply.
            self.control.check()
            raise RunStopped("failed")
        return reply

    def step(self, strategy, stage, *, batches, invoke):
        self.control.check()
        number = self.charge()
        self.emit("strategy_step", strategy_step=number, strategy=strategy.name,
                  stage=stage.name, tool_batches=batches)
        self.control.check()
        outcome = invoke()
        self.control.check()
        if not isinstance(outcome, (Stage, Reply)):
            raise TypeError("A strategy step must return a Stage or Reply.")
        return outcome

    def drive(self, strategy, resume, *, advance, accept):
        stage = Stage("start") if resume is None else replace(resume.stage, wait_for=None)
        while True:
            self.control.check()
            if self.save is not None:
                self.save(self.capture(strategy.name, stage))
            # Capture a separate snapshot if the callback kept a copy or requested a pause.
            if stage.wait_for is not None:
                self.waiting = self.capture(strategy.name, stage)
                self.emit("run_waiting", stage=stage.name, wait_for=stage.wait_for)
                raise RunStopped("waiting")
            if self.control.pausing:
                self.pause(self.capture(strategy.name, stage))
            outcome = advance(strategy, stage)
            if isinstance(outcome, Stage):
                stage = outcome
            elif accept(outcome):
                return outcome


def parallel(branches, delegate, workers):
    """Load the pool only when a workflow actually requests parallel reads."""
    from concurrent.futures import ThreadPoolExecutor

    if type(workers) is not int or workers < 1:
        raise ValueError("Expected positive worker limit")
    entries = tuple(branches)
    if len({task.task_id for _, task in entries}) != len(entries):
        raise ValueError("Child task IDs must be unique")

    def run(item):
        return delegate(*item, _parallel=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return tuple(pool.map(run, entries))


keep_wire_names("dispatch", Frame)
