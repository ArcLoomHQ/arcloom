"""Reserve one dispatch or use the optional local quota ledger."""

from typing import TYPE_CHECKING

from .. import resolve_export

if TYPE_CHECKING:
    from .admission import reserve, Ticket
    from .quota import Account, Ledger, Limit, Rate


EXPORTS = {
    "reserve": "billing.admission",
    "Ticket": "billing.admission",
    "Account": "billing.quota",
    "Ledger": "billing.quota",
    "Limit": "billing.quota",
    "Rate": "billing.quota",
}
__all__ = list(EXPORTS)


def __getattr__(name):
    return resolve_export(globals(), EXPORTS, name)


def __dir__():
    return sorted(set(globals()) | set(__all__))
