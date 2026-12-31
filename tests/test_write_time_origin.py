"""Money movements carry their event time, not the write time.

Hand figures: GEN-1 is 100.00/day with a 500.00 deposit, GEN-2 is
150.00/day with a 750.00 deposit. Two days from 2026-02-02 quote
200.00. A swap on 2026-02-03 reprices the one remaining day by
+50.00 and tops the deposit up by 250.00. A delivery fee of 27.50 is
scheduled for 2026-02-03. Returning on 2026-02-05 is one late day at
the swapped 150.00 rate, plus 10.00 damage and 5.00 cleaning. Every
charge and deposit payment must be dated by its event above, however
late the recording happens. The delivery trip is already past by
the recording day (the desk day, 2026-12-31, in the test world),
so its fee keeps the trip day, 2026-02-03.
"""

from __future__ import annotations

from datetime import datetime, timezone

from conftest import START, at, seed_fleet
from kitward import bookings, deliveries, rental_swap, rentals
from kitward.store import Store

ACTOR = "tester"
UTC = timezone.utc


def test_movements_are_dated_by_their_event(store: Store) -> None:
    seed_fleet(store)
    reservation = bookings.create_reservation(
        store, ACTOR, "CUST-1", START, at(days=2), asset_codes=["GEN-1"]
    )
    bookings.confirm_reservation(store, ACTOR, int(reservation["id"]))
    rental = rentals.checkout(store, ACTOR, int(reservation["id"]), START, deposit_held_cents=50000)
    rental_id = int(rental["id"])
    rental_swap.swap_asset(
        store,
        ACTOR,
        rental_id,
        "GEN-1",
        "GEN-2",
        datetime(2026, 2, 3, 9, 0, tzinfo=UTC),
        deposit_delta_cents=25000,
        charge_dearer=True,
    )
    deliveries.schedule_delivery(
        store,
        ACTOR,
        rental_id,
        "delivery",
        "14 Quarry Road",
        datetime(2026, 2, 3, 10, 0, tzinfo=UTC),
        fee_cents=2750,
    )
    rentals.return_rental(
        store,
        ACTOR,
        rental_id,
        datetime(2026, 2, 5, 9, 0, tzinfo=UTC),
        damage_cents=1000,
        cleaning_cents=500,
    )
    charges = [
        (row["kind"], row["amount_cents"], row["created_at"])
        for row in store.fetch_all(
            "SELECT kind, amount_cents, created_at FROM charges WHERE rental_id = ? ORDER BY id",
            (rental_id,),
        )
    ]
    assert charges[:2] == [
        ("rental", 20000, "2026-02-02T09:00:00Z"),
        ("rental", 5000, "2026-02-03T09:00:00Z"),
    ]
    assert charges[2] == ("delivery", 2750, "2026-02-03T10:00:00Z")
    assert charges[3:] == [
        ("late", 15000, "2026-02-05T09:00:00Z"),
        ("damage", 1000, "2026-02-05T09:00:00Z"),
        ("cleaning", 500, "2026-02-05T09:00:00Z"),
    ]
    payments = [
        (row["kind"], row["amount_cents"], row["created_at"])
        for row in store.fetch_all(
            "SELECT kind, amount_cents, created_at FROM payments WHERE rental_id = ? ORDER BY id",
            (rental_id,),
        )
    ]
    assert payments == [
        ("deposit", 50000, "2026-02-02T09:00:00Z"),
        ("deposit", 25000, "2026-02-03T09:00:00Z"),
    ]
