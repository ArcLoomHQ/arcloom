"""Discover and install plugins and invoke the declared hook chains."""

from typing import TYPE_CHECKING

from .. import resolve_export

if TYPE_CHECKING:
    from .plugins import Plugin, PluginContext, PluginSelection, RunComponents, PLUGIN_API_VERSION, PLUGIN_GROUP, mount_plugins, resolve_plugins
    from .catalog import Catalog, Entry
    from .discovery import load_entry_point
    from .hooks import extend, prepare_tool


EXPORTS = {
    "Plugin": "extensions.plugins",
    "PluginContext": "extensions.plugins",
    "PluginSelection": "extensions.plugins",
    "RunComponents": "extensions.plugins",
    "PLUGIN_API_VERSION": "extensions.plugins",
    "PLUGIN_GROUP": "extensions.plugins",
    "mount_plugins": "extensions.plugins",
    "resolve_plugins": "extensions.plugins",
    "Catalog": "extensions.catalog",
    "Entry": "extensions.catalog",
    "load_entry_point": "extensions.discovery",
    "extend": "extensions.hooks",
    "prepare_tool": "extensions.hooks",
}
__all__ = list(EXPORTS)


def __getattr__(name):
    return resolve_export(globals(), EXPORTS, name)


def __dir__():
    return sorted(set(globals()) | set(__all__))
