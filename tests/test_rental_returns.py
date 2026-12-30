from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import balance_cents, charge_pairs, raises_code
from kitward import ledger, rentals
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store
from test_rentals import (
    END,
    START,
    checked_out,
    seed_asset,
    seed_customer,
    seed_reservation,
    two_asset_reservation,
)

UTC = timezone.utc


# -- return -----------------------------------------------------------------


def test_return_on_time_and_within_grace_adds_no_charges(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    result = rentals.return_rental(store, actor, rental["id"], END + timedelta(hours=2))
    assert result["status"] == "returned"
    assert result["returned_at"] == "2026-01-07T11:00:00Z"
    assert result["late_days"] == 0
    assert result["charges_added"] == []
    assert balance_cents(store) == 40_000


def test_return_one_second_past_grace_is_one_late_day(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    result = rentals.return_rental(store, actor, rental["id"], END + timedelta(hours=2, seconds=1))
    assert result["late_days"] == 1
    # One day at the summed line rates: 150.00 + 50.00.
    assert charge_pairs(result["charges_added"]) == [("late", 20_000)]
    assert balance_cents(store) == 60_000


def test_return_two_late_days(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    # Due Jan 7 09:00, grace to 11:00; Jan 9 10:00 is 1 day 23 hours past grace.
    returned = datetime(2026, 1, 9, 10, 0, tzinfo=UTC)
    result = rentals.return_rental(store, actor, rental["id"], returned)
    assert result["late_days"] == 2
    assert charge_pairs(result["charges_added"]) == [("late", 40_000)]


def test_return_damage_and_cleaning_charges(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    result = rentals.return_rental(
        store,
        actor,
        rental["id"],
        END,
        damage_cents=12_345,
        cleaning_cents=3_000,
        note="bent tooth, muddy cab",
    )
    assert charge_pairs(result["charges_added"]) == [("damage", 12_345), ("cleaning", 3_000)]
    assert balance_cents(store) == 40_000 + 12_345 + 3_000


def test_return_rejects_negative_amounts(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    with raises_code(ValidationError, "bad_money"):
        rentals.return_rental(store, actor, rental["id"], END, damage_cents=-100)


def test_return_before_checkout_is_refused(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    with raises_code(ValidationError, "return_before_checkout"):
        rentals.return_rental(store, actor, rental["id"], START - timedelta(seconds=1))


def test_double_return_is_refused(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    rentals.return_rental(store, actor, rental["id"], END)
    with raises_code(StateError, "not_out"):
        rentals.return_rental(store, actor, rental["id"], END)


def test_return_unknown_rental(store: Store, actor: str) -> None:
    with pytest.raises(NotFoundError):
        rentals.return_rental(store, actor, 999, END)


def single_asset_rental(store: Store, actor: str, meter_hours: int = 1_200) -> tuple[dict, int]:
    customer_id = seed_customer(store)
    asset = seed_asset(store, "GEN-1", 8_000, meter_hours=meter_hours)
    reservation_id = seed_reservation(store, customer_id, [(asset, 8_000)], quoted_cents=16_000)
    return rentals.checkout(store, actor, reservation_id, START), asset


def test_meter_reading_updates_single_asset(store: Store, actor: str) -> None:
    rental, asset = single_asset_rental(store, actor)
    rentals.return_rental(store, actor, rental["id"], END, meter_hours=1_260)
    row = store.fetch_one("SELECT meter_hours FROM assets WHERE id = ?", (asset,))
    assert row is not None and row["meter_hours"] == 1_260


def test_meter_must_not_go_backwards(store: Store, actor: str) -> None:
    rental, _asset = single_asset_rental(store, actor, meter_hours=1_200)
    with raises_code(ValidationError, "meter_backwards"):
        rentals.return_rental(store, actor, rental["id"], END, meter_hours=1_199)
    # The failed return left the rental out.
    assert rentals.list_rentals(store, status="out")[0]["id"] == rental["id"]


def test_meter_refused_for_multi_asset_rental(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    with raises_code(ValidationError, "meter_needs_single_asset"):
        rentals.return_rental(store, actor, rental["id"], END, meter_hours=10)


# -- deposit refunds --------------------------------------------------------


def test_refund_deposit_partial_then_rest(store: Store, actor: str) -> None:
    rental = checked_out(store, actor, deposit_held_cents=25_000)
    rentals.return_rental(store, actor, rental["id"], END)
    first = ledger.refund_deposit(store, actor, rental["id"], 10_000, method="cash")
    assert first["kind"] == "refund"
    assert first["deposit_refunded_cents"] == 10_000
    assert first["deposit_remaining_cents"] == 15_000
    second = ledger.refund_deposit(store, actor, rental["id"], 15_000, note="all clear")
    assert second["deposit_remaining_cents"] == 0
    statement = ledger.rental_statement(store, rental["id"])
    assert statement["deposit_held_cents"] == 25_000
    assert statement["deposit_refunded_cents"] == 25_000


@pytest.mark.parametrize(
    ("held", "already_refunded", "too_much"),
    [(25_000, 20_000, 5_001), (0, 0, 1)],
)
def test_refund_deposit_capped_at_held(
    store: Store, actor: str, held: int, already_refunded: int, too_much: int
) -> None:
    rental = checked_out(store, actor, deposit_held_cents=held)
    rentals.return_rental(store, actor, rental["id"], END)
    if already_refunded:
        ledger.refund_deposit(store, actor, rental["id"], already_refunded)
    with raises_code(ConflictError, "deposit_exceeded"):
        ledger.refund_deposit(store, actor, rental["id"], too_much)
    # Exactly the remainder is still allowed after the refused attempt.
    remainder = held - already_refunded
    if remainder:
        ledger.refund_deposit(store, actor, rental["id"], remainder)


def test_refund_deposit_before_return_is_refused(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    with raises_code(StateError, "not_returned"):
        ledger.refund_deposit(store, actor, rental["id"], 1_000)


def test_paying_charges_in_full_then_refunding_deposit_settles_to_zero(
    store: Store, actor: str
) -> None:
    # Regression: a deposit refund is custody money going back, not a
    # settlement movement, so it must not push a settled balance back up.
    rental = checked_out(store, actor, deposit_held_cents=25_000)
    rentals.return_rental(store, actor, rental["id"], END)
    # Charges are the 400.00 quoted rental; pay them in full.
    ledger.record_payment(store, actor, "CUST-1", 40_000, rental_id=rental["id"])
    assert balance_cents(store) == 0
    ledger.refund_deposit(store, actor, rental["id"], 25_000)
    assert balance_cents(store) == 0
    statement = ledger.rental_statement(store, rental["id"])
    assert statement["charges_cents"] == 40_000
    assert statement["payments_cents"] == 40_000
    assert statement["balance_cents"] == 0
    assert statement["deposit_refunded_cents"] == 25_000


# -- return entry-point regressions ------------------------------------------


def test_fractional_checkout_and_return_instants_are_refused(store: Store, actor: str) -> None:
    reservation_id = two_asset_reservation(store)
    with raises_code(ValidationError, "bad_time"):
        rentals.checkout(store, actor, reservation_id, START + timedelta(microseconds=500000))
    assert rentals.list_rentals(store) == []

    rental = rentals.checkout(store, actor, reservation_id, START)
    # Half a second past the two-hour grace would bill a late day on the
    # untruncated instant while the stored return truncates inside it.
    with raises_code(ValidationError, "bad_time"):
        rentals.return_rental(
            store, actor, rental["id"], END + timedelta(hours=2, microseconds=500000)
        )
    assert rentals.list_rentals(store, status="out")[0]["id"] == rental["id"]


def test_huge_meter_hours_are_refused_typed(store: Store, actor: str) -> None:
    customer_id = seed_customer(store)
    asset = seed_asset(store, "EXC-1", 15_000)
    reservation_id = seed_reservation(store, customer_id, [(asset, 15_000)])
    rental = rentals.checkout(store, actor, reservation_id, START)
    with raises_code(ValidationError, "bad_int"):
        rentals.return_rental(store, actor, rental["id"], END, meter_hours=10**30)
    assert rentals.list_rentals(store, status="out")[0]["id"] == rental["id"]


def test_absurd_checkout_and_return_inputs_are_refused_typed(store: Store, actor: str) -> None:
    absurd = 10**5000
    customer_id = seed_customer(store)
    asset = seed_asset(store, "EXC-1", 15_000)
    reservation_id = seed_reservation(store, customer_id, [(asset, 15_000)])
    for bad_id in (absurd, -absurd):
        with raises_code(ValidationError, "bad_int"):
            rentals.checkout(store, actor, bad_id, START)
    with raises_code(ValidationError, "bad_money"):
        rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=-absurd)
    assert rentals.list_rentals(store) == []
    rental = rentals.checkout(store, actor, reservation_id, START)
    for bad_id in (absurd, -absurd):
        with raises_code(ValidationError, "bad_int"):
            rentals.return_rental(store, actor, bad_id, END)
    with raises_code(ValidationError, "bad_money"):
        rentals.return_rental(store, actor, rental["id"], END, damage_cents=-absurd)
    with raises_code(ValidationError, "bad_money"):
        rentals.return_rental(store, actor, rental["id"], END, cleaning_cents=-absurd)
    with raises_code(ValidationError, "bad_int"):
        rentals.return_rental(store, actor, rental["id"], END, meter_hours=-absurd)
    assert rentals.list_rentals(store, status="out")[0]["id"] == rental["id"]


class _Offsetless(tzinfo):
    """A tzinfo that reports no offset: naive in effect, not aware."""

    def utcoffset(self, dt: datetime | None) -> None:
        return None

    def dst(self, dt: datetime | None) -> None:
        return None

    def tzname(self, dt: datetime | None) -> str:
        return "offsetless"


def test_offsetless_tzinfo_instants_are_refused_typed(store: Store, actor: str) -> None:
    # An offset-less tzinfo is naive in effect: comparing it with the
    # stored UTC instants crashes raw, and formatting it would silently
    # read the wall time in the host's local zone. Refuse it typed at
    # every entry point instead.
    reservation_id = two_asset_reservation(store)
    offsetless_start = START.replace(tzinfo=_Offsetless())
    with raises_code(ValidationError, "bad_time"):
        rentals.checkout(store, actor, reservation_id, offsetless_start)
    assert rentals.list_rentals(store) == []

    rental = rentals.checkout(store, actor, reservation_id, START)
    with raises_code(ValidationError, "bad_time"):
        rentals.return_rental(store, actor, rental["id"], END.replace(tzinfo=_Offsetless()))
    assert rentals.list_rentals(store, status="out")[0]["id"] == rental["id"]
    with raises_code(ValidationError, "bad_time"):
        rentals.list_rentals(store, overdue_as_of=END.replace(tzinfo=_Offsetless()))


def test_return_non_text_note_is_refused_not_defaulted(store: Store, actor: str) -> None:
    # optional_text alone would silently default None to ""; the note is
    # a typed argument here, so non-text is refused, never defaulted.
    rental = checked_out(store, actor)
    with raises_code(ValidationError, "bad_text"):
        rentals.return_rental(
            store,
            actor,
            rental["id"],
            END,
            damage_cents=100,
            note=None,  # type: ignore[arg-type]
        )
    assert rentals.list_rentals(store, status="out")[0]["id"] == rental["id"]
    assert balance_cents(store) == 40_000
