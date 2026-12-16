"""Evaluate delivery evidence and consume an explicit verdict at most once."""

from copy import deepcopy

from ..contracts import Reply


class Delivery:
    def __init__(self, checks, *, read_state, append, emit):
        self.checks = checks
        self.read_state = read_state
        self.append = append
        self.emit = emit
        self.verdict = None

    def clear(self):
        self.verdict = None

    def accept(self, reply, step):
        """A matching rejection is final for this proposal. Approval needs unchanged evidence."""
        if not isinstance(reply, Reply):
            raise TypeError("A loop must return a Reply")
        checked, self.verdict = self.verdict, None
        if not self.checks:
            return True
        if checked is not None and checked[0] == reply:
            if not checked[1]:
                return False
            if checked[2] is not None and checked[2] == self.read_state():
                return True
        return self.evaluate(self.read_state(), reply, step)

    def check(self, reply, step, *, remember):
        self.clear()
        if not self.checks:
            return True
        state = self.read_state()
        # Frozen observations may contain mutable or uncopyable results.
        try:
            evidence = deepcopy(state) if remember else None
        except (TypeError, ValueError, RecursionError):
            evidence = None
        accepted = self.evaluate(state, reply, step)
        if remember:
            self.verdict = (reply, accepted, evidence if accepted else None)
        return accepted

    def evaluate(self, state, reply, step):
        for check in self.checks:
            feedback = check.check(state, reply)
            self.emit("finish_checked", step=step, check=check.name, accepted=feedback is None)
            if feedback is not None:
                self.append(feedback)
                return False
        return True
