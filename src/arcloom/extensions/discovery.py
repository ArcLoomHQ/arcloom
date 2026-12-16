"""Resolve a named Python package entry point without importing its siblings."""

from importlib import metadata


def load_entry_point(group: str, name: str) -> object:
    entries = metadata.entry_points()
    if hasattr(entries, "select"):
        matches = list(entries.select(group=group, name=name))
    else:  # Python 3.9
        matches = [entry for entry in entries.get(group, ()) if entry.name == name]
    if not matches:
        raise ValueError(f"No installed entry point {name!r} in {group!r}")
    if len(matches) > 1:
        raise ValueError(f"Multiple installed entry points named {name!r} in {group!r}")
    return matches[0].load()
