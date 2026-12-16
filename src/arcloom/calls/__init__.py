"""Execute individual model requests and tool attempts."""

from typing import TYPE_CHECKING

from .. import resolve_export

if TYPE_CHECKING:
    from .model_calls import request_model
    from .tool_calls import execute_tool, valid_arguments


EXPORTS = {
    "request_model": "calls.model_calls",
    "execute_tool": "calls.tool_calls",
    "valid_arguments": "calls.tool_calls",
}
__all__ = list(EXPORTS)


def __getattr__(name):
    return resolve_export(globals(), EXPORTS, name)


def __dir__():
    return sorted(set(globals()) | set(__all__))
