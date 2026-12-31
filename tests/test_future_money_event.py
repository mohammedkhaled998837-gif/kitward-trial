"""Money events dated after today refuse; future bookings do not.

Hand figures, today pinned to 2026-02-02 by mock (the test base pins
the shop day far ahead; these tests override that pin with their own
day, the only way the rule's today is ever moved):

- GEN-1 at 100.00/day for two days quotes 200.00; checkout tomorrow
  (2026-02-03) refuses with zero rows changed, checkout today lands
  a 200.00 charge and a 100.00 deposit held, balance 200.00.
- Return tomorrow with 10.00 damage refuses, rental still out;
  return today lands the 10.00 damage charge, balance 210.00.
- A claim assessed 30.00 settled tomorrow refuses; settled today it
  credits 30.00, balance 200.00 - 30.00 = 170.00.
- Swapping GEN-1 for DRILL-1 (40.00/day) today reprices two
  remaining days: (40.00 - 100.00) x 2 = -120.00 charge, and a
  100.00 deposit refund; balance 200.00 - 120.00 = 80.00. Tomorrow
  the same swap refuses whole.
- A 75.00 deposit instalment paid tomorrow refuses; paid today it
  sits on account, 75.00 of the 500.00 plan.
- A booking starting tomorrow confirms exactly as before.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from conftest import (
    START,
    all_tables_snapshot,
    confirm_ok,
    raises_code,
    seed_registry_fleet,
    unchanged,
)
from kitward import (
    bookings,
    claims,
    deliveries,
    deposit_instalments,
    ledger,
    rental_swap,
    rentals,
)
from kitward.errors import ValidationError
from kitward.store import Store, shop_today

TODAY = date(2026, 2, 2)
TOMORROW = START + timedelta(days=1)


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kitward.store.shop_today", lambda store: TODAY)


def confirmed(store: Store, actor: str, asset: str = "GEN-1") -> int:
    draft = bookings.create_reservation(
        store, actor, "CUST-1", START, START + timedelta(days=2), asset_codes=[asset]
    )
    confirm_ok(store, actor, draft["id"])
    return int(draft["id"])


def test_checkout_tomorrow_refuses_and_today_lands(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1"])
    reservation_id = confirmed(store, actor)
    with (
        unchanged(store, all_tables_snapshot),
        raises_code(ValidationError, "future_money_event") as caught,
    ):
        rentals.checkout(store, actor, reservation_id, TOMORROW, deposit_held_cents=10_000)
    assert "2026-02-03" in str(caught.value)
    assert "2026-02-02" in str(caught.value)
    assert ledger.customer_balance_cents(store, "CUST-1") == 0

    rental = rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=10_000)
    statement = ledger.rental_statement(store, rental["id"])
    assert [(row["kind"], row["amount_cents"]) for row in statement["charges"]] == [
        ("rental", 20_000)
    ]
    assert [(row["kind"], row["amount_cents"]) for row in statement["payments"]] == [
        ("deposit", 10_000)
    ]
    assert ledger.customer_balance_cents(store, "CUST-1") == 20_000


def test_return_tomorrow_refuses_and_today_charges_damage(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1"])
    rental = rentals.checkout(store, actor, confirmed(store, actor), START)
    with (
        unchanged(store, all_tables_snapshot),
        raises_code(ValidationError, "future_money_event") as caught,
    ):
        rentals.return_rental(store, actor, rental["id"], TOMORROW, damage_cents=1_000)
    assert "2026-02-03" in str(caught.value)
    assert "2026-02-02" in str(caught.value)

    returned = rentals.return_rental(store, actor, rental["id"], START, damage_cents=1_000)
    assert returned["status"] == "returned"
    assert [(row["kind"], row["amount_cents"]) for row in returned["charges_added"]] == [
        ("damage", 1_000)
    ]
    assert ledger.customer_balance_cents(store, "CUST-1") == 21_000


def test_settlement_tomorrow_refuses_and_today_credits(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1"])
    rental = rentals.checkout(store, actor, confirmed(store, actor), START)
    claim = claims.open_claim(store, actor, rental["id"], "GEN-1", 8_000, insurer="Acme")
    claims.assess_claim(store, actor, claim["id"], 3_000)
    claims.approve_claim(store, actor, claim["id"])
    with (
        unchanged(store, all_tables_snapshot),
        raises_code(ValidationError, "future_money_event") as caught,
    ):
        claims.settle_claim(store, actor, claim["id"], settled_at=TOMORROW, taxable=True)
    assert "2026-02-03" in str(caught.value)
    assert "2026-02-02" in str(caught.value)
    assert ledger.customer_balance_cents(store, "CUST-1") == 20_000

    settled = claims.settle_claim(store, actor, claim["id"], settled_at=START, taxable=True)
    assert settled["settlement_charge"]["amount_cents"] == -3_000
    assert ledger.customer_balance_cents(store, "CUST-1") == 17_000


def test_swap_tomorrow_refuses_charge_and_refund_today_land(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1", "DRILL-1"])
    rental = rentals.checkout(
        store, actor, confirmed(store, actor), START, deposit_held_cents=50_000
    )
    with (
        unchanged(store, all_tables_snapshot),
        raises_code(ValidationError, "future_money_event") as caught,
    ):
        rental_swap.swap_asset(
            store, actor, rental["id"], "GEN-1", "DRILL-1", TOMORROW, deposit_delta_cents=-10_000
        )
    assert "2026-02-03" in str(caught.value)
    assert "2026-02-02" in str(caught.value)

    swapped = rental_swap.swap_asset(
        store, actor, rental["id"], "GEN-1", "DRILL-1", START, deposit_delta_cents=-10_000
    )
    assert swapped["swap"]["rate_adjustment_cents"] == -12_000
    assert ledger.customer_balance_cents(store, "CUST-1") == 8_000
    statement = ledger.rental_statement(store, rental["id"])
    assert statement["deposit_refunded_cents"] == 10_000
    assert statement["deposit_remaining_cents"] == 40_000


def test_deposit_instalment_tomorrow_refuses_and_today_lands(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1"])
    reservation_id = confirmed(store, actor)
    deposit_instalments.create_plan(store, actor, reservation_id, 2, START, interval_days=7)
    with (
        unchanged(store, all_tables_snapshot),
        raises_code(ValidationError, "future_money_event") as caught,
    ):
        deposit_instalments.record_payment(
            store, actor, reservation_id, 7_500, method="cash", paid_at=TOMORROW
        )
    assert "2026-02-03" in str(caught.value)
    assert "2026-02-02" in str(caught.value)

    status = deposit_instalments.record_payment(
        store, actor, reservation_id, 7_500, method="cash", paid_at=START
    )
    assert status["paid_on_account_cents"] == 7_500
    assert status["remaining_before_checkout_cents"] == 42_500


def test_payment_refund_and_charge_after_today_refuse(store: Store, actor: str) -> None:
    # Case 3 figures: a 25.00 payment, a 13.00 refund and a 3.00 charge
    # dated 2027-01-15 were accepted and moved the balance; checkout
    # alone refused. Hand figures: checkout today charges 200.00, so
    # the balance is 200.00 before and after each future refusal.
    # Paying 225.00 today overpays by 25.00 (balance -25.00); the
    # future 13.00 refund refuses, refunding 13.00 today leaves
    # -12.00, and a 3.00 charge today leaves -9.00.
    seed_registry_fleet(store, actor, ["GEN-1"])
    rental = rentals.checkout(store, actor, confirmed(store, actor), START)
    future = datetime(2027, 1, 15, 10, 0, tzinfo=timezone.utc)
    assert ledger.customer_balance_cents(store, "CUST-1") == 20_000
    with (
        unchanged(store, all_tables_snapshot),
        raises_code(ValidationError, "future_money_event") as caught,
    ):
        ledger.record_payment(
            store, actor, "CUST-1", 2_500, rental_id=rental["id"], event_at=future
        )
    assert "2027-01-15" in str(caught.value)
    assert "2026-02-02" in str(caught.value)
    assert ledger.customer_balance_cents(store, "CUST-1") == 20_000
    with (
        unchanged(store, all_tables_snapshot),
        raises_code(ValidationError, "future_money_event") as caught,
    ):
        ledger.add_charge(store, actor, rental["id"], "other", 300, event_at=future, taxable=False)
    assert "2027-01-15" in str(caught.value)
    assert "2026-02-02" in str(caught.value)
    assert ledger.customer_balance_cents(store, "CUST-1") == 20_000

    ledger.record_payment(store, actor, "CUST-1", 22_500, rental_id=rental["id"], event_at=START)
    assert ledger.customer_balance_cents(store, "CUST-1") == -2_500
    with (
        unchanged(store, all_tables_snapshot),
        raises_code(ValidationError, "future_money_event") as caught,
    ):
        ledger.record_payment(
            store,
            actor,
            "CUST-1",
            1_300,
            kind="refund",
            rental_id=rental["id"],
            event_at=future,
        )
    assert "2027-01-15" in str(caught.value)
    assert "2026-02-02" in str(caught.value)
    assert ledger.customer_balance_cents(store, "CUST-1") == -2_500

    ledger.record_payment(
        store, actor, "CUST-1", 1_300, kind="refund", rental_id=rental["id"], event_at=START
    )
    assert ledger.customer_balance_cents(store, "CUST-1") == -1_200
    ledger.add_charge(store, actor, rental["id"], "other", 300, event_at=START, taxable=False)
    assert ledger.customer_balance_cents(store, "CUST-1") == -900


def test_scheduling_tomorrow_delivery_charges_fee_on_recording_day(
    store: Store, actor: str
) -> None:
    # The fee is charged immediately when the job is scheduled, so
    # its money date is today (pinned 2026-02-02), not tomorrow's
    # trip: scheduling still works and the 27.50 fee lands on the
    # 200.00 balance at once.
    seed_registry_fleet(store, actor, ["GEN-1"])
    rental = rentals.checkout(store, actor, confirmed(store, actor), START)
    job = deliveries.schedule_delivery(
        store, actor, rental["id"], "delivery", "Site", TOMORROW, fee_cents=2_750
    )
    assert job["status"] == "scheduled"
    assert job["charge"]["amount_cents"] == 2_750
    assert job["charge"]["created_at"][:10] == "2026-02-02"
    assert job["scheduled_at"][:10] == "2026-02-03"
    assert ledger.customer_balance_cents(store, "CUST-1") == 22_750


def test_delivery_fee_keeps_past_trip_day_and_caps_tomorrow_at_today(
    store: Store, actor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Today pinned to 1 March: yesterday's trip (28 February) keeps
    # its February day, tomorrow's trip (2 March) is charged today,
    # 1 March. Each fee is 27.50; the five-day hire at 100.00/day
    # charges 500.00 at checkout, so the balance is 555.00.
    monkeypatch.setattr("kitward.store.shop_today", lambda store: date(2026, 3, 1))
    seed_registry_fleet(store, actor, ["GEN-1"])
    start = datetime(2026, 2, 26, 9, 0, tzinfo=timezone.utc)
    draft = bookings.create_reservation(
        store, actor, "CUST-1", start, start + timedelta(days=5), asset_codes=["GEN-1"]
    )
    confirm_ok(store, actor, draft["id"])
    rental = rentals.checkout(store, actor, int(draft["id"]), start)
    yesterday = deliveries.schedule_delivery(
        store,
        actor,
        rental["id"],
        "delivery",
        "Site",
        datetime(2026, 2, 28, 10, 0, tzinfo=timezone.utc),
        fee_cents=2_750,
    )
    tomorrow = deliveries.schedule_delivery(
        store,
        actor,
        rental["id"],
        "collection",
        "Site",
        datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc),
        fee_cents=2_750,
    )
    assert yesterday["charge"]["amount_cents"] == 2_750
    assert yesterday["charge"]["created_at"][:10] == "2026-02-28"
    assert tomorrow["charge"]["amount_cents"] == 2_750
    assert tomorrow["charge"]["created_at"][:10] == "2026-03-01"
    assert ledger.customer_balance_cents(store, "CUST-1") == 55_500


def test_future_booking_still_confirms(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1"])
    draft = bookings.create_reservation(
        store,
        actor,
        "CUST-1",
        TOMORROW,
        TOMORROW + timedelta(days=2),
        asset_codes=["GEN-1"],
    )
    confirmed_row = confirm_ok(store, actor, draft["id"])
    assert confirmed_row["status"] == "confirmed"
    assert confirmed_row["quoted_cents"] == 20_000


def test_shop_today_reads_the_shop_timezone(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    with store.transaction():
        store.connection.execute(
            "INSERT INTO shop_settings(id, name, timezone, currency, tax_percent, "
            "terms_days, updated_at) VALUES (1, 'Shop', 'Africa/Cairo', 'EGP', 0, 14, "
            "'2026-01-01T00:00:00Z')"
        )
    # 22:30 UTC on 2 February is already 00:30 on 3 February in Cairo.
    monkeypatch.setattr(
        "kitward.store.utc_now",
        lambda: datetime(2026, 2, 2, 22, 30, tzinfo=timezone.utc),
    )
    assert shop_today(store) == date(2026, 2, 3)
