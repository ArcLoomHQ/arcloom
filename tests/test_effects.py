import unittest
from dataclasses import replace

from arcloom import Profile, RunControl, current_control
from arcloom.contracts import Decision, Reply, RetryPolicy, Task, Tool, ToolCall, ToolFailure, ToolSpec


class Request:
    name = "save@1"

    def decide(self, context):
        if context.history:
            return Decision(Reply("ok"), 2, 1)
        return Decision(ToolCall("save", {}), 3, 1)


class Effects(unittest.TestCase):
    def setUp(self):
        self.task = Task("id", "keep")
        self.calls = []
        self.tool = Tool(ToolSpec("save", "", ()), "1", self.write, effect="write")
        self.profile = Profile("edit", Request(), (self.tool,), retry_policy=RetryPolicy("test", lambda f, n: True))

    def write(self, args, invocation):
        self.calls.append(invocation.operation_id)
        return {"version": 2}

    def test_cancel_after_commit_records_ack(self):
        control = RunControl()

        def save(args, inv):
            control.cancel("stop", source="ui")
            self.assertFalse(control.cancel())
            return self.write(args, inv)

        result = replace(self.profile, tools=(replace(self.tool, execute=save),)).build().run(self.task, control=control)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.effects[0]["status"], "acknowledged")
        self.assertEqual(control.outcome, "cancelled")
        self.assertTrue(control.stopped.is_set())
        self.assertIsNone(current_control())

    def test_uncertain_write_never_retries_but_keyed_retry_reuses_operation(self):
        def fail(args, inv):
            self.write(args, inv)
            raise ToolFailure("no_receipt", retryable=True)

        for effect, count in (("write", 1), ("idempotent", 2)):
            self.calls.clear()
            tool = replace(self.tool, effect=effect, execute=fail)
            result = replace(self.profile, tools=(tool,)).build().run(self.task)
            self.assertEqual((result.tool_calls, len(set(self.calls))), (count, 1))
            self.assertEqual(result.effects[-1]["status"], "unknown")

    def test_pause_resume_and_revoked_permission(self):
        control = RunControl()

        def observe(e):
            if e.kind == "tool_completed":
                control.pause()

        result = self.profile.build(observe).run(self.task, control=control)
        self.assertEqual((result.status, result.checkpoint.stage.name), ("paused", "observe"))
        with self.assertRaises(PermissionError):
            self.profile.build().run(self.task, resume=result.checkpoint,
                                     control=RunControl(authorize=lambda op, value: False))
        done = self.profile.build().run(self.task, resume=result.checkpoint)
        self.assertEqual((done.status, len(self.calls), done.tree_tokens), ("completed", 1, 7))

    def test_argument_and_return_contracts(self):
        for field, count in (("validate_input", 0), ("validate_output", 1)):
            guarded = replace(self.tool, **{field: lambda value: False})
            result = replace(self.profile, tools=(guarded,)).build().run(self.task)
            self.assertEqual(result.tool_calls, count)
            self.assertIsNotNone(result.state.history[-1].failure)
