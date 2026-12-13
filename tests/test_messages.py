import unittest
from dataclasses import replace

from arcloom import Profile
from arcloom.contracts import Context, Decision, Message, Reply, Task
from arcloom.services import Extension


class MessageTests(unittest.TestCase):
    def test_old_builders_and_untrusted_roles(self):
        context = Context(Task("one", "ask"), (), ())
        self.assertEqual(context.messages, ())
        self.assertEqual(context.references, {})
        with self.assertRaises(ValueError):
            Message("system", "instructions")

    def test_only_counts_are_traced_and_history_is_scoped_to_this_run(self):
        def inject(context):
            return replace(context, messages=(Message("user", "earlier"),), references={"key": "private"})

        class Echo:
            name = "echo"

            def decide(self, context):
                return Decision(Reply(context.messages[0].content + context.references["key"]))

        events = []
        profile = Profile("demo", Echo(), extensions=(Extension("inject", before_model=inject),))
        result = profile.build(events.append).run(Task("id", "ask"))
        self.assertEqual(result.answer, "earlierprivate")
        self.assertEqual(result.state.history, ())
        built = next(event for event in events if event.kind == "context_built")
        self.assertEqual((built.details["messages"], built.details["references"]), (1, 1))
        self.assertNotIn("earlier", repr(events))
        self.assertNotIn("private", repr(events))
