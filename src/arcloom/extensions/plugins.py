"""Public plugin contract and run-scoped service composition."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from typing import Callable, Union

from .. import keep_wire_names
from ..contracts import FinishCheck, Tool
from .discovery import load_entry_point
from ..services import Extension

PLUGIN_API_VERSION = 1
PLUGIN_GROUP = "arcloom.plugins"


@dataclass(frozen=True)
class Plugin:
    """Export a Plugin instance from an entry point, or select it directly in Python."""

    name: str
    version: str
    setup: Callable[[PluginContext], None]
    provides: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    api_version: int = PLUGIN_API_VERSION


PluginSelection = Union[Plugin, str]


@dataclass
class RunComponents:
    """Start with the profile's components; collect additions for this run only."""

    tools: dict[str, Tool]
    extensions: list[Extension]
    finish_checks: list[FinishCheck]

    def mount(self, plugins, lifetime, emit):
        if not plugins:
            return
        mount_plugins(plugins, self, lifetime)
        emit(
            "plugins_ready",
            tools={name: tool.version for name, tool in self.tools.items()},
            extensions=[extension.name for extension in self.extensions],
            finish_checks=[check.name for check in self.finish_checks],
        )


class PluginContext:
    def __init__(
        self, plugin: Plugin, services: dict[str, object],
        components: RunComponents, lifetime: ExitStack,
    ) -> None:
        self._plugin = plugin
        self._services = services
        self._components = components
        self._lifetime = lifetime
        self._installing = True

    def _check_installing(self) -> None:
        if not self._installing:
            raise RuntimeError("Plugin registration is only available during setup.")

    def provide(self, key: str, service: object) -> None:
        self._check_installing()
        if key not in self._plugin.provides:
            raise ValueError(f"{self._plugin.name} did not declare that it provides {key}")
        if key in self._services:
            raise ValueError(f"Duplicate service registration: {key}")
        self._services[key] = service

    def require(self, key: str) -> object:
        if key not in self._plugin.requires:
            raise ValueError(f"{self._plugin.name} did not declare a dependency on {key}")
        if key not in self._services:
            raise RuntimeError("The plugin service scope has closed")
        return self._services[key]

    def add_tool(self, tool: Tool) -> None:
        self._check_installing()
        if tool.spec.name in self._components.tools:
            raise ValueError(f"Duplicate tool name: {tool.spec.name}")
        self._components.tools[tool.spec.name] = tool

    def add_extension(self, extension: Extension) -> None:
        self._check_installing()
        if any(existing.name == extension.name for existing in self._components.extensions):
            raise ValueError(f"Duplicate extension name: {extension.name}")
        self._components.extensions.append(extension)

    def add_finish_check(self, check: FinishCheck) -> None:
        self._check_installing()
        if any(existing.name == check.name for existing in self._components.finish_checks):
            raise ValueError(f"Duplicate finish check name: {check.name}")
        self._components.finish_checks.append(check)

    def on_close(self, callback: Callable[[], object]) -> None:
        """Release a resource on success, failure, or partial setup, in reverse order."""
        self._check_installing()
        self._lifetime.callback(callback)

    def _setup(self) -> None:
        try:
            self._plugin.setup(self)
            missing = set(self._plugin.provides) - self._services.keys()
            if missing:
                raise ValueError(f"{self._plugin.name} did not provide: {', '.join(sorted(missing))}")
        finally:
            self._installing = False
            self._components = self._lifetime = None


def resolve_plugins(selected: tuple[PluginSelection, ...]) -> tuple[Plugin, ...]:
    """Validate the complete graph before running setup. Profile order breaks ties."""
    pending = []
    names = set()
    providers = {}
    for choice in selected:
        plugin = load_entry_point(PLUGIN_GROUP, choice) if isinstance(choice, str) else choice
        if not isinstance(plugin, Plugin):
            raise ValueError(f"Expected a Plugin instance, got {plugin!r}")
        if not plugin.name or not plugin.version or not callable(plugin.setup):
            raise ValueError("Plugins require a name, version, and callable setup.")
        if plugin.api_version != PLUGIN_API_VERSION:
            raise ValueError(f"{plugin.name} requires unsupported plugin API {plugin.api_version}")
        if plugin.name in names:
            raise ValueError(f"Duplicate plugin name: {plugin.name}")
        names.add(plugin.name)
        for key in (*plugin.provides, *plugin.requires):
            name, separator, major = key.rpartition("@")
            if not name or not separator or not major.isdecimal():
                raise ValueError(f"Use a versioned service key such as policy.search@1: {key!r}")
        for key in plugin.provides:
            if key in providers:
                raise ValueError(f"Conflicting providers for {key}: {providers[key]} and {plugin.name}")
            providers[key] = plugin.name
        pending.append(plugin)

    for plugin in pending:
        missing = set(plugin.requires) - providers.keys()
        if missing:
            raise ValueError(f"{plugin.name} requires missing services: {', '.join(sorted(missing))}")

    ordered = []
    ready = set()
    while pending:
        for index, plugin in enumerate(pending):
            if ready.issuperset(plugin.requires):
                ordered.append(pending.pop(index))
                ready.update(plugin.provides)
                break
        else:
            raise ValueError(f"Plugin dependency cycle blocks: {', '.join(p.name for p in pending)}")
    return tuple(ordered)


def mount_plugins(plugins: tuple[Plugin, ...], components: RunComponents, lifetime: ExitStack) -> None:
    services = {}
    # Registered first so even partial setup can still use dependencies during cleanup.
    lifetime.callback(services.clear)
    for plugin in plugins:
        PluginContext(plugin, services, components, lifetime)._setup()


keep_wire_names("plugins", Plugin, RunComponents)
