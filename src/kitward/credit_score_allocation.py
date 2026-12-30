"""Settlement allocation for customer credit scores.

Split from kitward.customer_credit_score at the allocation seam:
one rental obligation per episode, with settlements applied to
their tied rental first and refunds reopening the newest debt.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.timeparse import parse_instant


class Episode:
    """One rental obligation and the settlements allocated to it."""

    def __init__(self, row: dict[str, Any], terms_days: int) -> None:
        self.rental_id = int(row["rental_id"])
        self.obligation_cents = int(row["charges_cents"])
        self.deadline = parse_instant(str(row["due_at"]), field="due_at") + timedelta(
            days=terms_days
        )
        self.allocated_cents = 0
        self.writeoff_cents = 0
        self.settled_at: datetime | None = None

    @property
    def outstanding_cents(self) -> int:
        return self.obligation_cents - self.allocated_cents

    def apply(self, amount_cents: int, *, writeoff: bool, at: datetime) -> int:
        """Allocate up to the outstanding amount; return the amount taken."""
        taken = min(amount_cents, self.outstanding_cents)
        if taken <= 0:
            return 0
        was_settled = self.outstanding_cents == 0
        self.allocated_cents += taken
        if writeoff:
            self.writeoff_cents += taken
        if not was_settled and self.outstanding_cents == 0:
            self.settled_at = at
        return taken

    def unapply(self, amount_cents: int) -> int:
        """Reopen up to the allocated amount; return the amount reopened."""
        reopened = min(amount_cents, self.allocated_cents)
        if reopened <= 0:
            return 0
        self.allocated_cents -= reopened
        # The write-off share only shrinks once ordinary settlements
        # no longer cover the remaining allocated amount.
        self.writeoff_cents = min(self.writeoff_cents, self.allocated_cents)
        if self.outstanding_cents > 0:
            self.settled_at = None
        return reopened


def allocate(episodes: list[Episode], events: list[dict[str, Any]]) -> tuple[int, int]:
    """Apply events; return unallocated credit and refunds (see module)."""
    by_rental = {episode.rental_id: episode for episode in episodes}
    credit = 0
    unallocated_refunds = 0
    for event in events:
        signed = int(event["signed_cents"])
        at = parse_instant(str(event["created_at"]), field="created_at")
        tied = by_rental.get(int(event["rental_id"])) if event["rental_id"] else None
        if signed > 0:
            remaining = signed
            order = ([tied] if tied is not None else []) + [
                episode for episode in episodes if episode is not tied
            ]
            for episode in order:
                if remaining == 0:
                    break
                remaining -= episode.apply(remaining, writeoff=event["kind"] == "writeoff", at=at)
            credit += remaining
        elif signed < 0:
            remaining = -signed
            order = ([tied] if tied is not None else []) + [
                episode for episode in reversed(episodes) if episode is not tied
            ]
            for episode in order:
                if remaining == 0:
                    break
                remaining -= episode.unapply(remaining)
            unallocated_refunds += remaining
    return credit, unallocated_refunds
