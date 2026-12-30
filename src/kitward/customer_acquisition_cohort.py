"""Customer acquisition cohort loading.

The register and completed-rental reads behind the acquisition
report: who was registered at ``as_of``, when their first completed
hire checked out, and what completed rentals brought in by checkout
month. Judging conversion, speed and growth stays in
:mod:`kitward.customer_acquisition`; this layer only loads facts,
excluding registrations after ``as_of`` and counting them beside.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def month_index(moment: datetime) -> int:
    return moment.year * 12 + moment.month - 1


def _customers(store: Store) -> list[dict[str, Any]]:
    return store.fetch_all(
        "SELECT code AS customer_code, created_at AS registered_at FROM customers ORDER BY code",
        (),
    )


def _completed_rentals(store: Store, as_of_text: str) -> list[dict[str, Any]]:
    """Completed rentals with net spend, one set-based query.

    Charges are aggregated per rental in a subquery first so the join
    can never fan a rental out into one row per charge.
    """
    return store.fetch_all(
        "SELECT c.code AS customer_code, r.checked_out_at AS checked_out_at, "
        "COALESCE(ch.spend_cents, 0) AS spend_cents "
        "FROM rentals r "
        "JOIN reservations res ON res.id = r.reservation_id "
        "JOIN customers c ON c.id = res.customer_id "
        "LEFT JOIN (SELECT rental_id, SUM(amount_cents) AS spend_cents FROM charges "
        "WHERE created_at <= ? GROUP BY rental_id) ch ON ch.rental_id = r.id "
        "WHERE r.returned_at IS NOT NULL AND r.returned_at <= ? "
        "ORDER BY c.code, r.checked_out_at, r.id",
        (as_of_text, as_of_text),
    )


class Customer:
    """One registered customer's acquisition facts at ``as_of``."""

    def __init__(self, code: str, registered_at: datetime) -> None:
        self.code = code
        self.registered_at = registered_at
        self.first_checkout: datetime | None = None
        self.first_hire_cents = 0
        self.completed_rentals = 0
        self.spend_cents = 0

    @property
    def acquired(self) -> bool:
        return self.first_checkout is not None

    @property
    def wait_seconds(self) -> int | None:
        if self.first_checkout is None:
            return None
        return int((self.first_checkout - self.registered_at).total_seconds())


def load(store: Store, moment: datetime) -> tuple[list[Customer], dict[int, dict[str, int]], int]:
    """Customers, completed-rental revenue by checkout month, excluded.

    The monthly revenue map carries every completed rental checked
    out that month; the new-customer share of it is derived later
    from first hires, so the two views cannot disagree.
    """
    as_of_text = format_instant(moment)
    customers: dict[str, Customer] = {}
    excluded = 0
    for row in _customers(store):
        registered_at = parse_instant(str(row["registered_at"]), field="registered_at")
        if registered_at > moment:
            excluded += 1
            continue
        customers[str(row["customer_code"])] = Customer(str(row["customer_code"]), registered_at)
    monthly: dict[int, dict[str, int]] = {}
    for rental in _completed_rentals(store, as_of_text):
        customer = customers.get(str(rental["customer_code"]))
        if customer is None:
            # Registered after as_of but with a completed hire before
            # it: direct database writes only. The rental belongs to
            # no cohort the past could see, so it is left out whole.
            continue
        checkout = parse_instant(str(rental["checked_out_at"]), field="checked_out_at")
        spend = int(rental["spend_cents"])
        customer.completed_rentals += 1
        customer.spend_cents += spend
        # Rentals arrive oldest first per customer, so the first one
        # seen is the acquisition; later hires are returning revenue.
        if customer.first_checkout is None:
            customer.first_checkout = checkout
            customer.first_hire_cents = spend
        bucket = monthly.setdefault(month_index(checkout), {"rentals": 0, "revenue_cents": 0})
        bucket["rentals"] += 1
        bucket["revenue_cents"] += spend
    return list(customers.values()), monthly, excluded
