from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    UTC,
    assert_validation_refusals,
    balance_cents,
    charge_pairs,
    ensure_depot_category,
    insert_asset,
    insert_customer,
    insert_reservation,
    insert_transfer,
    raises_code,
)
from kitward import ledger, rentals
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
END = datetime(2026, 1, 7, 9, 0, tzinfo=UTC)  # two days later; the due instant


def seed_customer(
    store: Store, code: str = "CUST-1", *, credit_limit_cents: int = 0, blocked: int = 0
) -> int:
    return insert_customer(store, code, credit_limit_cents=credit_limit_cents, blocked=blocked)


def seed_asset(store: Store, code: str, daily_rate_cents: int, meter_hours: int = 0) -> int:
    depot_id, category_id = ensure_depot_category(store)
    return insert_asset(
        store,
        code,
        depot_id,
        category_id,
        daily_rate_cents=daily_rate_cents,
        deposit_cents=0,
        replacement_cents=0,
        meter_hours=meter_hours,
    )


def seed_reservation(
    store: Store,
    customer_id: int,
    lines: list[tuple[int, int]],
    *,
    status: str = "confirmed",
    quoted_cents: int = 40_000,
) -> int:
    """lines are (asset_id, daily_rate_cents); window is START..END."""
    return insert_reservation(
        store,
        customer_id,
        lines,
        starts_at="2026-01-05T09:00:00Z",
        ends_at="2026-01-07T09:00:00Z",
        status=status,
        quoted_cents=quoted_cents,
    )


def two_asset_reservation(store: Store, **kwargs: object) -> int:
    """Excavator at 150.00/day plus breaker at 50.00/day; quoted 400.00."""
    customer_id = seed_customer(store, **kwargs)  # type: ignore[arg-type]
    excavator = seed_asset(store, "EXC-1", 15_000)
    breaker = seed_asset(store, "BRK-1", 5_000)
    return seed_reservation(store, customer_id, [(excavator, 15_000), (breaker, 5_000)])


def checked_out(store: Store, actor: str, deposit_held_cents: int = 25_000) -> dict:
    reservation_id = two_asset_reservation(store)
    return rentals.checkout(store, actor, reservation_id, START, deposit_held_cents)


# -- checkout ---------------------------------------------------------------


def test_checkout_creates_rental_charge_deposit_and_fulfils(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    assert rental["status"] == "out"
    assert rental["checked_out_at"] == "2026-01-05T09:00:00Z"
    assert rental["due_at"] == "2026-01-07T09:00:00Z"
    assert rental["returned_at"] is None
    assert rental["deposit_held_cents"] == 25_000
    assert rental["customer_code"] == "CUST-1"

    statement = ledger.rental_statement(store, rental["id"])
    assert charge_pairs(statement["charges"]) == [("rental", 40_000)]
    assert charge_pairs(statement["payments"]) == [("deposit", 25_000)]
    reservation = store.fetch_one(
        "SELECT status FROM reservations WHERE id = ?", (rental["reservation_id"],)
    )
    assert reservation is not None and reservation["status"] == "fulfilled"
    # The deposit is held money, not a payment: the full quote is owed.
    assert balance_cents(store) == 40_000


def test_checkout_without_deposit_records_no_payment(store: Store, actor: str) -> None:
    rental = checked_out(store, actor, deposit_held_cents=0)
    statement = ledger.rental_statement(store, rental["id"])
    assert statement["payments"] == []
    assert statement["deposit_held_cents"] == 0


@pytest.mark.parametrize("status", ["draft", "cancelled", "expired"])
def test_checkout_requires_confirmed_reservation(store: Store, actor: str, status: str) -> None:
    customer_id = seed_customer(store)
    asset = seed_asset(store, "EXC-1", 15_000)
    reservation_id = seed_reservation(store, customer_id, [(asset, 15_000)], status=status)
    with raises_code(StateError, "not_confirmed"):
        rentals.checkout(store, actor, reservation_id, START)


def test_checkout_twice_is_refused(store: Store, actor: str) -> None:
    reservation_id = two_asset_reservation(store)
    rentals.checkout(store, actor, reservation_id, START)
    with raises_code(StateError, "not_confirmed"):
        rentals.checkout(store, actor, reservation_id, START)


def test_checkout_at_or_after_reservation_end_is_refused(store: Store, actor: str) -> None:
    reservation_id = two_asset_reservation(store)
    for moment in (END, END + timedelta(hours=1)):
        with raises_code(ValidationError, "checkout_after_end"):
            rentals.checkout(store, actor, reservation_id, moment)


def test_checkout_rejects_naive_time_and_negative_deposit(store: Store, actor: str) -> None:
    reservation_id = two_asset_reservation(store)
    with raises_code(ValidationError, "bad_time"):
        rentals.checkout(store, actor, reservation_id, datetime(2026, 1, 5, 9, 0))
    with raises_code(ValidationError, "bad_money"):
        rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=-1)


def test_checkout_blocked_customer(store: Store, actor: str) -> None:
    reservation_id = two_asset_reservation(store, blocked=1)
    with raises_code(StateError, "customer_blocked"):
        rentals.checkout(store, actor, reservation_id, START)


def test_checkout_unknown_reservation(store: Store, actor: str) -> None:
    with raises_code(NotFoundError, "not_found"):
        rentals.checkout(store, actor, 999, START)


def test_credit_limit_counts_quote_less_deposit(store: Store, actor: str) -> None:
    # Limit 300.00, quote 400.00: a 50.00 deposit leaves 350.00 projected.
    reservation_id = two_asset_reservation(store, credit_limit_cents=30_000)
    with raises_code(ConflictError, "credit_limit"):
        rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=5_000)
    # A 100.00 deposit brings the projection to exactly the limit: allowed.
    rental = rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=10_000)
    assert rental["status"] == "out"


def test_credit_limit_counts_existing_balance(store: Store, actor: str) -> None:
    customer_id = seed_customer(store, credit_limit_cents=50_000)
    first_asset = seed_asset(store, "EXC-1", 15_000)
    second_asset = seed_asset(store, "EXC-2", 10_000)
    first = seed_reservation(store, customer_id, [(first_asset, 15_000)], quoted_cents=40_000)
    second = seed_reservation(store, customer_id, [(second_asset, 10_000)], quoted_cents=20_000)
    rentals.checkout(store, actor, first, START)
    # 400.00 already owed + 200.00 quoted = 600.00 over the 500.00 limit.
    with raises_code(ConflictError, "credit_limit"):
        rentals.checkout(store, actor, second, START)
    ledger.record_payment(store, actor, "CUST-1", 10_000)
    rental = rentals.checkout(store, actor, second, START)
    assert rental["status"] == "out"
    assert balance_cents(store) == 50_000


def test_no_credit_limit_when_zero(store: Store, actor: str) -> None:
    reservation_id = two_asset_reservation(store, credit_limit_cents=0)
    rental = rentals.checkout(store, actor, reservation_id, START)
    assert rental["status"] == "out"


# -- charges and payments ---------------------------------------------------


def test_add_charge_and_negative_adjustment(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    delivery = ledger.add_charge(store, actor, rental["id"], "delivery", 7_500, note="to site")
    assert delivery["amount_cents"] == 7_500
    adjustment = ledger.add_charge(store, actor, rental["id"], "other", -2_500, note="goodwill")
    assert adjustment["amount_cents"] == -2_500
    assert balance_cents(store) == 40_000 + 7_500 - 2_500


def test_add_charge_rejects_zero_and_bad_kind(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    assert_validation_refusals(
        ("bad_money", lambda: ledger.add_charge(store, actor, rental["id"], "other", 0)),
        ("bad_choice", lambda: ledger.add_charge(store, actor, rental["id"], "tip", 100)),
    )
    with pytest.raises(NotFoundError):
        ledger.add_charge(store, actor, 999, "other", 100)


def test_payments_refunds_writeoffs_move_balance(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    ledger.record_payment(store, actor, "CUST-1", 15_000, rental_id=rental["id"], method="card")
    assert balance_cents(store) == 25_000
    ledger.record_payment(store, actor, "CUST-1", 5_000, kind="writeoff", note="uncollectable")
    assert balance_cents(store) == 20_000
    # An ordinary refund returns only overpaid money: pay the 200.00 owed
    # plus 20.00 over, then the 20.00 refund brings the balance to zero.
    # (This test used to refund while 200.00 was still owed, which handed
    # settled money back a second time.)
    ledger.record_payment(store, actor, "CUST-1", 22_000, rental_id=rental["id"])
    assert balance_cents(store) == -2_000
    ledger.record_payment(store, actor, "CUST-1", 2_000, kind="refund", note="overpaid")
    assert balance_cents(store) == 0


def test_record_payment_validation(store: Store, actor: str) -> None:
    checked_out(store, actor)
    assert_validation_refusals(
        (
            "bad_choice",
            lambda: ledger.record_payment(store, actor, "CUST-1", 1_000, kind="deposit"),
        ),
        ("bad_money", lambda: ledger.record_payment(store, actor, "CUST-1", 0)),
        ("bad_money", lambda: ledger.record_payment(store, actor, "CUST-1", -500, kind="refund")),
    )
    with pytest.raises(NotFoundError):
        ledger.record_payment(store, actor, "NOPE-1", 1_000)
    with raises_code(ValidationError, "bad_choice"):
        ledger.record_payment(store, actor, "CUST-1", 1_000, kind="refund", note="deposit refund")


def test_record_payment_rental_must_belong_to_customer(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    seed_customer(store, "CUST-2")
    with raises_code(ConflictError, "rental_customer_mismatch"):
        ledger.record_payment(store, actor, "CUST-2", 1_000, rental_id=rental["id"])
    with pytest.raises(NotFoundError):
        ledger.record_payment(store, actor, "CUST-1", 1_000, rental_id=999)


def test_balance_unknown_customer(store: Store) -> None:
    with pytest.raises(NotFoundError):
        ledger.customer_balance_cents(store, "NOPE-1")


# -- statement and listing --------------------------------------------------


def test_statement_totals_are_exact(store: Store, actor: str) -> None:
    rental = checked_out(store, actor, deposit_held_cents=25_000)
    rentals.return_rental(store, actor, rental["id"], END + timedelta(days=1), damage_cents=4_000)
    # Pay the 640.00 of charges plus 15.00 over, so the 15.00 ordinary
    # refund returns genuine overpayment. (This test used to refund after
    # paying only 300.00 of 640.00 owed, handing settled money back twice.)
    ledger.record_payment(store, actor, "CUST-1", 65_500, rental_id=rental["id"])
    ledger.record_payment(
        store, actor, "CUST-1", 1_500, kind="refund", rental_id=rental["id"], note="overpaid"
    )
    ledger.refund_deposit(store, actor, rental["id"], 25_000)

    statement = ledger.rental_statement(store, rental["id"])
    assert statement["customer_code"] == "CUST-1"
    assert [line["asset_code"] for line in statement["lines"]] == ["BRK-1", "EXC-1"]
    # Charges: 400.00 rental + 200.00 late (1 day) + 40.00 damage.
    assert statement["charges_cents"] == 64_000
    # Net payments exclude the deposit and its refund alike: custody money
    # is not settlement, so only 655.00 - 15.00 ordinary refund counts.
    assert statement["payments_cents"] == 65_500 - 1_500
    assert statement["balance_cents"] == 0
    assert statement["deposit_refunded_cents"] == 25_000
    assert balance_cents(store) == statement["balance_cents"]


def test_statement_unknown_rental(store: Store) -> None:
    with pytest.raises(NotFoundError):
        ledger.rental_statement(store, 999)


def test_list_rentals_filters(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    customer_id = seed_customer(store, "CUST-2")
    asset = seed_asset(store, "GEN-1", 8_000)
    other_id = seed_reservation(store, customer_id, [(asset, 8_000)], quoted_cents=16_000)
    other = rentals.checkout(store, actor, other_id, START)
    rentals.return_rental(store, actor, other["id"], END)

    assert [r["id"] for r in rentals.list_rentals(store)] == [rental["id"], other["id"]]
    out = rentals.list_rentals(store, status="out")
    assert [r["id"] for r in out] == [rental["id"]]
    assert out[0]["customer_code"] == "CUST-1"
    assert [r["id"] for r in rentals.list_rentals(store, status="returned")] == [other["id"]]

    # Due Jan 7 09:00: not overdue at the due instant, overdue a second later,
    # and the returned rental never counts as overdue.
    assert rentals.list_rentals(store, overdue_as_of=END) == []
    overdue = rentals.list_rentals(store, overdue_as_of=END + timedelta(seconds=1))
    assert [r["id"] for r in overdue] == [rental["id"]]


def test_list_rentals_rejects_bad_filter(store: Store) -> None:
    assert_validation_refusals(
        ("bad_choice", lambda: rentals.list_rentals(store, status="lost")),
        ("bad_time", lambda: rentals.list_rentals(store, overdue_as_of=datetime(2026, 1, 8))),
    )


def test_mutations_are_audited(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    rentals.return_rental(store, actor, rental["id"], END)
    ledger.refund_deposit(store, actor, rental["id"], 25_000)
    actions = [row["action"] for row in store.fetch_all("SELECT action FROM audit_log ORDER BY id")]
    # Return queues the assets for turnaround, and that is audited too.
    assert actions == [
        "rental.checkout",
        "turnaround.queue",
        "turnaround.queue",
        "rental.return",
        "rental.deposit_refund",
    ]


# -- security review regressions ---------------------------------------------


@pytest.mark.parametrize("note", ["Deposit refund", "DEPOSIT REFUND: cash", "deposit Refund"])
def test_deposit_refund_marker_cannot_be_forged_by_case(
    store: Store, actor: str, note: str
) -> None:
    rental = checked_out(store, actor, deposit_held_cents=25_000)
    rentals.return_rental(store, actor, rental["id"], END)
    with raises_code(ValidationError, "bad_choice"):
        ledger.record_payment(
            store, actor, "CUST-1", 25_000, kind="refund", rental_id=rental["id"], note=note
        )
    # Nothing was recorded: the balance still shows the full quote owed and
    # the whole deposit is still refundable through the proper path.
    assert balance_cents(store) == 40_000
    refund = ledger.refund_deposit(store, actor, rental["id"], 25_000)
    assert refund["deposit_remaining_cents"] == 0


def test_writeoff_cannot_exceed_what_is_owed(store: Store, actor: str) -> None:
    checked_out(store, actor)
    with raises_code(ConflictError, "writeoff_exceeds_balance"):
        ledger.record_payment(store, actor, "CUST-1", 40_001, kind="writeoff")
    assert balance_cents(store) == 40_000
    # Writing off exactly the balance is allowed and settles to zero.
    ledger.record_payment(store, actor, "CUST-1", 40_000, kind="writeoff")
    assert balance_cents(store) == 0
    with pytest.raises(ConflictError):
        ledger.record_payment(store, actor, "CUST-1", 1, kind="writeoff")


def test_refund_cannot_exceed_cash_actually_received(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    with raises_code(ConflictError, "refund_exceeds_payments"):
        ledger.record_payment(store, actor, "CUST-1", 1, kind="refund", rental_id=rental["id"])
    # Pay the 400.00 owed plus 60.00 over: 40.00 of the overpayment can
    # come back, the remaining 20.00 is the cap, and 20.01 is refused.
    # (This test used to refund 40.00 of a 100.00 part-payment while
    # 300.00 was still owed, handing settled money back a second time.)
    ledger.record_payment(store, actor, "CUST-1", 46_000, rental_id=rental["id"])
    ledger.record_payment(store, actor, "CUST-1", 4_000, kind="refund", rental_id=rental["id"])
    with raises_code(ConflictError, "refund_exceeds_payments"):
        ledger.record_payment(store, actor, "CUST-1", 2_001, kind="refund", rental_id=rental["id"])
    assert balance_cents(store) == 40_000 - 46_000 + 4_000


def test_amounts_beyond_sqlite_integer_range_are_typed_errors(store: Store, actor: str) -> None:
    rental = checked_out(store, actor)
    huge = 10**30
    assert_validation_refusals(
        ("bad_money", lambda: ledger.record_payment(store, actor, "CUST-1", huge)),
        ("bad_money", lambda: ledger.add_charge(store, actor, rental["id"], "other", -huge)),
        (
            "bad_money",
            lambda: rentals.return_rental(store, actor, rental["id"], END, damage_cents=huge),
        ),
    )
    # The refused return left the rental out and the balance untouched.
    assert rentals.list_rentals(store, status="out")[0]["id"] == rental["id"]
    assert balance_cents(store) == 40_000


def test_checkout_refuses_asset_still_in_transit(store: Store, actor: str) -> None:
    # The transfer window has passed but the asset was never received:
    # it is physically between depots, so it cannot be handed out even
    # though its register status still reads available.
    customer_id = seed_customer(store)
    asset = seed_asset(store, "EXC-1", 15_000)
    _depot_id, _category_id = ensure_depot_category(store)
    other_depot_id, _other_category_id = ensure_depot_category(store, "DEP-2", "CAT-1")
    insert_transfer(
        store,
        asset,
        START - timedelta(days=3),
        START - timedelta(days=1),
        "in_transit",
        from_depot_id=_depot_id,
        to_depot_id=other_depot_id,
    )
    reservation_id = seed_reservation(store, customer_id, [(asset, 15_000)])
    with raises_code(StateError, "asset_in_transit"):
        rentals.checkout(store, actor, reservation_id, START)
    assert rentals.list_rentals(store) == []
    assert balance_cents(store) == 0


def test_checkout_refuses_reservation_with_no_lines(store: Store, actor: str) -> None:
    # An imported confirmed reservation can carry no lines; checking it
    # out would charge the quote for equipment that does not exist.
    customer_id = seed_customer(store)
    reservation_id = seed_reservation(store, customer_id, [])
    with raises_code(StateError, "empty_selection"):
        rentals.checkout(store, actor, reservation_id, START)
    assert rentals.list_rentals(store) == []
    assert balance_cents(store) == 0


class _BrokenOffset(tzinfo):
    """A tzinfo whose offset is not a timedelta at all."""

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return 5  # type: ignore[return-value]

    def dst(self, dt: datetime | None) -> None:
        return None

    def tzname(self, dt: datetime | None) -> str:
        return "broken"


def test_unrepresentable_instants_are_refused_typed(store: Store, actor: str) -> None:
    # Converting these to UTC leaves the representable range; formatting
    # or comparing them must not crash raw with OverflowError.
    reservation_id = two_asset_reservation(store)
    earliest = datetime(1, 1, 1, 0, 0, tzinfo=timezone(timedelta(hours=14)))
    with raises_code(ValidationError, "bad_time"):
        rentals.checkout(store, actor, reservation_id, earliest)
    assert rentals.list_rentals(store) == []
    with raises_code(ValidationError, "bad_time"):
        rentals.list_rentals(store, overdue_as_of=earliest)

    rental = rentals.checkout(store, actor, reservation_id, START)
    latest = datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone(timedelta(hours=-14)))
    with raises_code(ValidationError, "bad_time"):
        rentals.return_rental(store, actor, rental["id"], latest)
    assert rentals.list_rentals(store, status="out")[0]["id"] == rental["id"]


def test_broken_tzinfo_offset_is_refused_typed(store: Store, actor: str) -> None:
    reservation_id = two_asset_reservation(store)
    with raises_code(ValidationError, "bad_time"):
        rentals.checkout(store, actor, reservation_id, START.replace(tzinfo=_BrokenOffset()))
    assert rentals.list_rentals(store) == []


def test_checkout_huge_deposit_is_a_typed_error(store: Store, actor: str) -> None:
    reservation_id = two_asset_reservation(store)
    with raises_code(ValidationError, "bad_money"):
        rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=10**30)
    assert rentals.list_rentals(store) == []


@pytest.mark.parametrize("status", ["maintenance", "retired", "lost"])
def test_checkout_refuses_unavailable_asset(store: Store, actor: str, status: str) -> None:
    customer_id = seed_customer(store)
    asset = seed_asset(store, "EXC-1", 15_000)
    reservation_id = seed_reservation(store, customer_id, [(asset, 15_000)])
    store.connection.execute("UPDATE assets SET status = ? WHERE id = ?", (status, asset))
    with raises_code(StateError, "asset_unavailable"):
        rentals.checkout(store, actor, reservation_id, START)
    assert rentals.list_rentals(store) == []


def test_checkout_refuses_asset_still_out_on_another_rental(store: Store, actor: str) -> None:
    customer_id = seed_customer(store)
    asset = seed_asset(store, "EXC-1", 15_000)
    first = seed_reservation(store, customer_id, [(asset, 15_000)])
    rentals.checkout(store, actor, first, START)
    # The next booking starts when the first was due back, but the asset is
    # still out (overdue), so it cannot be handed to the next customer.
    second = seed_reservation(store, customer_id, [(asset, 15_000)])
    store.connection.execute(
        "UPDATE reservations SET starts_at = '2026-01-07T09:00:00Z', "
        "ends_at = '2026-01-09T09:00:00Z' WHERE id = ?",
        (second,),
    )
    with raises_code(StateError, "asset_unavailable"):
        rentals.checkout(store, actor, second, END)
    assert len(rentals.list_rentals(store, status="out")) == 1


def test_huge_ids_are_refused_typed(store: Store, actor: str) -> None:
    assert_validation_refusals(
        ("bad_int", lambda: rentals.checkout(store, actor, 10**30, START)),
        ("bad_int", lambda: rentals.return_rental(store, actor, 10**30, END)),
    )


def test_early_checkout_cannot_steal_an_asset_from_an_earlier_booking(
    store: Store, actor: str
) -> None:
    customer_id = seed_customer(store)
    asset = seed_asset(store, "EXC-1", 15_000)
    first = seed_reservation(store, customer_id, [(asset, 15_000)])
    second = seed_reservation(store, customer_id, [(asset, 15_000)])
    store.connection.execute(
        "UPDATE reservations SET starts_at = '2026-01-07T09:00:00Z', "
        "ends_at = '2026-01-09T09:00:00Z' WHERE id = ?",
        (second,),
    )
    # Checking the later booking out during the earlier booking's window
    # would leave the earlier customer with nothing to collect.
    with raises_code(ConflictError, "booking_conflict"):
        rentals.checkout(store, actor, second, START)
    assert rentals.list_rentals(store) == []
    rentals.checkout(store, actor, first, START)


def test_early_checkout_is_allowed_when_the_asset_is_free(store: Store, actor: str) -> None:
    reservation_id = two_asset_reservation(store)
    rental = rentals.checkout(store, actor, reservation_id, START - timedelta(hours=3))
    assert rental["status"] == "out"


def test_ledger_huge_rental_ids_are_typed_errors(store: Store, actor: str) -> None:
    checked_out(store, actor)
    huge = 10**30
    assert_validation_refusals(
        ("bad_int", lambda: ledger.add_charge(store, actor, huge, "other", 100)),
        ("bad_int", lambda: ledger.record_payment(store, actor, "CUST-1", 100, rental_id=huge)),
        ("bad_int", lambda: ledger.rental_statement(store, huge)),
        ("bad_int", lambda: ledger.refund_deposit(store, actor, huge, 100)),
    )
    assert balance_cents(store) == 40_000


def test_ledger_amounts_with_absurd_digit_counts_are_typed_errors(store: Store, actor: str) -> None:
    rental = checked_out(store, actor, deposit_held_cents=25_000)
    rentals.return_rental(store, actor, rental["id"], END)
    absurd = 10**5000
    assert_validation_refusals(
        ("bad_money", lambda: ledger.require_storable_cents(absurd)),
        ("bad_money", lambda: ledger.add_charge(store, actor, rental["id"], "other", absurd)),
        ("bad_money", lambda: ledger.add_charge(store, actor, rental["id"], "other", -absurd)),
        ("bad_money", lambda: ledger.record_payment(store, actor, "CUST-1", absurd)),
        ("bad_money", lambda: ledger.record_payment(store, actor, "CUST-1", -absurd)),
        (
            "bad_money",
            lambda: ledger.record_payment(store, actor, "CUST-1", absurd, kind="writeoff"),
        ),
        ("bad_money", lambda: ledger.record_payment(store, actor, "CUST-1", absurd, kind="refund")),
        ("bad_money", lambda: ledger.refund_deposit(store, actor, rental["id"], absurd)),
    )
    assert balance_cents(store) == 40_000
    assert ledger.rental_statement(store, rental["id"])["deposit_refunded_cents"] == 0


def test_insert_helpers_refuse_unknown_kinds_and_bad_amounts(store: Store) -> None:
    customer_id = seed_customer(store)
    asset_id = seed_asset(store, "GEN-1", 20_000)
    reservation_id = seed_reservation(store, customer_id, [(asset_id, 20_000)])
    rental = rentals.checkout(store, "tester", reservation_id, START)
    assert_validation_refusals(
        ("bad_choice", lambda: ledger.insert_charge(store, rental["id"], "bogus", 100, "x")),
        (
            "bad_choice",
            lambda: ledger.insert_payment(store, customer_id, rental["id"], "bogus", 100, "", ""),
        ),
        (
            "bad_money",
            lambda: ledger.insert_payment(store, customer_id, rental["id"], "payment", 0, "", ""),
        ),
        (
            "bad_money",
            lambda: ledger.insert_payment(
                store, customer_id, rental["id"], "payment", -100, "", ""
            ),
        ),
    )


def test_early_checkout_after_earlier_rental_returned(store: Store, actor: str) -> None:
    customer_id = seed_customer(store)
    asset = seed_asset(store, "EXC-1", 15_000)
    first = seed_reservation(store, customer_id, [(asset, 15_000)])
    second = seed_reservation(store, customer_id, [(asset, 15_000)])
    store.connection.execute(
        "UPDATE reservations SET starts_at = '2026-01-07T09:00:00Z', "
        "ends_at = '2026-01-09T09:00:00Z' WHERE id = ?",
        (second,),
    )
    rental = rentals.checkout(store, actor, first, START)
    # Returned a day early, inside the first window; the asset is back
    # on the shelf, so the next customer may collect it early too.
    rentals.return_rental(store, actor, rental["id"], START + timedelta(days=1))
    # The returned asset sits in turnaround until marked ready.
    from kitward import turnaround

    turnaround.mark_ready(store, actor, "EXC-1", at=START + timedelta(days=1, hours=1))
    early = rentals.checkout(store, actor, second, START + timedelta(days=1, hours=1))
    assert early["status"] == "out"


def test_list_rentals_absurd_status_is_refused_typed(store: Store) -> None:
    # The shared choice validator renders the offending value into its
    # message; an absurd digit count would crash that rendering raw.
    with raises_code(ValidationError, "bad_choice"):
        rentals.list_rentals(store, status=10**5000)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_choice"):
        rentals.list_rentals(store, status=["out"])  # type: ignore[arg-type]
