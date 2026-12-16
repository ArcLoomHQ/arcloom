"""Trusted adapter for synchronous, data-only execution drivers."""

from __future__ import annotations

from contextvars import Context
from dataclasses import dataclass
from hashlib import sha256
import inspect
import json
import re
from typing import Callable, Iterable, Optional, TYPE_CHECKING, Union

from .. import keep_wire_name
from ..contracts import Reply, Task
from ..control.control import RunStopped
from ..extensions.discovery import load_entry_point
from .ports import DRIVER_API_VERSION, Call, Driver, Finish, Value, View, Wait
from .strategies import Stage

if TYPE_CHECKING:
    from ..runtime import Run


DRIVER_GROUP = "arcloom.drivers"


@dataclass(frozen=True)
class Service:
    """A trusted host binding. Only its projected Value goes to the driver."""

    key: str
    invoke: Callable[[Run, str], Value]
    version: str = "1"


def _text(value):
    return type(value) is str and bool(value.strip())


def _key(value):
    return _text(value) and re.fullmatch(r"[a-zA-Z0-9_.-]+@[1-9][0-9]*", value) is not None


def _sync(fn):
    for part in (fn, getattr(fn, "__call__", None)):
        if any(test(part) for test in (inspect.iscoroutinefunction, inspect.isasyncgenfunction,
                                       inspect.isgeneratorfunction)):
            return False
    return callable(fn) and not isinstance(fn, type)


def _returns(value, status):
    # Catch a synchronous wrapper accidentally returning an async operation.
    if inspect.isawaitable(value) or inspect.isasyncgen(value) or inspect.isgenerator(value):
        if inspect.iscoroutine(value) or inspect.isgenerator(value):
            value.close()
        raise RunStopped(status)
    return value


def _propose(advance, view):
    # Validate the envelope before re-entering the host context. In particular
    # a driver exception must not be able to select a runtime terminal status.
    try:
        intent = _returns(advance(view), "invalid_intent")
    except RunStopped as error:
        raise RunStopped("invalid_intent") from error
    if type(intent) is Finish and type(intent.answer) is str:
        return intent
    if type(intent) in (Call, Wait) and type(intent.then) is str:
        # Stage names are trace metadata. A payload belongs in the argument.
        if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}", intent.then):
            if type(intent) is Call and _key(intent.service) and type(intent.argument) is str:
                return intent
            if type(intent) is Wait and _text(intent.signal):
                return intent
    raise RunStopped("invalid_intent")


def _request(task):
    return task.request


def _check_driver(driver):
    if type(driver) is not Driver or type(driver.api) is not int or driver.api != DRIVER_API_VERSION:
        raise ValueError("Unsupported managed driver API")
    if not _text(driver.name) or not _text(driver.version) or not _sync(driver.advance):
        raise ValueError("Expected a named, versioned synchronous driver")
    for names, valid in ((driver.requires, _key), (driver.signals, _text)):
        if type(names) is not tuple or not all(map(valid, names)) or len(names) != len(set(names)):
            raise ValueError("Invalid managed driver declarations")


def _control(run, keys):
    """Service grants are live, including for data carried over from a checkpoint."""
    run.control.check()
    authorize = run.control.authorize
    for key in keys:
        if authorize is None or _returns(authorize("service", key), "service_denied") is not True:
            raise RunStopped("service_denied")
    run.control.check()


class Managed:
    """Bind a Driver or an approved entry name as a Profile strategy.

    scope and policy identify the authenticated scope and host policy revision.
    deliver(run, view, answer) must explicitly accept each proposed answer.
    For waits, verify(run, origin, previous, signal) must verify the real event.
    Only advance(view) runs outside the host's context variables. This is an API
    boundary for trusted Python, not a sandbox.
    """

    def __init__(
        self, driver: Union[Driver, str], services: Iterable[Service] = (), *,
        scope: str, policy: str, deliver: Callable[[Run, View, str], bool],
        allowed_signals: Iterable[str] = (),
        verify: Optional[Callable[[Run, str, Optional[Value], str], bool]] = None,
        project: Callable[[Task], str] = _request,
    ):
        if isinstance(driver, str):
            driver = load_entry_point(DRIVER_GROUP, driver)
        _check_driver(driver)
        if not (_text(scope) and _text(policy) and _sync(deliver) and _sync(project)):
            raise ValueError("Expected scope, policy and synchronous host callbacks")
        if isinstance(allowed_signals, str):
            raise TypeError("Expected a collection of allowed signal names")
        allowed = tuple(allowed_signals)
        if not all(map(_text, allowed)) or not set(driver.signals).issubset(allowed):
            raise ValueError("Unavailable signal")
        if (driver.signals or verify is not None) and not _sync(verify):
            raise ValueError("Waiting requires a synchronous event verifier")

        table = {}
        for service in services:
            if (type(service) is not Service or not _key(service.key)
                    or not _text(service.version) or not _sync(service.invoke)):
                raise ValueError("Invalid managed service")
            if service.key in table:
                raise ValueError("Duplicate managed service")
            table[service.key] = service
        if not set(driver.requires).issubset(table):
            raise ValueError("Unavailable service")
        self._services = {k: table[k] for k in driver.requires}
        self._advance, self._signals = driver.advance, driver.signals
        self._verify, self._deliver, self._project = verify, deliver, project
        bindings = sorted((k, service.version) for k, service in self._services.items())
        signature = [driver.api, driver.name, driver.version, bindings, sorted(driver.signals), scope, policy]
        self.name = "managed@1/" + sha256(json.dumps(signature).encode()).hexdigest()

    def _restore(self, run, stage):
        data = stage.data
        if data is None and stage.name == "start":
            return None, None, ()
        # Plain data keeps the checkpoint portable through ArcLoom's JSON codec.
        if (type(data) is not dict or data.get("binding") != self.name or
                set(data) != {"binding", "used", "value", "waiting", "origin"}):
            raise RunStopped("invalid_driver_state")
        keys = data["used"]
        if (type(keys) is not list or any(type(k) is not str or k not in self._services for k in keys)
                or keys != sorted(set(keys))):
            raise RunStopped("invalid_driver_state")
        used = tuple(keys)
        _control(run, used)
        raw = data["value"]
        previous = None
        if raw is not None:
            if (not used or type(raw) is not dict or set(raw) != {"kind", "text"}
                    or not _text(raw["kind"]) or type(raw["text"]) is not str):
                raise RunStopped("invalid_driver_state")
            previous = Value(raw["kind"], raw["text"])
        signal = data["waiting"]
        if signal is not None:
            if (not _text(signal) or signal not in self._signals or not _text(data["origin"])
                    or (run.event or {}).get("kind") != signal or self._verify is None
                    or _returns(self._verify(run, data["origin"], previous, signal), "event_denied") is not True):
                raise RunStopped("event_denied")
        elif data["origin"] is not None or previous is None:
            raise RunStopped("invalid_driver_state")
        return previous, signal, used

    def _call(self, run, intent, used):
        key = intent.service
        if key not in self._services:
            raise RunStopped("undeclared_service")
        grants = sorted(set(used) | {key})
        run.emit("service_requested", service=key)
        try:
            _control(run, grants)
            value = _returns(self._services[key].invoke(run, intent.argument), "invalid_service_result")
            if type(value) is not Value or not _text(value.kind) or type(value.text) is not str:
                raise RunStopped("invalid_service_result")
            _control(run, grants)
        except BaseException:
            run.emit("service_failed", service=key)
            raise
        run.emit("service_completed", service=key)
        return Stage(intent.then, dict(binding=self.name, used=grants, value=value._asdict(),
                                      waiting=None, origin=None))

    def step(self, run: Run, stage: Stage) -> Union[Stage, Reply]:
        """Advance exactly once. The runtime owns scheduling, budgets and final checks."""
        previous, signal, used = self._restore(run, stage)
        request = _returns(self._project(run.task), "invalid_projection")
        if type(request) is not str or not _text(stage.name):
            raise RunStopped("invalid_projection")
        view = View(request, stage.name, previous, signal)
        _control(run, used)
        # A copied driver context must not retain current_control() or host credentials.
        intent = Context().run(_propose, self._advance, view)
        run.control.check()
        if type(intent) is Finish:
            _control(run, used)
            accepted = _returns(self._deliver(run, view, intent.answer), "delivery_denied")
            _control(run, used)
            if accepted is not True:
                raise RunStopped("delivery_denied")
            return Reply(intent.answer)
        if type(intent) is Call:
            return self._call(run, intent, used)
        if intent.signal not in self._signals:
            raise RunStopped("undeclared_signal")
        _control(run, used)
        return Stage(intent.then, dict(binding=self.name, used=list(used), waiting=intent.signal,
                                       origin=run.run_id, value=previous._asdict() if previous else None),
                     wait_for=intent.signal)


# Keep the host fingerprint stable across the package move.
keep_wire_name(Managed, "managed")
