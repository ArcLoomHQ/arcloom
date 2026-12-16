"""Per-attempt billing protocol, independent of the optional local ledger."""

from contextlib import contextmanager

from ..control.signals import current_control


def is_amount(value):
    return type(value) is int and value >= 0


class Ticket:
    sent = False
    tokens = None

    def dispatch(self):
        self.sent = True

    def usage(self, *counts):
        if counts and all(map(is_amount, counts)):
            self.tokens = sum(counts)


@contextmanager
def reserve(kind, name):
    """Use in a connector around a separately billed operation inside an active run."""
    signal = current_control()
    if signal is None or signal.account is None:
        yield Ticket()
    else:
        signal.check()
        with signal.account.reserve(kind, name) as ticket:
            yield ticket
