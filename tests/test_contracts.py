import unittest

from arcloom.contracts import Argument, Tool, ToolCall, ToolSpec
from arcloom.runtime import valid_arguments


class ToolContractTests(unittest.TestCase):
    def test_required_optional_and_unknown_arguments(self):
        spec = ToolSpec("search", "Find a record", (
            Argument("query", str, "Search term"),
            Argument("limit", int, "Max matches", required=False),
        ))
        tool = Tool(spec, "1", lambda arguments, invocation: {})
        for arguments, accepted in (
            ({"query": "a"}, True),
            ({"query": "a", "limit": 2}, True),
            ({}, False),
            ({"query": "a", "extra": 1}, False),
            ({"query": "a", "limit": True}, False),
        ):
            with self.subTest(arguments=arguments):
                self.assertEqual(valid_arguments(tool, ToolCall("search", arguments)), accepted)
