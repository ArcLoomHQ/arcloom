"""Run-local implementations behind a reusable, metadata-only tool catalog."""

from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
from typing import Callable

from .. import keep_wire_names
from ..contracts import Tool, ToolSpec
from .plugins import Plugin


@dataclass(frozen=True)
class Entry:
    spec: ToolSpec
    version: str
    open: Callable
    effect: str = "unspecified"
    validate_input: Callable = None
    validate_output: Callable = None


class Catalog:
    def __init__(self, *entries):
        self._entries = {entry.spec.name: entry for entry in entries}
        if not entries or len(self._entries) != len(entries):
            raise ValueError("Expected unique catalog entries")
        for entry in entries:
            if not callable(entry.open) or not entry.version:
                raise ValueError("Expected versioned tool provider")
        self._names = tuple(sorted(self._entries))

    def page(self, visible, query="", *, offset=0, limit=20):
        """Return a stable page of authorized names and a next offset, or None."""
        if type(offset) is not int or offset < 0 or type(limit) is not int or limit < 1:
            raise ValueError("Invalid page")
        start = offset
        allowed = {spec.name for spec in visible}
        terms = query.casefold().split()
        found = []
        for name in self._names:
            if name not in allowed:
                continue
            description = self._entries[name].spec.description
            if all(term in (name + " " + description).casefold() for term in terms):
                if offset:
                    offset -= 1
                else:
                    found.append(name)
                    if len(found) > limit:
                        break
        return tuple(found[:limit]), (start + limit if len(found) > limit else None)

    def plugin(self, name="catalog"):
        identity = [(e.spec, e.version, e.effect) for e in (self._entries[k] for k in self._names)]
        version = sha256(repr(identity).encode()).hexdigest()

        def setup(ctx):
            lifetime = ExitStack()
            ctx.on_close(lifetime.close)
            for entry in self._entries.values():
                ctx.add_tool(_lazy(entry, lifetime))

        return Plugin(name, version, setup)


def _lazy(entry, lifetime):
    handler = None

    def invoke(arguments, invocation):
        nonlocal handler
        if handler is None:
            with ExitStack() as pending:
                candidate = entry.open(pending)
                if not callable(candidate):
                    raise TypeError("Expected a tool handler")
                lifetime.enter_context(pending.pop_all())
                handler = candidate
        return handler(arguments, invocation)

    return Tool(entry.spec, entry.version, invoke, effect=entry.effect,
                validate_input=entry.validate_input, validate_output=entry.validate_output)


keep_wire_names("catalog", Entry)
