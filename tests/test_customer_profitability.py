"""Customer profitability: exact components, discounts and ranking."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import (
    assert_validation_refusals,
    audit_row,
    fulfilled_rental_row,
    insert_customer,
    raises_code,
)
from kitward import customer_profitability, reports
from kitward.errors import NotFoundError
from kitward.store import Store

START = datetime(2026, 2, 1, tzinfo=timezone.utc)
END = datetime(2026, 3, 1, tzinfo=timezone.utc)
CREATED = "2026-01-01T00:00:00Z"


def _rental(store: Store, customer_id: int, charges: list[tuple[str, int, str]]) -> int:
    """One fulfilled rental carrying the given charges; returns reservation id."""
    return fulfilled_rental_row(
        store,
        customer_id,
        starts_at="2026-02-02T09:00:00Z",
        ends_at="2026-02-09T09:00:00Z",
        reservation_created_at=CREATED,
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        returned_at="2026-02-09T09:00:00Z",
        rental_created_at=CREATED,
        charges=charges,
    )[0]


_audit = audit_row


@pytest.fixture()
def world(store: Store) -> Store:
    alpha = insert_customer(store, "ALPHA")
    reservation = _rental(
        store,
        alpha,
        [
            ("rental", 100000, "2026-02-01T00:00:00Z"),  # window start counts
            ("late", 10000, "2026-02-10T09:00:00Z"),
            ("damage", 30000, "2026-02-10T09:00:00Z"),
            ("damage", -5000, "2026-02-11T09:00:00Z"),
            ("delivery", 8000, "2026-02-02T09:00:00Z"),
            ("delivery", -8000, "2026-02-03T09:00:00Z"),
            ("cleaning", 4000, "2026-02-10T09:00:00Z"),
            ("other", -1000, "2026-02-12T09:00:00Z"),
            ("rental", 999999, "2026-01-31T23:59:59Z"),  # before window
            ("rental", 888888, "2026-03-01T00:00:00Z"),  # window end excluded
        ],
    )
    _audit(
        store,
        "reservation.created",
        "reservation",
        reservation,
        "customer ALPHA, 1 asset(s), 2026-02-02T09:00:00Z to "
        "2026-02-09T09:00:00Z; pricing base 120000 cents, weekend uplift "
        "0 cents, discount 20000 cents, quoted 100000 cents",
        "2026-02-01T08:00:00Z",
    )
    _audit(
        store,
        "discount_code.applied",
        "customer",
        alpha,
        "code SAVE10 customer ALPHA quoted_cents 50000 discount_cents 5000 total_cents 45000",
        "2026-02-10T08:00:00Z",
    )
    # A pricing row whose amounts do not reconcile is unreadable.
    _audit(
        store,
        "reservation.created",
        "reservation",
        reservation,
        "customer ALPHA, 1 asset(s), 2026-02-02T09:00:00Z to "
        "2026-02-09T09:00:00Z; pricing base 10000 cents, weekend uplift "
        "0 cents, discount 9000 cents, quoted 5000 cents",
        "2026-02-12T08:00:00Z",
    )

    beta = insert_customer(store, "BETA")
    _rental(
        store,
        beta,
        [
            ("rental", 80000, "2026-02-05T09:00:00Z"),
            ("damage", 10000, "2026-02-06T09:00:00Z"),
            ("delivery", 5000, "2026-02-05T09:00:00Z"),
            ("other", 5000, "2026-02-06T09:00:00Z"),
        ],
    )
    _audit(
        store,
        "discount_code.applied",
        "customer",
        beta,
        "code LOYAL customer BETA quoted_cents 90000 discount_cents 10000 total_cents 80000",
        "2026-02-04T08:00:00Z",
    )
    _audit(
        store,
        "discount_code.applied",
        "customer",
        beta,
        "code BROKEN customer BETA quoted_cents 90000 discount_cents 10000 total_cents 70000",
        "2026-02-13T08:00:00Z",
    )
    # Recorded at the window end: excluded, not unreadable.
    _audit(
        store,
        "discount_code.applied",
        "customer",
        beta,
        "code LATE customer BETA quoted_cents 10000 discount_cents 1000 total_cents 9000",
        "2026-03-01T00:00:00Z",
    )
    # An orphan discount row is unreadable and attributed to nobody.
    _audit(
        store,
        "discount_code.applied",
        "customer",
        999999,
        "code GHOST customer GHOST quoted_cents 10000 discount_cents 1000 total_cents 9000",
        "2026-02-14T08:00:00Z",
    )

    insert_customer(store, "GAMMA")
    for code in ("DELTA", "ECHO"):
        customer = insert_customer(store, code)
        _rental(store, customer, [("rental", 138000, "2026-02-15T09:00:00Z")])
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["customer_code"]: row for row in report["customers"]}


def test_ranking_and_components_exact(world: Store) -> None:
    report = customer_profitability.customer_profitability(world, START, END)
    assert report["starts_at"] == "2026-02-01T00:00:00Z"
    assert report["ends_at"] == "2026-03-01T00:00:00Z"
    assert report["truncated"] is False
    # Net tie at 138000: ALPHA wins on gross, DELTA/ECHO split by code.
    assert [(row["rank"], row["customer_code"]) for row in report["customers"]] == [
        (1, "ALPHA"),
        (2, "DELTA"),
        (3, "ECHO"),
        (4, "BETA"),
        (5, "GAMMA"),
    ]
    rows = _by_code(report)
    alpha = rows["ALPHA"]
    assert alpha["rental_count"] == 1
    assert alpha["charge_count"] == 8
    assert alpha["rental_cents"] == 100000
    assert alpha["late_cents"] == 10000
    assert alpha["cleaning_cents"] == 4000
    assert alpha["other_cents"] == -1000
    assert alpha["damage_gross_cents"] == 30000
    assert alpha["damage_credits_cents"] == 5000
    assert alpha["damage_cents"] == 25000
    assert alpha["delivery_gross_cents"] == 8000
    assert alpha["delivery_credits_cents"] == 8000
    assert alpha["delivery_cents"] == 0
    assert alpha["gross_revenue_cents"] == 152000
    assert alpha["credits_cents"] == 14000
    assert alpha["net_cents"] == 138000
    assert alpha["pricing_discount_cents"] == 20000
    assert alpha["discount_code_cents"] == 5000
    assert alpha["recorded_discount_cents"] == 25000
    assert alpha["discount_count"] == 2
    assert alpha["unreadable_discount_records"] == 1
    assert alpha["recorded_discount_rate_percent"] == 15.34
    assert alpha["net_share_percent"] == 26.85

    beta = rows["BETA"]
    assert beta["gross_revenue_cents"] == 100000
    assert beta["credits_cents"] == 0
    assert beta["net_cents"] == 100000
    assert beta["damage_cents"] == 10000
    assert beta["delivery_cents"] == 5000
    assert beta["recorded_discount_cents"] == 10000
    assert beta["unreadable_discount_records"] == 1
    assert beta["recorded_discount_rate_percent"] == 9.09
    assert beta["net_share_percent"] == 19.46

    gamma = rows["GAMMA"]
    assert gamma["net_cents"] == 0
    assert gamma["charge_count"] == 0
    assert gamma["recorded_discount_rate_percent"] is None
    assert gamma["net_share_percent"] == 0.0


def test_totals_reconcile_with_revenue_report(world: Store) -> None:
    report = customer_profitability.customer_profitability(world, START, END)
    totals = report["totals"]
    assert totals["customer_count"] == 5
    assert totals["active_customer_count"] == 4
    assert totals["rental_count"] == 4
    assert totals["charge_count"] == 14
    assert totals["gross_revenue_cents"] == 528000
    assert totals["credits_cents"] == 14000
    assert totals["net_cents"] == 514000
    assert totals["damage_cents"] == 35000
    assert totals["delivery_cents"] == 5000
    assert totals["pricing_discount_cents"] == 20000
    assert totals["discount_code_cents"] == 15000
    assert totals["recorded_discount_cents"] == 35000
    assert totals["discount_count"] == 3
    assert totals["unreadable_discount_records"] == 3
    # The net identity holds per row and in total.
    for row in report["customers"]:
        assert row["gross_revenue_cents"] - row["credits_cents"] == row["net_cents"]
        assert (
            row["rental_cents"]
            + row["late_cents"]
            + row["damage_cents"]
            + row["cleaning_cents"]
            + row["delivery_cents"]
            + row["other_cents"]
            == row["net_cents"]
        )
    revenue = reports.revenue(world, START, END)
    assert revenue["total_cents"] == totals["net_cents"]
    assert revenue["charge_count"] == totals["charge_count"]
    by_kind = {row["kind"]: row["total_cents"] for row in revenue["by_kind"]}
    assert by_kind == {
        "cleaning": 4000,
        "damage": 35000,
        "delivery": 5000,
        "late": 10000,
        "other": 4000,
        "rental": 456000,
    }


def test_customer_filter_and_limit(world: Store) -> None:
    report = customer_profitability.customer_profitability(world, START, END, customer_code="BETA")
    assert [row["customer_code"] for row in report["customers"]] == ["BETA"]
    assert report["customers"][0]["rank"] == 4
    assert report["totals"]["net_cents"] == 514000

    limited = customer_profitability.customer_profitability(world, START, END, limit=2)
    assert [row["customer_code"] for row in limited["customers"]] == ["ALPHA", "DELTA"]
    assert limited["customer_count"] == 2
    assert limited["truncated"] is True
    assert limited["totals"]["customer_count"] == 5

    with raises_code(NotFoundError, "customer_not_found"):
        customer_profitability.customer_profitability(world, START, END, customer_code="NOPE-1")


def test_offset_text_and_read_only(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    report = customer_profitability.customer_profitability(
        world, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"
    )
    assert report["totals"]["net_cents"] == 514000
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


def test_rows_flatten(world: Store) -> None:
    report = customer_profitability.customer_profitability(world, START, END)
    rows = customer_profitability.profitability_rows(report)
    assert [row["customer_code"] for row in rows] == ["ALPHA", "DELTA", "ECHO", "BETA", "GAMMA"]
    assert rows[0]["net_cents"] == 138000
    assert_validation_refusals(
        ("bad_report", lambda: customer_profitability.profitability_rows({"customers": "nope"})),
        ("bad_report", lambda: customer_profitability.profitability_rows({})),
    )


def test_empty_store(store: Store) -> None:
    report = customer_profitability.customer_profitability(store, START, END)
    assert report["customers"] == []
    assert report["totals"]["net_cents"] == 0
    assert report["totals"]["customer_count"] == 0


def test_validation(world: Store) -> None:
    assert_validation_refusals(
        ("bad_window", lambda: customer_profitability.customer_profitability(world, END, START)),
        ("bad_window", lambda: customer_profitability.customer_profitability(world, START, START)),
        (
            "bad_time",
            lambda: customer_profitability.customer_profitability(
                world, "2026-02-01T00:00:00.500Z", END
            ),
        ),
        (
            "bad_time",
            lambda: customer_profitability.customer_profitability(world, datetime(2026, 2, 1), END),
        ),
        (
            "bad_int",
            lambda: customer_profitability.customer_profitability(world, START, END, limit=0),
        ),
        (
            "bad_int",
            lambda: customer_profitability.customer_profitability(world, START, END, limit=True),
        ),
        (
            "bad_code",
            lambda: customer_profitability.customer_profitability(
                world, START, END, customer_code="not a code"
            ),
        ),
    )
