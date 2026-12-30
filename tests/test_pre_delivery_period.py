"""A period statement places charges in the period they belong to.

Hand numbers: one drill at 25.00 a day for two days quotes 50.00, the
deposit held is 100.00, and damage at return is 10.00. A checkout dated
2027-06-01 typed in 2026 must not put its 50.00 charge into a 2026
statement while its 100.00 custody line stays in 2027; the 2027
statement carries both, closing at 60.00 owed and 100.00 held after
the 2027-06-03 return with 10.00 damage.
"""

from __future__ import annotations

from datetime import datetime, timezone

from conftest import insert_asset, insert_category, insert_customer, insert_depot
from kitward import bookings, rentals
from kitward.ledger_reports import customer_statement
from kitward.store import Store


def _at(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, 9, tzinfo=timezone.utc)


def test_future_checkout_charge_stays_in_its_period(store: Store) -> None:
    depot_id = insert_depot(store, "MAIN")
    category_id = insert_category(store, "TOOLS")
    insert_asset(store, "DRILL-1", depot_id, category_id)
    insert_customer(store, "CUST-1")
    # The seeded asset bills 100.00 a day; set the hand rate first.
    with store.transaction() as conn:
        conn.execute(
            "UPDATE assets SET daily_rate_cents = 2500, deposit_cents = 10000 "
            "WHERE code = 'DRILL-1'"
        )
    reservation = bookings.create_reservation(
        store, "tester", "CUST-1", _at(2027, 6, 1), _at(2027, 6, 3), ["DRILL-1"]
    )
    assert reservation["quoted_cents"] == 5000
    bookings.confirm_reservation(store, "tester", int(reservation["id"]))
    rental = rentals.checkout(
        store, "tester", int(reservation["id"]), _at(2027, 6, 1), deposit_held_cents=10000
    )
    rentals.return_rental(store, "tester", int(rental["id"]), _at(2027, 6, 3), damage_cents=1000)

    before = customer_statement(store, "CUST-1", _at(2026, 1, 1), _at(2027, 1, 1))
    assert before["lines"] == []
    assert before["closing_balance_cents"] == 0
    assert before["closing_custody_held_cents"] == 0

    period = customer_statement(store, "CUST-1", _at(2027, 1, 1), _at(2028, 1, 1))
    assert [(line["kind"], line["amount_cents"]) for line in period["lines"]] == [
        ("deposit_held", 10000),
        ("rental", 5000),
        ("damage", 1000),
    ]
    assert period["closing_balance_cents"] == 6000
    assert period["closing_custody_held_cents"] == 10000
