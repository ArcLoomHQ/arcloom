"""Execution policy values. No business logic or external dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ToolAccess:
    """None inherits all tools, an empty allow list hides all, deny takes precedence."""

    allow: Optional[tuple[str, ...]] = None
    deny: tuple[str, ...] = ()

    def __post_init__(self):
        for field in ("allow", "deny"):
            names = getattr(self, field)
            if field == "allow" and names is None:
                continue
            if not isinstance(names, (tuple, list)) or not all(
                isinstance(name, str) and name.strip() for name in names
            ) or len(set(names)) != len(names):
                raise ValueError("Expected unique tool names")
            object.__setattr__(self, field, tuple(sorted(names)))

    def permits(self, name):
        return name not in self.deny and (self.allow is None or name in self.allow)

    def visible(self, specs):
        return tuple(spec for spec in specs if self.permits(spec.name))


@dataclass(frozen=True)
class TreeLimits:
    """Independent ceilings for model requests and actual tool attempts in a run tree."""

    steps: int = 10
    tool_calls: int = 10

    def __post_init__(self):
        if any(type(n) is not int or n <= 0 for n in (self.steps, self.tool_calls)):
            raise ValueError("Expected positive integer tree limits")
