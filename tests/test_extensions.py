"""Rental extensions: exact extra days, conflicts and atomic rollback.

The shared fleet rates are GEN-1 100.00/day and DRILL-1 40.00/day, so a
two-asset rental costs 140.00 per extra day. START is Monday 09:00 UTC;
the default rental below is booked for two whole days, due Wednesday
09:00, and checked out at START.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import START, at, audit_actions, charges_for, seed_fleet, stamp
from kitward import bookings, extensions, ledger, maintenance, rentals, transfers
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

ACTOR = "tester"
DAILY_TOTAL = 14000  # GEN-1 10000 + DRILL-1 4000, snapshotted on the lines


def checked_out_rental(
    store: Store,
    *,
    asset_codes: tuple[str, ...] = ("GEN-1", "DRILL-1"),
    ends_at: datetime | None = None,
) -> int:
    """Book, confirm and check out a rental; return its rental id."""
    reservation = bookings.create_reservation(
        store, ACTOR, "CUST-1", START, ends_at or at(days=2), asset_codes=list(asset_codes)
    )
    bookings.confirm_reservation(store, ACTOR, int(reservation["id"]))
    rental = rentals.checkout(store, ACTOR, int(reservation["id"]), START, deposit_held_cents=70000)
    return int(rental["id"])


@pytest.fixture()
def rental_id(store: Store) -> int:
    seed_fleet(store)
    return checked_out_rental(store)


def rental_due(store: Store, rental_id: int) -> str:
    row = store.fetch_one("SELECT due_at FROM rentals WHERE id = ?", (rental_id,))
    assert row is not None
    return str(row["due_at"])


def test_quote_prices_one_extra_day_and_writes_nothing(store: Store, rental_id: int) -> None:
    charges_before = charges_for(store, rental_id)
    audit_before = audit_actions(store, "rental", rental_id)

    quote = extensions.quote_extension(store, rental_id, at(days=3))

    assert quote["rental_id"] == rental_id
    assert quote["customer_code"] == "CUST-1"
    assert quote["current_due_at"] == stamp(at(days=2))
    assert quote["new_due_at"] == stamp(at(days=3))
    assert quote["extra_days"] == 1
    assert quote["daily_rate_cents"] == DAILY_TOTAL
    assert quote["charge_cents"] == DAILY_TOTAL
    assert quote["lines"] == [
        {
            "asset_code": "DRILL-1",
            "daily_rate_cents": 4000,
            "extra_days": 1,
            "charge_cents": 4000,
        },
        {
            "asset_code": "GEN-1",
            "daily_rate_cents": 10000,
            "extra_days": 1,
            "charge_cents": 10000,
        },
    ]
    assert quote["available"] is True
    assert quote["conflicts"] == []
    # Read-only: due date, charges and audit are exactly as before.
    assert rental_due(store, rental_id) == stamp(at(days=2))
    assert charges_for(store, rental_id) == charges_before
    assert audit_actions(store, "rental", rental_id) == audit_before


def test_extend_charges_moves_due_and_reservation_and_audits(store: Store, rental_id: int) -> None:
    assert ledger.customer_balance_cents(store, "CUST-1") == 28000

    result = extensions.extend_rental(store, ACTOR, rental_id, at(days=4))

    assert result["due_at"] == stamp(at(days=4))
    assert result["status"] == "out"
    extension = result["extension"]
    assert extension["previous_due_at"] == stamp(at(days=2))
    assert extension["new_due_at"] == stamp(at(days=4))
    assert extension["extra_days"] == 2
    assert extension["daily_rate_cents"] == DAILY_TOTAL
    assert extension["charge_cents"] == 2 * DAILY_TOTAL
    assert extension["charge"]["kind"] == "rental"
    assert extension["charge"]["amount_cents"] == 28000
    assert "extension 2 day(s)" in str(extension["charge"]["note"])
    # The reservation window moved too, so later bookings see the hold.
    reservation = bookings.get_reservation(store, int(result["reservation_id"]))
    assert reservation["ends_at"] == stamp(at(days=4))
    assert ledger.customer_balance_cents(store, "CUST-1") == 56000
    assert audit_actions(store, "rental", rental_id)[-1] == "rental.extend"
    detail = store.fetch_one(
        "SELECT detail FROM audit_log WHERE entity = 'rental' AND entity_id = ? "
        "AND action = 'rental.extend'",
        (rental_id,),
    )
    assert detail is not None
    assert stamp(at(days=2)) in str(detail["detail"])
    assert stamp(at(days=4)) in str(detail["detail"])
    assert "28000 cents" in str(detail["detail"])


def test_extension_blocks_a_later_booking_over_the_new_window(store: Store, rental_id: int) -> None:
    extensions.extend_rental(store, ACTOR, rental_id, at(days=3))

    draft = bookings.create_reservation(
        store, ACTOR, "CUST-2", at(days=2), at(days=3), asset_codes=["GEN-1"]
    )
    with pytest.raises(ConflictError) as caught:
        bookings.confirm_reservation(store, ACTOR, int(draft["id"]))
    assert caught.value.code == "booking_conflict"


def test_grace_extension_is_free_and_cannot_be_chained(store: Store, rental_id: int) -> None:
    quote = extensions.quote_extension(store, rental_id, at(days=2, hours=2))
    assert quote["extra_days"] == 0
    assert quote["charge_cents"] == 0

    result = extensions.extend_rental(store, ACTOR, rental_id, at(days=2, hours=2))
    assert result["extension"]["extra_days"] == 0
    assert result["extension"]["charge"] is None
    assert len(charges_for(store, rental_id)) == 1  # only the quoted rental charge

    # One second past the grace bills a day, even after a free extension
    # already spent it: the count is cumulative from the booking start.
    quote = extensions.quote_extension(store, rental_id, at(days=2, hours=2, seconds=1))
    assert quote["extra_days"] == 1
    assert quote["charge_cents"] == DAILY_TOTAL
    result = extensions.extend_rental(store, ACTOR, rental_id, at(days=2, hours=2, seconds=1))
    assert result["extension"]["charge_cents"] == DAILY_TOTAL
    assert rental_due(store, rental_id) == stamp(at(days=2, hours=2, seconds=1))


def test_booking_that_used_its_grace_bills_from_the_due_instant(store: Store) -> None:
    seed_fleet(store)
    # A 26-hour hire bills one day, spending the two-hour grace.
    rental_id = checked_out_rental(store, ends_at=at(hours=26))

    quote = extensions.quote_extension(store, rental_id, at(hours=27))

    assert quote["extra_days"] == 1
    assert quote["charge_cents"] == DAILY_TOTAL


def test_extension_uses_snapshotted_rates_not_current_prices(store: Store, rental_id: int) -> None:
    store.connection.execute("UPDATE assets SET daily_rate_cents = 99999 WHERE code = 'GEN-1'")

    quote = extensions.quote_extension(store, rental_id, at(days=3))

    assert quote["daily_rate_cents"] == DAILY_TOTAL
    assert quote["charge_cents"] == DAILY_TOTAL


def test_conflicting_booking_is_quoted_and_refused_atomically(store: Store, rental_id: int) -> None:
    other = bookings.create_reservation(
        store, ACTOR, "CUST-2", at(days=3), at(days=4), asset_codes=["GEN-1"]
    )
    bookings.confirm_reservation(store, ACTOR, int(other["id"]))

    # Extending up to the other booking's start only touches it: free.
    touching = extensions.quote_extension(store, rental_id, at(days=3))
    assert touching["available"] is True

    quote = extensions.quote_extension(store, rental_id, at(days=4))
    assert quote["available"] is False
    assert quote["extra_days"] == 2
    assert quote["charge_cents"] == 2 * DAILY_TOTAL
    assert len(quote["conflicts"]) == 1
    conflict = quote["conflicts"][0]
    assert conflict["asset_code"] == "GEN-1"
    assert conflict["kind"] == "booking"
    assert conflict["id"] == other["id"]
    assert conflict["status"] == "confirmed"
    assert conflict["starts_at"] == stamp(at(days=3))
    assert conflict["ends_at"] == stamp(at(days=4))

    charges_before = charges_for(store, rental_id)
    audit_before = audit_actions(store, "rental", rental_id)
    with pytest.raises(ConflictError) as caught:
        extensions.extend_rental(store, ACTOR, rental_id, at(days=4))
    assert caught.value.code == "booking_conflict"
    assert "GEN-1" in caught.value.message
    # Rollback: due date, reservation window, charges and audit unchanged.
    assert rental_due(store, rental_id) == stamp(at(days=2))
    reservation = bookings.get_reservation(store, 1)
    assert reservation["ends_at"] == stamp(at(days=2))
    assert charges_for(store, rental_id) == charges_before
    assert audit_actions(store, "rental", rental_id) == audit_before


def test_maintenance_and_transfer_block_the_extension(store: Store, rental_id: int) -> None:
    maintenance.schedule_maintenance(store, ACTOR, "DRILL-1", "service", at(days=2), at(days=3))
    transfers.plan_transfer(store, ACTOR, "GEN-1", "SOUTH", at(days=3), at(days=4))

    quote = extensions.quote_extension(store, rental_id, at(days=4))

    assert quote["available"] is False
    kinds = {(conflict["asset_code"], conflict["kind"]) for conflict in quote["conflicts"]}
    assert kinds == {("DRILL-1", "maintenance"), ("GEN-1", "transfer")}
    with pytest.raises(ConflictError) as caught:
        extensions.extend_rental(store, ACTOR, rental_id, at(days=4))
    assert caught.value.code == "booking_conflict"
    assert rental_due(store, rental_id) == stamp(at(days=2))


def test_touching_maintenance_does_not_block(store: Store, rental_id: int) -> None:
    maintenance.schedule_maintenance(store, ACTOR, "GEN-1", "service", at(days=3), at(days=4))

    result = extensions.extend_rental(store, ACTOR, rental_id, at(days=3))

    assert result["extension"]["extra_days"] == 1
    assert result["due_at"] == stamp(at(days=3))


def test_unbookable_asset_status_blocks_the_extension(store: Store, rental_id: int) -> None:
    store.connection.execute("UPDATE assets SET status = 'retired' WHERE code = 'GEN-1'")

    quote = extensions.quote_extension(store, rental_id, at(days=3))

    assert quote["available"] is False
    assert quote["conflicts"][0]["kind"] == "status"
    assert quote["conflicts"][0]["status"] == "retired"
    with pytest.raises(ConflictError):
        extensions.extend_rental(store, ACTOR, rental_id, at(days=3))


def test_asset_still_out_on_another_rental_blocks(store: Store, rental_id: int) -> None:
    # Data the checkout guard should prevent: GEN-1 also out elsewhere,
    # on a reservation window that does not overlap the extension.
    with store.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, created_at) VALUES (2, ?, ?, 'fulfilled', "
            "10000, 50000, ?)",
            (stamp(at(days=-5)), stamp(at(days=-4)), stamp(START)),
        )
        other_reservation = int(cursor.lastrowid or 0)
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, 1, 10000, 50000)",
            (other_reservation,),
        )
        conn.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, "
            "deposit_held_cents, created_at) VALUES (?, ?, ?, 'out', 0, ?)",
            (other_reservation, stamp(at(days=-5)), stamp(at(days=-4)), stamp(START)),
        )

    quote = extensions.quote_extension(store, rental_id, at(days=3))

    assert quote["available"] is False
    assert [conflict["kind"] for conflict in quote["conflicts"]] == ["rental"]


def test_returned_rental_cannot_be_extended_or_quoted(store: Store, rental_id: int) -> None:
    rentals.return_rental(store, ACTOR, rental_id, at(days=2))

    with pytest.raises(StateError) as caught:
        extensions.quote_extension(store, rental_id, at(days=3))
    assert caught.value.code == "not_out"
    with pytest.raises(StateError) as caught:
        extensions.extend_rental(store, ACTOR, rental_id, at(days=3))
    assert caught.value.code == "not_out"


def test_unknown_rental_is_not_found(store: Store, rental_id: int) -> None:
    with pytest.raises(NotFoundError) as caught:
        extensions.quote_extension(store, 999, at(days=3))
    assert caught.value.code == "not_found"
    with pytest.raises(NotFoundError):
        extensions.extend_rental(store, ACTOR, 999, at(days=3))


@pytest.mark.parametrize("new_due", [at(days=2), at(days=1), START])
def test_new_due_must_move_forward(store: Store, rental_id: int, new_due: datetime) -> None:
    with pytest.raises(ValidationError) as caught:
        extensions.quote_extension(store, rental_id, new_due)
    assert caught.value.code == "bad_window"
    with pytest.raises(ValidationError):
        extensions.extend_rental(store, ACTOR, rental_id, new_due)
    assert rental_due(store, rental_id) == stamp(at(days=2))


def test_naive_or_text_new_due_is_refused(store: Store, rental_id: int) -> None:
    with pytest.raises(ValidationError) as caught:
        extensions.quote_extension(store, rental_id, datetime(2026, 2, 5, 9, 0))
    assert caught.value.code == "bad_time"
    with pytest.raises(ValidationError) as caught:
        extensions.extend_rental(store, ACTOR, rental_id, "2026-02-05T09:00:00Z")  # type: ignore[arg-type]
    assert caught.value.code == "bad_time"


def test_offset_new_due_is_stored_as_utc(store: Store, rental_id: int) -> None:
    plus_two = timezone(timedelta(hours=2))
    result = extensions.extend_rental(store, ACTOR, rental_id, at(days=3).astimezone(plus_two))

    assert result["due_at"] == stamp(at(days=3))
    assert result["extension"]["extra_days"] == 1


def test_sub_second_new_due_is_canonicalised_before_pricing(store: Store, rental_id: int) -> None:
    # Stored instants have second precision: 2h00m00.5s past due is the
    # grace boundary exactly once canonicalised, so it stays free.
    result = extensions.extend_rental(
        store, ACTOR, rental_id, at(days=2, hours=2) + timedelta(microseconds=500000)
    )

    assert result["due_at"] == stamp(at(days=2, hours=2))
    assert result["extension"]["extra_days"] == 0
    assert result["extension"]["charge_cents"] == 0


def test_blank_actor_and_bad_rental_id_are_refused(store: Store, rental_id: int) -> None:
    with pytest.raises(ValidationError):
        extensions.extend_rental(store, "  ", rental_id, at(days=3))
    with pytest.raises(ValidationError):
        extensions.extend_rental(store, ACTOR, 0, at(days=3))
    with pytest.raises(ValidationError):
        extensions.quote_extension(store, True, at(days=3))  # type: ignore[arg-type]
    assert rental_due(store, rental_id) == stamp(at(days=2))


def test_second_extension_prices_from_the_moved_due(store: Store, rental_id: int) -> None:
    extensions.extend_rental(store, ACTOR, rental_id, at(days=3))

    result = extensions.extend_rental(store, ACTOR, rental_id, at(days=5))

    assert result["extension"]["previous_due_at"] == stamp(at(days=3))
    assert result["extension"]["extra_days"] == 2
    assert result["extension"]["charge_cents"] == 2 * DAILY_TOTAL
    # Quoted 2 days + 1 + 2 extension days, all at the snapshot total.
    assert ledger.customer_balance_cents(store, "CUST-1") == 5 * DAILY_TOTAL


def test_huge_rental_id_is_refused_typed(store: Store, rental_id: int) -> None:
    with pytest.raises(ValidationError) as caught:
        extensions.quote_extension(store, 10**30, at(days=3))
    assert caught.value.code == "bad_int"
    with pytest.raises(ValidationError) as caught:
        extensions.extend_rental(store, ACTOR, 10**30, at(days=3))
    assert caught.value.code == "bad_int"
    assert rental_due(store, rental_id) == stamp(at(days=2))


def _priced_rental(
    store: Store, days: int, asset: str = "GEN-1", **kwargs: object
) -> tuple[int, dict]:
    from kitward.pricing import PricingRule

    reservation = bookings.create_reservation(
        store,
        ACTOR,
        "CUST-1",
        START,
        at(days=days),
        asset_codes=[asset],
        pricing_rule=PricingRule(weekend_uplift_percent=20, customer_discount_percent=10),
        **kwargs,  # type: ignore[arg-type]
    )
    bookings.confirm_reservation(store, ACTOR, int(reservation["id"]))
    rental = rentals.checkout(store, ACTOR, int(reservation["id"]), START, deposit_held_cents=50000)
    return int(rental["id"]), reservation


def test_extension_uses_stored_customer_discount(store: Store) -> None:
    seed_fleet(store)
    rental_id, _ = _priced_rental(store, 2)
    quote = extensions.quote_extension(store, rental_id, at(days=5))
    assert quote["extra_days"] == 3
    assert quote["customer_discount_percent"] == 10
    # Wed/Thu/Fri blocks: no weekend uplift; 3 x 100.00 less 10% = 270.00.
    assert quote["plain_cents"] == 30000
    assert quote["discount_cents"] == 3000
    assert quote["charge_cents"] == 27000
    result = extensions.extend_rental(store, ACTOR, rental_id, at(days=5))
    assert result["extension"]["charge_cents"] == 27000


def test_eight_days_once_equals_five_plus_extension_three(store: Store) -> None:
    seed_fleet(store)
    store.connection.execute("UPDATE assets SET daily_rate_cents = 10000 WHERE code = 'GEN-2'")
    _, eight = _priced_rental(store, 8)
    rental_id, five = _priced_rental(store, 5, asset="GEN-2")
    quote = extensions.quote_extension(store, rental_id, at(days=8))
    assert (
        int(five["quoted_cents"]) + int(quote["charge_cents"])
        == int(eight["quoted_cents"])
        == 75600
    )


def test_extension_quote_states_waiver_terms(store: Store) -> None:
    seed_fleet(store)
    rental_id, _ = _priced_rental(store, 2, damage_waiver_percent=10)
    quote = extensions.quote_extension(store, rental_id, at(days=5))
    assert "no further waiver fee" in quote["waiver_note"]
    assert "covered at no extra fee" in quote["waiver_note"]


def test_old_booking_without_stored_rule_states_discount_not_recorded(
    store: Store,
) -> None:
    seed_fleet(store)
    rental_id, _ = _priced_rental(store, 2)
    # Simulate a pre-migration-22 booking: quoted with a discount the
    # stored rule no longer names.
    store.connection.execute(
        "UPDATE reservations SET pricing_customer_discount_percent = 0, "
        "pricing_weekend_uplift_percent = 0"
    )
    quote = extensions.quote_extension(store, rental_id, at(days=5))
    assert quote["charge_cents"] == 30000
    assert "discount on it is not recorded" in quote["pricing_note"]
