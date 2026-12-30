"""Credit control: over-limit, blocked balances, aging and holds."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from conftest import raises_code
from kitward import credit_control
from kitward.errors import ValidationError
from kitward.store import Store

AS_OF = datetime(2026, 3, 15, 9, 0, tzinfo=timezone.utc)
CREATED = "2026-01-01T00:00:00Z"


def _customer(store: Store, code: str, *, limit_cents: int = 0, blocked: int = 0) -> int:
    cursor = store.connection.execute(
        "INSERT INTO customers(code, name, credit_limit_cents, blocked, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (code, f"Customer {code}", limit_cents, blocked, CREATED),
    )
    return int(cursor.lastrowid or 0)


def _rental_charge(
    store: Store,
    customer_id: int,
    *,
    due_at: str,
    charge_cents: int,
    deposit_held_cents: int = 0,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, created_at) VALUES (?, ?, ?, 'fulfilled', ?, ?)",
        (customer_id, "2025-01-01T00:00:00Z", due_at, charge_cents, CREATED),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, 'returned', ?, ?)",
        (reservation_id, "2025-01-01T00:00:00Z", due_at, deposit_held_cents, CREATED),
    )
    rental_id = int(cursor.lastrowid or 0)
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, 'rental', ?, ?)",
        (rental_id, charge_cents, CREATED),
    )
    return rental_id


def _payment(
    store: Store, customer_id: int, amount_cents: int, *, kind: str = "payment", note: str = ""
) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, kind, amount_cents, note, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (customer_id, kind, amount_cents, note, CREATED),
    )


def _seed_world(store: Store) -> dict[str, int]:
    ids: dict[str, int] = {}
    with store.transaction():
        over = _customer(store, "OVER-1", limit_cents=50_000)
        _rental_charge(
            store,
            over,
            due_at="2026-03-10T09:00:00Z",
            charge_cents=75_000,
            deposit_held_cents=20_000,
        )
        _payment(store, over, 5_000, kind="refund", note="deposit refund part")
        ids["OVER-1"] = over

        old = _customer(store, "OLD-1")
        _rental_charge(store, old, due_at="2026-01-20T09:00:00Z", charge_cents=30_000)
        _rental_charge(store, old, due_at="2026-02-20T09:00:00Z", charge_cents=25_000)
        _payment(store, old, 15_000)
        ids["OLD-1"] = old

        blocked = _customer(store, "BLOCKED-1", limit_cents=10_000, blocked=1)
        _rental_charge(store, blocked, due_at="2025-12-01T09:00:00Z", charge_cents=30_000)
        ids["BLOCKED-1"] = blocked

        edge = _customer(store, "EDGE-1")
        _rental_charge(store, edge, due_at="2026-02-13T09:00:00Z", charge_cents=10_000)
        ids["EDGE-1"] = edge

        current = _customer(store, "CURRENT-1", limit_cents=100_000)
        _rental_charge(store, current, due_at="2026-03-20T09:00:00Z", charge_cents=20_000)
        ids["CURRENT-1"] = current

        credit = _customer(store, "CREDIT-1", blocked=1)
        _rental_charge(store, credit, due_at="2026-03-01T09:00:00Z", charge_cents=5_000)
        _payment(store, credit, 10_000)
        ids["CREDIT-1"] = credit

        _customer(store, "CLEAR-1")
        in_credit = _customer(store, "IN-CREDIT-1")
        _rental_charge(store, in_credit, due_at="2026-03-01T09:00:00Z", charge_cents=1_000)
        _payment(store, in_credit, 3_000)
    return ids


def _row(report: dict[str, object], code: str) -> dict[str, object]:
    rows = report["customers"]
    assert isinstance(rows, list)
    return next(row for row in rows if row["customer_code"] == code)


def test_report_exact_figures(store: Store) -> None:
    _seed_world(store)
    report = credit_control.credit_control_report(store, AS_OF, threshold_days=30)

    assert report["as_of"] == "2026-03-15T09:00:00Z"
    assert report["threshold_days"] == 30
    assert [row["customer_code"] for row in report["customers"]] == [
        "BLOCKED-1",
        "CREDIT-1",
        "CURRENT-1",
        "EDGE-1",
        "OLD-1",
        "OVER-1",
    ]
    assert report["over_limit"] == ["BLOCKED-1", "OVER-1"]
    assert report["blocked_with_balance"] == ["BLOCKED-1", "CREDIT-1"]
    assert report["recommended_holds"] == [
        {
            "customer_code": "OLD-1",
            "reasons": ["overdue_beyond_threshold"],
            "balance_cents": 40_000,
            "over_by_cents": 0,
            "oldest_due_at": "2026-01-20T09:00:00Z",
            "oldest_age_days": 54,
        },
        {
            "customer_code": "OVER-1",
            "reasons": ["over_credit_limit"],
            "balance_cents": 75_000,
            "over_by_cents": 25_000,
            "oldest_due_at": "2026-03-10T09:00:00Z",
            "oldest_age_days": 5,
        },
    ]
    assert report["totals"] == {
        "customer_count": 6,
        "balance_cents": 175_000,
        "over_limit_count": 2,
        "over_by_cents": 45_000,
        "blocked_with_balance_count": 2,
        "blocked_balance_cents": 25_000,
        "recommended_hold_count": 2,
        "overdue_cents": 155_000,
        "current_cents": 20_000,
        "days_1_30_cents": 95_000,
        "days_31_60_cents": 30_000,
        "days_61_90_cents": 0,
        "days_over_90_cents": 30_000,
    }


def test_report_rows_exact(store: Store) -> None:
    _seed_world(store)
    report = credit_control.credit_control_report(store, AS_OF)

    over = _row(report, "OVER-1")
    assert over["balance_cents"] == 75_000
    assert over["deposit_held_cents"] == 15_000
    assert over["over_limit"] is True
    assert over["over_by_cents"] == 25_000
    assert over["headroom_cents"] == -25_000
    assert over["utilisation_percent"] == 150.0
    assert over["days_1_30_cents"] == 75_000
    assert over["overdue_cents"] == 75_000
    assert over["recommended_hold"] is True

    old = _row(report, "OLD-1")
    assert old["balance_cents"] == 40_000
    assert old["credit_limit_cents"] == 0
    assert old["over_limit"] is False
    assert old["headroom_cents"] is None
    assert old["utilisation_percent"] is None
    assert old["days_31_60_cents"] == 30_000
    assert old["days_1_30_cents"] == 10_000
    assert old["oldest_age_days"] == 54

    blocked = _row(report, "BLOCKED-1")
    assert blocked["blocked"] is True
    assert blocked["days_over_90_cents"] == 30_000
    assert blocked["oldest_age_days"] == 104
    assert blocked["hold_reasons"] == ["over_credit_limit", "overdue_beyond_threshold"]
    assert blocked["recommended_hold"] is False

    edge = _row(report, "EDGE-1")
    assert edge["oldest_age_days"] == 30
    assert edge["hold_reasons"] == []
    assert edge["recommended_hold"] is False

    current = _row(report, "CURRENT-1")
    assert current["current_cents"] == 20_000
    assert current["overdue_cents"] == 0
    assert current["headroom_cents"] == 80_000
    assert current["utilisation_percent"] == 20.0
    assert current["oldest_age_days"] == 0

    credit = _row(report, "CREDIT-1")
    assert credit["balance_cents"] == -5_000
    assert credit["current_cents"] == 0
    assert credit["oldest_due_at"] is None
    assert credit["oldest_age_days"] is None
    assert credit["hold_reasons"] == []


def test_report_is_read_only(store: Store) -> None:
    _seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    credit_control.credit_control_report(store, AS_OF)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after == {"n": 0}
    blocked = store.fetch_all("SELECT code FROM customers WHERE blocked = 1 ORDER BY code")
    assert [row["code"] for row in blocked] == ["BLOCKED-1", "CREDIT-1"]


def test_threshold_boundary_and_wider_threshold(store: Store) -> None:
    _seed_world(store)
    strict = credit_control.credit_control_report(store, AS_OF, threshold_days=53)
    assert [hold["customer_code"] for hold in strict["recommended_holds"]] == [
        "OLD-1",
        "OVER-1",
    ]
    wider = credit_control.credit_control_report(store, AS_OF, threshold_days=54)
    assert [hold["customer_code"] for hold in wider["recommended_holds"]] == ["OVER-1"]


def test_apply_holds_blocks_and_audits_exactly(store: Store, actor: str) -> None:
    ids = _seed_world(store)
    result = credit_control.apply_holds(store, actor, 30, as_of=AS_OF)

    assert result["as_of"] == "2026-03-15T09:00:00Z"
    assert result["threshold_days"] == 30
    assert result["held_count"] == 2
    assert [hold["customer_code"] for hold in result["held"]] == ["OLD-1", "OVER-1"]
    assert result["already_blocked"] == ["BLOCKED-1"]

    blocked = store.fetch_all("SELECT code FROM customers WHERE blocked = 1 ORDER BY code")
    assert [row["code"] for row in blocked] == [
        "BLOCKED-1",
        "CREDIT-1",
        "OLD-1",
        "OVER-1",
    ]
    audits = store.fetch_all(
        "SELECT actor, action, entity, entity_id, detail FROM audit_log ORDER BY id"
    )
    assert len(audits) == 2
    assert audits[0]["actor"] == actor
    assert audits[0]["action"] == "customer.block"
    assert audits[0]["entity"] == "customer"
    assert audits[0]["entity_id"] == ids["OLD-1"]
    assert json.loads(audits[0]["detail"]) == {
        "credit_hold": True,
        "customer_code": "OLD-1",
        "reasons": ["overdue_beyond_threshold"],
        "balance_cents": 40_000,
        "over_by_cents": 0,
        "oldest_due_at": "2026-01-20T09:00:00Z",
        "oldest_age_days": 54,
        "threshold_days": 30,
        "as_of": "2026-03-15T09:00:00Z",
    }
    assert audits[1]["entity_id"] == ids["OVER-1"]
    assert json.loads(audits[1]["detail"])["reasons"] == ["over_credit_limit"]


def test_apply_holds_second_run_is_no_op(store: Store, actor: str) -> None:
    _seed_world(store)
    credit_control.apply_holds(store, actor, 30, as_of=AS_OF)
    again = credit_control.apply_holds(store, actor, 30, as_of=AS_OF)
    assert again["held"] == []
    assert again["held_count"] == 0
    assert again["already_blocked"] == ["BLOCKED-1", "OLD-1", "OVER-1"]
    count = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert count == {"n": 2}


def test_apply_holds_nobody_qualifies_writes_nothing(store: Store, actor: str) -> None:
    with store.transaction():
        customer = _customer(store, "FINE-1", limit_cents=100_000)
        _rental_charge(store, customer, due_at="2026-03-20T09:00:00Z", charge_cents=20_000)
    result = credit_control.apply_holds(store, actor, 30, as_of=AS_OF)
    assert result["held"] == []
    assert result["already_blocked"] == []
    assert store.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == {"n": 0}
    row = store.fetch_one("SELECT blocked FROM customers WHERE code = 'FINE-1'")
    assert row == {"blocked": 0}


def test_empty_store_report(store: Store) -> None:
    report = credit_control.credit_control_report(store, AS_OF)
    assert report["customers"] == []
    assert report["over_limit"] == []
    assert report["blocked_with_balance"] == []
    assert report["recommended_holds"] == []
    assert report["totals"]["customer_count"] == 0
    assert report["totals"]["balance_cents"] == 0


def test_utilisation_rounding(store: Store) -> None:
    with store.transaction():
        customer = _customer(store, "THIRD-1", limit_cents=30_000)
        _rental_charge(store, customer, due_at="2026-03-20T09:00:00Z", charge_cents=10_000)
    report = credit_control.credit_control_report(store, "2026-03-15T09:00:00Z")
    assert _row(report, "THIRD-1")["utilisation_percent"] == 33.33


@pytest.mark.parametrize("threshold", [-1, 3651, True, "30", 1.5])
def test_bad_threshold_refused(store: Store, actor: str, threshold: object) -> None:
    _seed_world(store)
    with raises_code(ValidationError, "bad_int"):
        credit_control.credit_control_report(store, AS_OF, threshold_days=threshold)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        credit_control.apply_holds(store, actor, threshold, as_of=AS_OF)  # type: ignore[arg-type]
    assert store.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == {"n": 0}


def test_bad_inputs_refused(store: Store, actor: str) -> None:
    _seed_world(store)
    with raises_code(ValidationError, "blank"):
        credit_control.apply_holds(store, "  ", 30, as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        credit_control.credit_control_report(store, datetime(2026, 3, 15, 9, 0))
    with raises_code(ValidationError, "bad_time"):
        credit_control.credit_control_report(store, "not-a-time")
    assert store.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == {"n": 0}
