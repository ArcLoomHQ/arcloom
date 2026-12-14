from dataclasses import replace
import unittest
from arcloom import Profile, Stage, ToolAccess, TreeLimits
from arcloom.contracts import Reply, Task, Tool, ToolCall, ToolSpec


class Child:
    name = "read"

    def step(self, run, stage):
        result = run.call_tool(ToolCall("check", {}))
        if result.failure:
            return Reply(result.failure.code, "failed")
        return Reply("checked")


class ParallelTests(unittest.TestCase):
    def test_last_slot_and_blocked_write(self):
        calls = []
        tool = Tool(ToolSpec("check", "", ()), "1", lambda a, i: calls.append(1) or {},
                    effect="read", parallel_safe=True)
        child = Profile("worker", tools=(tool,), strategy=Child(), access=ToolAccess(allow=["check"]))

        class Parent:
            name = "parent"
            def step(self, run, stage):
                children = run.delegate_many((child, Task(str(n), "read")) for n in range(5))
                self.results = children
                return Reply("done")

        parent = Parent()
        profile = Profile("p", strategy=parent, tree_limits=TreeLimits(2, 1))
        result = profile.build().run(Task("id", "check"))
        self.assertEqual((result.tree_tool_calls, len(calls)), (1, 1))
        self.assertEqual([r.state.task.task_id for r in parent.results], list("01234"))
        self.assertEqual(sum(r.status == "tree_tool_limit" for r in parent.results), 4)
        child = replace(child, tools=(replace(tool, effect="write", parallel_safe=False),))
        self.assertEqual(profile.build().run(Task("id", "check")).tree_tool_calls, 0)
        self.assertTrue(all(r.answer == "parallel_tool_forbidden" for r in parent.results))

    def test_resume_scoped_child_without_restarting_its_first_step(self):
        class Review:
            name = "review"
            def step(self, run, stage):
                if stage.name == "start":
                    return Stage("approved", wait_for="approved")
                return Reply("checked")

        child = Profile("review", strategy=Review(), access=ToolAccess(allow=[]))

        class Parent:
            name = "root"
            def step(self, run, stage):
                answer = run.delegate(child, Task("child", "read"), resume=stage.data, event=run.event)
                if answer.status == "waiting":
                    return Stage("forward", answer.checkpoint, wait_for="approved")
                return Reply(answer.answer)

        host = Profile("root", strategy=Parent(), tree_limits=TreeLimits()).build()
        task = Task("p", "review")
        first = host.run(task)
        self.assertEqual(first.status, "waiting")
        second = host.run(task, resume=first.checkpoint, event={"kind":"approved"})
        self.assertEqual(second.answer, "checked")
