"""Deposit instalments: plan, payments on account, checkout conversion."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from conftest import (
    START,
    at,
    cli_ok,
    confirm_ok,
    confirm_reservation_cli,
    create_reservation_cli,
    run_cli,
    run_cli_json,
    seed_cli,
    seed_registry_fleet,
)
from kitward import bookings, deposit_instalments, ledger, rentals
from kitward.errors import ConflictError, EnvironmentError_, NotFoundError
from kitward.store import Store


def confirmed_reservation(store: Store, actor: str) -> int:
    """GEN-1 for two days: quoted 200.00, deposit 500.00."""
    seed_registry_fleet(store, actor, ["GEN-1"])
    draft = bookings.create_reservation(
        store, actor, "CUST-1", START, at(days=2), asset_codes=["GEN-1"]
    )
    assert draft["deposit_cents"] == 50_000
    confirm_ok(store, actor, draft["id"])
    return int(draft["id"])


def test_plan_defaults_to_reservation_deposit_and_splits_exactly(store: Store, actor: str) -> None:
    reservation_id = confirmed_reservation(store, actor)
    plan = deposit_instalments.create_plan(
        store, actor, reservation_id, 3, START + timedelta(days=365), interval_days=7
    )
    assert plan["total_cents"] == 50_000
    assert [row["amount_cents"] for row in plan["instalments"]] == [16_667, 16_667, 16_666]
    assert plan["paid_on_account_cents"] == 0
    assert plan["deposit_held_cents"] == 0
    assert plan["remaining_before_checkout_cents"] == 50_000
    assert plan["status"] == "on_track"
    with pytest.raises(ConflictError) as caught:
        deposit_instalments.create_plan(store, actor, reservation_id, 2, START)
    assert caught.value.code == "deposit_plan_exists"


def test_payments_are_on_account_not_held_and_never_overpay(store: Store, actor: str) -> None:
    reservation_id = confirmed_reservation(store, actor)
    deposit_instalments.create_plan(
        store, actor, reservation_id, 2, START - timedelta(days=1), interval_days=7
    )
    status = deposit_instalments.record_payment(
        store, actor, reservation_id, 7_500, method="cash", paid_at=START - timedelta(days=1)
    )
    # 75.00 paid towards the deposit: on account, not held, balance unmoved.
    assert status["paid_on_account_cents"] == 7_500
    assert status["deposit_held_cents"] == 0
    assert status["remaining_before_checkout_cents"] == 42_500
    assert status["status"] == "in_arrears"
    assert status["arrears_cents"] == 25_000 - 7_500
    assert ledger.customer_balance_cents(store, "CUST-1") == 0
    with pytest.raises(ConflictError) as caught:
        deposit_instalments.record_payment(store, actor, reservation_id, 42_501)
    assert caught.value.code == "exceeds_deposit_plan"
    cairo = deposit_instalments.plan_status(
        store, reservation_id, as_of=START, timezone_name="Africa/Cairo"
    )
    assert cairo["timezone"] == "Africa/Cairo"
    assert cairo["instalments"][0]["due_at"].endswith("+02:00")
    assert cairo["payments"][0]["paid_at"].endswith("+02:00")


def test_checkout_blocked_until_plan_covered_then_converts_to_held(
    store: Store, actor: str
) -> None:
    reservation_id = confirmed_reservation(store, actor)
    deposit_instalments.create_plan(
        store, actor, reservation_id, 2, START - timedelta(days=7), interval_days=7
    )
    deposit_instalments.record_payment(store, actor, reservation_id, 30_000, method="cash")
    with pytest.raises(ConflictError) as caught:
        rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=10_000)
    assert caught.value.code == "deposit_instalments_outstanding"
    assert "100.00" in caught.value.message  # exact shortfall
    rental = rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=20_000)
    assert rental["deposit_held_cents"] == 50_000
    assert rental["deposit_instalments_paid_cents"] == 30_000
    assert rental["deposit_counter_cents"] == 20_000
    # Only the counter part is a fresh deposit row; instalment cash is
    # not counted a second time.
    rows = store.fetch_all(
        "SELECT amount_cents FROM payments WHERE rental_id = ? AND kind = 'deposit'",
        (rental["id"],),
    )
    assert [row["amount_cents"] for row in rows] == [20_000]
    rentals.return_rental(store, actor, rental["id"], at(days=2))
    refunded = ledger.refund_deposit(store, actor, rental["id"], 50_000)
    assert refunded["deposit_remaining_cents"] == 0


def test_counter_completion_leaves_no_instalment_outstanding(store: Store, actor: str) -> None:
    reservation_id = confirmed_reservation(store, actor)
    deposit_instalments.create_plan(
        store, actor, reservation_id, 3, START - timedelta(days=14), interval_days=7
    )
    # 500.00 over 3 = 166.67 / 166.67 / 166.66; two instalments paid.
    deposit_instalments.record_payment(store, actor, reservation_id, 16_667, method="cash")
    deposit_instalments.record_payment(store, actor, reservation_id, 16_667, method="cash")
    rental = rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=16_666)
    assert rental["deposit_held_cents"] == 50_000
    status = deposit_instalments.plan_status(store, reservation_id, as_of=START)
    # Nothing is still due: the third instalment was completed at the
    # counter, and the totals do not count it twice.
    assert status["status"] == "complete"
    assert status["paid_on_account_cents"] == 33_334
    assert status["counter_paid_cents"] == 16_666
    assert status["deposit_held_cents"] == 50_000
    assert status["remaining_before_checkout_cents"] == 0
    assert status["arrears_cents"] == 0
    assert status["next_due"] is None
    assert [row["outstanding_cents"] for row in status["instalments"]] == [0, 0, 0]
    assert [row["state"] for row in status["instalments"]] == ["paid", "paid", "paid"]
    assert status["instalments"][2]["counter_cents"] == 16_666


def test_fully_paid_plan_checks_out_with_no_counter_deposit(store: Store, actor: str) -> None:
    reservation_id = confirmed_reservation(store, actor)
    deposit_instalments.create_plan(store, actor, reservation_id, 1, START - timedelta(days=1))
    deposit_instalments.record_payment(store, actor, reservation_id, 50_000, method="card")
    rental = rentals.checkout(store, actor, reservation_id, START)
    assert rental["deposit_held_cents"] == 50_000
    rows = store.fetch_all(
        "SELECT * FROM payments WHERE rental_id = ? AND kind = 'deposit'", (rental["id"],)
    )
    assert rows == []
    status = deposit_instalments.plan_status(store, reservation_id, as_of=START)
    assert status["status"] == "complete"
    assert status["deposit_held_cents"] == 50_000


def test_no_plan_and_corrupt_plan_are_not_empty(store: Store, actor: str) -> None:
    reservation_id = confirmed_reservation(store, actor)
    with pytest.raises(NotFoundError):
        deposit_instalments.plan_status(store, reservation_id)
    deposit_instalments.create_plan(store, actor, reservation_id, 2, START)
    with store.transaction() as conn:
        conn.execute("UPDATE deposit_instalments SET amount_cents = 1 WHERE number = 1")
    with pytest.raises(EnvironmentError_) as caught:
        deposit_instalments.plan_status(store, reservation_id)
    assert caught.value.code == "deposit_plan_read_failed"
    assert caught.value.exit_status == 2
    with pytest.raises(EnvironmentError_):
        rentals.checkout(store, actor, reservation_id, START, deposit_held_cents=50_000)


def test_cli_deposit_plan_flow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    draft = create_reservation_cli(
        db, capsys, "CUST-1", "2026-03-10T09:00:00+02:00", "2026-03-12T09:00:00+02:00", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(draft["id"]))
    plan = cli_ok(
        db,
        capsys,
        "deposit-plan",
        "create",
        str(draft["id"]),
        "--instalments",
        "2",
        "--first-due",
        "2026-03-01T09:00:00+02:00",
        "--interval-days",
        "7",
    )
    assert plan["total_cents"] == 10_000  # DRILL-1 deposit
    paid = cli_ok(
        db, capsys, "deposit-plan", "pay", str(draft["id"]), "--amount", "75", "--method", "cash"
    )
    assert paid["paid_on_account_cents"] == 7_500
    assert paid["remaining_before_checkout_cents"] == 2_500
    assert (
        run_cli(
            db, "deposit-plan", "show", str(draft["id"]), "--as-of", "2026-03-02T09:00:00+02:00"
        )
        == 0
    )
    assert "75.00" in capsys.readouterr().out  # 75 renders as 75.00 in text
    code, refused = run_cli_json(
        db, capsys, "rental", "checkout", str(draft["id"]), "--at", "2026-03-10T09:00:00+02:00"
    )
    assert code == 1
    assert refused["error"] == "deposit_instalments_outstanding"
    shown = cli_ok(
        db,
        capsys,
        "deposit-plan",
        "show",
        str(draft["id"]),
        "--timezone",
        "Africa/Cairo",
        "--as-of",
        "2026-03-02T09:00:00+02:00",
    )
    assert shown["instalments"][0]["due_at"].startswith("2026-03-01T09:00")
    assert run_cli(db, "deposit-plan", "show", "999") == 1
