import unittest
from dataclasses import replace

from arcloom import Managed, Profile, RunControl
from arcloom.contracts import Limits, Task, Tool, ToolCall, ToolSpec
from arcloom.managed import Service
from arcloom.ports import Call, Driver, Finish, Value, Wait


LOOKUP = "office.lookup@1"
SIGNAL = "review.accepted@1"


def review(view):
    if view.phase == "start":
        return Call(LOOKUP, view.request, "review")
    if view.phase == "review":
        return Wait(SIGNAL, "deliver")
    return Finish(view.previous.text)


DRIVER = Driver("review", "1", (LOOKUP,), (SIGNAL,), review)


class Handoffs(unittest.TestCase):
    def setUp(self):
        self.task = Task("a", "doc", "private instructions")
        self.events, self.reads, self.views = [], [], []
        self.receipts = {}
        self.version = "doc@3"
        self.granted = True
        self.service = Service(LOOKUP, self.lookup)

    def control(self):
        return RunControl(authorize=lambda kind, target: kind != "service" or self.granted)

    def lookup(self, run, query):
        result = run.call_tool(ToolCall("read", {}))
        if result.failure:
            from arcloom.control import RunStopped
            raise RunStopped(result.failure.code)
        return Value("reference", result.result["ref"])

    def read(self, args, invocation):
        self.reads.append(invocation.run_id)
        return {"ref": self.version, "body": "secret record"}

    def verify(self, run, origin, previous, signal):
        ticket = run.event.get("ticket")
        return (signal == SIGNAL and previous.kind == "reference" and previous.text == self.version
                and self.receipts.get(ticket) == (origin, run.task.task_id, self.version))

    def host(self, *, driver=DRIVER, service=None, scope="a", policy="require-review@1", **options):
        def observe(view):
            self.views.append(view)
            return driver.advance(view)

        bound = Managed(replace(driver, advance=observe), [service or self.service], scope=scope,
                        policy=policy, allowed_signals=[SIGNAL], verify=self.verify,
                        deliver=lambda run, view, text: view.signal == SIGNAL and text == self.version)
        tool = Tool(ToolSpec("read", "", ()), "1", self.read, effect="read")
        return Profile("office", tools=(tool,), strategy=bound, **options).build(self.events.append)

    def wait(self, **options):
        waiting = self.host(**options).run(self.task, control=self.control())
        self.assertEqual((waiting.status, waiting.strategy_steps, waiting.tool_calls), ("waiting", 2, 1))
        self.receipts["private ticket"] = (waiting.run_id, self.task.task_id, self.version)
        return waiting.checkpoint

    def resume(self, point, ticket="private ticket", **options):
        return self.host(**options).run(self.task, control=self.control(), resume=point,
                                        event={"kind": SIGNAL, "ticket": ticket})

    def test_verified_event_exposes_only_name_and_projected_value(self):
        point = self.wait()
        result = self.resume(point)
        self.assertEqual((result.answer, result.steps, result.tool_calls, result.strategy_steps),
                         ("doc@3", 0, 1, 3))
        self.assertEqual(len(self.reads), 1)
        self.assertEqual(self.views[-1].signal, SIGNAL)
        self.assertEqual(self.views[-1].previous, Value("reference", "doc@3"))
        for secret in ("private ticket", "secret record", "private instructions"):
            self.assertNotIn(secret, str(self.views))
            self.assertNotIn(secret, str(self.events))
            self.assertNotIn(secret, str(point.stage.data))

    def test_wrong_kind_ticket_origin_or_revision_never_reaches_driver(self):
        old, point = self.wait(), self.wait()
        count = len(self.views)
        with self.assertRaisesRegex(ValueError, "Event"):
            self.host().run(self.task, control=self.control(), resume=point, event={"kind": "other"})
        self.assertEqual(self.resume(point, "forged").status, "event_denied")
        self.assertEqual(self.resume(old).status, "event_denied")
        self.version = "doc@4"
        self.assertEqual(self.resume(point).status, "event_denied")
        self.assertEqual(len(self.views), count)
        self.assertEqual(len(self.reads), 2)

    def test_revocation_blocks_restore_before_advance(self):
        point = self.wait()
        self.granted = False
        result = self.resume(point)
        self.assertEqual((result.status, result.answer), ("service_denied", None))
        self.assertEqual(len(self.views), 2)

    def test_wait_does_not_bypass_dispatch_budget(self):
        limits = Limits(strategy_steps=2)
        point = self.wait(limits=limits)
        self.assertEqual(self.resume(point, limits=limits).status, "strategy_step_limit")
        self.assertEqual(len(self.reads), 1)

    def test_legacy_or_malformed_checkpoint_state_is_not_a_view(self):
        point = self.wait()
        for invalid in ({"value": "invalid"}, dict(point.stage.data, binding="other"),
                        dict(point.stage.data, used=["undeclared@1"]),
                        dict(point.stage.data, value={"kind": "raw", "text": {}})):
            restored = replace(point, stage=replace(point.stage, data=invalid))
            self.assertEqual(self.resume(restored).status, "invalid_driver_state")
        self.assertEqual(len(self.views), 2)

    def test_resume_checks_all_binding_identities(self):
        point = self.wait()
        for options in ({"driver": replace(DRIVER, version="2")}, {"scope": "other"},
                        {"policy": "changed"}, {"service": replace(self.service, version="2")}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "identity"):
                self.resume(point, **options)

    def test_pause_after_read_and_verify_once_without_repeating_it(self):
        control = self.control()

        def pause(run, query):
            result = self.lookup(run, query)
            control.pause()
            return result

        host = self.host(service=replace(self.service, invoke=pause))
        paused = host.run(self.task, control=control)
        self.assertEqual((paused.status, paused.checkpoint.stage.name), ("paused", "review"))
        waiting = host.run(self.task, control=self.control(), resume=paused.checkpoint)
        self.assertEqual(waiting.status, "waiting")
        self.receipts["private ticket"] = (waiting.run_id, self.task.task_id, self.version)
        completed = self.resume(waiting.checkpoint)
        self.assertEqual((completed.status, completed.tool_calls, len(self.reads)), ("completed", 1, 1))

    def test_delivery_policy_survives_a_driver_swap(self):
        early = replace(DRIVER, name="direct", advance=lambda view: Finish("doc@3"))
        result = self.host(driver=early).run(self.task, control=self.control())
        self.assertEqual((result.status, result.answer), ("delivery_denied", None))

    def test_wait_can_be_the_first_action(self):
        driver = Driver("inbox", "1", (), (SIGNAL,),
                        lambda view: Finish("awake") if view.signal else Wait(SIGNAL, "awake"))
        adapter = Managed(driver, scope="a", policy="inbox@1", allowed_signals=(SIGNAL,),
                          verify=lambda run, origin, previous, signal: previous is None and run.event["ok"] is True,
                          deliver=lambda run, view, text: view.signal == SIGNAL)
        host = Profile("inbox", strategy=adapter).build()
        point = host.run(self.task).checkpoint
        result = host.run(self.task, resume=point, event={"kind": SIGNAL, "ok": True})
        self.assertEqual(result.answer, "awake")

    def test_grants_never_turn_into_model_or_tool_permission(self):
        class Model:
            name = "unused"

            def decide(self, view):
                raise AssertionError("The model may not run")

        def request(run, text):
            return Value("response", run.decide().text)

        host = self.host(service=replace(self.service, invoke=request), model=Model())
        result = host.run(self.task, control=RunControl(authorize=lambda k, v: k == "service"))
        self.assertEqual((result.status, result.steps), ("model_forbidden", 0))
        result = self.host().run(self.task, control=RunControl(authorize=lambda k, v: k == "service"))
        self.assertEqual((result.status, result.tool_calls), ("tool_forbidden", 0))
        self.assertFalse(self.reads)
