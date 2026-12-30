"""Revenue quality: exact cohort settlement, mix, leakage and score."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_returned_rental,
    raises_code,
)
from kitward import revenue_quality
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 15, tzinfo=timezone.utc)
END = datetime(2026, 3, 15, tzinfo=timezone.utc)
AS_OF = datetime(2026, 3, 15, tzinfo=timezone.utc)


def _rental(
    store: Store, rental_id: int, customer_id: int, asset_id: int, checked_out: str, due: str
) -> None:
    insert_returned_rental(
        store,
        rental_id,
        customer_id,
        [asset_id],
        checked_out_at=checked_out,
        due_at=due,
        deposit_held_cents=0,
    )


@pytest.fixture()
def world(store: Store) -> Store:
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA")
    insert_customer(store, "QUIET")

    # ALPHA completed a hire returned before the window: repeat.
    _rental(store, 10, alpha, asset, "2026-01-02T09:00:00Z", "2026-01-09T09:00:00Z")
    insert_charge(store, 10, "rental", 999999, "2026-01-05T09:00:00Z")

    _rental(store, 1, alpha, asset, "2026-02-02T09:00:00Z", "2026-02-09T09:00:00Z")
    insert_charge(store, 1, "rental", 60000, "2026-02-05T09:00:00Z")
    insert_charge(store, 1, "delivery", 5000, "2026-02-05T10:00:00Z")
    insert_charge(store, 1, "damage", 10000, "2026-02-10T09:00:00Z")
    insert_charge(store, 1, "damage", -2000, "2026-02-11T09:00:00Z")
    insert_payment(store, alpha, 1, "deposit", 40000, "2026-02-02T09:00:00Z")
    insert_payment(store, alpha, 1, "payment", 50000, "2026-02-20T09:00:00Z")
    insert_payment(store, alpha, 1, "refund", 3000, "2026-02-21T09:00:00Z", "goodwill")
    insert_payment(
        store, alpha, 1, "refund", 40000, "2026-02-22T09:00:00Z", "Deposit Refund: returned clean"
    )
    insert_payment(store, alpha, 1, "writeoff", 3000, "2026-03-10T09:00:00Z")
    # After as_of: invisible.
    insert_payment(store, alpha, 1, "payment", 9999, "2026-04-01T09:00:00Z")

    _rental(store, 2, beta, asset, "2026-02-03T09:00:00Z", "2026-02-10T09:00:00Z")
    insert_charge(store, 2, "rental", 30000, "2026-02-06T09:00:00Z")
    insert_charge(store, 2, "late", 6000, "2026-02-12T09:00:00Z")
    insert_charge(store, 2, "cleaning", 4000, "2026-02-12T10:00:00Z")
    insert_charge(store, 2, "other", 2000, "2026-03-02T09:00:00Z")
    insert_charge(store, 2, "other", -1000, "2026-03-02T10:00:00Z")
    # Outside the half-open window on both sides: never counted.
    insert_charge(store, 2, "rental", 888888, "2026-01-14T23:59:59Z")
    insert_charge(store, 2, "rental", 777777, "2026-03-15T00:00:00Z")
    insert_payment(store, beta, 2, "payment", 41000, "2026-02-25T09:00:00Z")

    _rental(store, 3, gamma, asset, "2026-02-04T09:00:00Z", "2026-02-11T09:00:00Z")
    insert_charge(store, 3, "rental", 10000, "2026-02-07T09:00:00Z")
    insert_payment(store, gamma, 3, "writeoff", 10000, "2026-02-25T09:00:00Z")
    return store


def _report(world: Store, **kwargs: Any) -> dict[str, Any]:
    return revenue_quality.revenue_quality_report(world, START, END, as_of=AS_OF, **kwargs)


def test_totals_and_score_exact(world: Store) -> None:
    before = audit_count(world)
    report = _report(world)
    assert audit_count(world) == before  # read-only
    assert report["starts_at"] == "2026-01-15T00:00:00Z"
    assert report["ends_at"] == "2026-03-15T00:00:00Z"
    assert report["as_of"] == "2026-03-15T00:00:00Z"
    assert report["totals"] == {
        "gross_cents": 127000,
        "credits_cents": 3000,
        "net_cents": 124000,
        "core_net_cents": 105000,
        "friction_net_cents": 18000,
        "other_net_cents": 1000,
        "cash_collected_cents": 88000,
        "writeoff_cents": 13000,
        "outstanding_cents": 23000,
        "deposit_memo_cents": 80000,
        "repeat_net_cents": 73000,
        "new_net_cents": 51000,
        "charge_count": 10,
        "rental_count": 3,
        "billed_customer_count": 3,
        "registered_customer_count": 4,
        "repeat_customer_count": 1,
    }
    assert report["quality"] == {
        "score": 74.58,
        "band": "good",
        "collection_points": 28.39,
        "core_mix_points": 16.94,
        "leakage_points": 17.48,
        "repeat_share_points": 11.77,
        "collection_percent": 70.97,
        "core_share_percent": 84.68,
        "friction_share_percent": 14.52,
        "credit_rate_percent": 2.36,
        "leakage_percent": 12.6,
        "repeat_share_percent": 58.87,
        "flags": ["writeoffs_present", "low_collection"],
    }


def test_customers_kinds_months_exact(world: Store) -> None:
    report = _report(world)
    alpha, beta, gamma = report["customers"]
    assert [c["customer_code"] for c in report["customers"]] == ["ALPHA", "BETA", "GAMMA"]
    assert alpha["rank"] == 1 and alpha["repeat_customer"] is True
    assert alpha["gross_cents"] == 75000 and alpha["net_cents"] == 73000
    assert alpha["core_net_cents"] == 65000 and alpha["friction_net_cents"] == 8000
    assert alpha["cash_collected_cents"] == 47000
    assert alpha["writeoff_cents"] == 3000 and alpha["outstanding_cents"] == 23000
    assert alpha["deposit_refunds_cents"] == 40000
    assert alpha["collection_percent"] == 64.38
    assert alpha["net_share_percent"] == 58.87
    assert alpha["credit_rate_percent"] == 2.67
    assert alpha["rental_count"] == 1 and alpha["charge_count"] == 4
    assert beta["repeat_customer"] is False
    assert beta["net_cents"] == 41000 and beta["outstanding_cents"] == 0
    assert beta["collection_percent"] == 100.0 and beta["net_share_percent"] == 33.06
    assert gamma["net_cents"] == 10000 and gamma["cash_collected_cents"] == 0
    assert gamma["outstanding_cents"] == 0 and gamma["collection_percent"] == 0.0
    assert gamma["net_share_percent"] == 8.06

    kinds = {row["kind"]: row for row in report["by_kind"]}
    assert kinds["rental"]["net_cents"] == 100000
    assert kinds["rental"]["net_share_percent"] == 80.65
    assert kinds["damage"]["gross_cents"] == 10000
    assert kinds["damage"]["credits_cents"] == 2000
    assert kinds["damage"]["net_cents"] == 8000
    assert kinds["damage"]["net_share_percent"] == 6.45
    assert kinds["late"]["net_cents"] == 6000
    assert kinds["cleaning"]["net_cents"] == 4000
    assert kinds["delivery"]["net_cents"] == 5000
    assert kinds["other"]["net_cents"] == 1000
    assert sum(row["net_cents"] for row in report["by_kind"]) == 124000

    assert report["by_month"] == [
        {
            "month": "2026-01",
            "gross_cents": 0,
            "credits_cents": 0,
            "net_cents": 0,
            "charge_count": 0,
        },
        {
            "month": "2026-02",
            "gross_cents": 125000,
            "credits_cents": 2000,
            "net_cents": 123000,
            "charge_count": 8,
        },
        {
            "month": "2026-03",
            "gross_cents": 2000,
            "credits_cents": 1000,
            "net_cents": 1000,
            "charge_count": 2,
        },
    ]


def test_limit_filter_and_single(world: Store) -> None:
    limited = _report(world, limit=1)
    assert limited["shown_count"] == 1 and limited["truncated"] is True
    assert limited["totals"]["net_cents"] == 124000
    assert limited["quality"]["score"] == 74.58

    beta = _report(world, customer_code="BETA")
    assert beta["totals"]["net_cents"] == 41000
    assert beta["quality"]["score"] == 74.16
    assert beta["quality"]["flags"] == ["friction_heavy", "new_customer_heavy"]
    assert beta["quality"]["repeat_share_points"] == 0.0

    gamma = revenue_quality.customer_revenue_quality(world, "GAMMA", START, END, as_of=AS_OF)
    assert gamma["quality"]["score"] == 20.0
    assert gamma["quality"]["band"] == "poor"
    assert gamma["quality"]["flags"] == [
        "writeoffs_present",
        "low_collection",
        "new_customer_heavy",
    ]
    assert gamma["customer"]["customer_code"] == "GAMMA"

    quiet = revenue_quality.customer_revenue_quality(world, "QUIET", START, END, as_of=AS_OF)
    assert quiet["customer"] is None
    assert quiet["quality"]["score"] is None
    assert quiet["quality"]["band"] == "no_revenue"

    rows = revenue_quality.revenue_quality_rows(_report(world))
    assert [row["customer_code"] for row in rows] == ["ALPHA", "BETA", "GAMMA"]
    with raises_code(ValidationError, "bad_report"):
        revenue_quality.revenue_quality_rows({"customers": [{"x": 1}]})
    with raises_code(NotFoundError, "customer_not_found"):
        _report(world, customer_code="NOPE")


def test_past_as_of_reproduces_that_day(world: Store) -> None:
    report = revenue_quality.revenue_quality_report(
        world, START, END, as_of=datetime(2026, 2, 28, tzinfo=timezone.utc)
    )
    # March charges and the March write-off are invisible.
    assert report["totals"]["gross_cents"] == 125000
    assert report["totals"]["credits_cents"] == 2000
    assert report["totals"]["net_cents"] == 123000
    assert report["totals"]["writeoff_cents"] == 10000
    assert report["totals"]["outstanding_cents"] == 25000


def test_empty_and_negative_net(store: Store) -> None:
    empty = revenue_quality.revenue_quality_report(store, START, END, as_of=AS_OF)
    assert empty["totals"]["net_cents"] == 0
    assert empty["quality"]["score"] is None
    assert empty["quality"]["band"] == "no_revenue"
    assert empty["quality"]["flags"] == ["no_revenue"]
    assert empty["customers"] == []

    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    cust = insert_customer(store, "CUST")
    _rental(store, 1, cust, asset, "2026-02-02T09:00:00Z", "2026-02-09T09:00:00Z")
    insert_charge(store, 1, "rental", 1000, "2026-02-05T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-06T09:00:00Z")
    report = revenue_quality.revenue_quality_report(store, START, END, as_of=AS_OF)
    assert report["totals"]["net_cents"] == -4000
    assert report["quality"]["score"] is None
    assert report["quality"]["band"] == "negative_net"
    assert report["quality"]["leakage_points"] == 0.0
    assert report["quality"]["collection_points"] is None
    assert report["quality"]["flags"] == ["negative_net", "high_credits"]


def test_offset_text_equivalence(world: Store) -> None:
    aware = _report(world)
    text = revenue_quality.revenue_quality_report(
        world,
        "2026-01-15T02:00:00+02:00",
        "2026-03-15T02:00:00+02:00",
        as_of="2026-03-15T02:00:00+02:00",
    )
    assert text["totals"] == aware["totals"]
    assert text["quality"] == aware["quality"]


class _OffsetLess(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return "X"

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_validation_matrix(world: Store) -> None:
    cases: list[tuple[dict[str, Any], str]] = [
        ({"starts_at": END, "ends_at": START}, "bad_window"),
        ({"starts_at": START, "ends_at": START}, "bad_window"),
        ({"starts_at": START, "ends_at": START + timedelta(days=3661)}, "bad_window"),
        ({"starts_at": "2026-01-15T00:00:00.5Z", "ends_at": END}, "bad_time"),
        ({"starts_at": datetime(2026, 1, 15), "ends_at": END}, "bad_time"),
        ({"starts_at": datetime(2026, 1, 15, tzinfo=_OffsetLess()), "ends_at": END}, "bad_time"),
        (
            {
                "starts_at": START,
                "ends_at": END,
                "as_of": datetime(2026, 1, 1, tzinfo=timezone.utc),
            },
            "bad_time",
        ),
        ({"starts_at": START, "ends_at": END, "limit": 0}, "bad_int"),
        ({"starts_at": START, "ends_at": END, "limit": True}, "bad_int"),
        ({"starts_at": START, "ends_at": END, "limit": 10**5000}, "bad_int"),
    ]
    for kwargs, code in cases:
        kwargs.setdefault("as_of", AS_OF)
        with raises_code(ValidationError, code):
            revenue_quality.revenue_quality_report(world, **kwargs)
