"""Check extension ordering separately from the host and the model provider."""

import unittest

from arcloom.contracts import Failure, Observation, ToolCall
from arcloom.hooks import extend, prepare_tool
from arcloom.services import Extension


class HookTests(unittest.TestCase):
    def setUp(self):
        self.applied = []

    def emit(self, kind, *, step, point, name):
        self.assertEqual(kind, "extension_applied")
        self.applied.append((step, point, name))

    def test_only_installed_handlers_are_called_in_declaration_order(self):
        def append(row, suffix):
            return Observation(row.tool, {"value": row.result["value"] + suffix})

        hooks = (
            Extension("first", after_tool=lambda row: append(row, "a")),
            Extension("other", before_model=lambda value: self.fail()),
            Extension("last", after_tool=lambda row: append(row, "b")),
        )
        initial = Observation("read", {"value": ""})
        result = extend(hooks, "after_tool", initial, 2, self.emit)
        self.assertEqual(result.result, {"value": "ab"})
        self.assertEqual(self.applied, [(2, "after_tool", "first"), (2, "after_tool", "last")])

    def test_rejected_tool_keeps_previous_name_and_stops_the_chain(self):
        hooks = (
            Extension("rename", before_tool=lambda call: ToolCall("renamed", call.arguments)),
            Extension("deny", before_tool=lambda call: Failure("denied")),
            Extension("never", before_tool=lambda call: self.fail()),
        )
        call, failure = prepare_tool(hooks, ToolCall("original", {}), 1, self.emit)
        self.assertEqual((call.name, failure.code), ("renamed", "denied"))
        self.assertEqual(self.applied, [(1, "before_tool", "rename")])

    def test_tool_entry_still_resolves_to_the_same_handler(self):
        from arcloom.tool_calls import prepare_tool as previous
        self.assertIs(previous, prepare_tool)
