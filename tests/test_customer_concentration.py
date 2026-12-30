"""Customer dependency concentration: exact shares and scenarios."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_reservation,
    insert_returned_rental,
    raises_code,
)
from kitward import customer_concentration
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc  # datetime.UTC is 3.11+; the alias is the same object

FEB = "2026-02-01T00:00:00Z"
MAR = "2026-03-01T00:00:00Z"


def _seed(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", depot, category)
    saw = insert_asset(store, "SAW-1", depot, category)
    acme = insert_customer(store, "ACME", blocked=1)
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA")
    insert_customer(store, "NEVER")
    insert_returned_rental(
        store,
        1,
        acme,
        [gen],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-12T09:00:00Z",
        deposit_held_cents=50000,
    )
    insert_returned_rental(
        store,
        2,
        beta,
        [saw],
        checked_out_at="2026-02-03T09:00:00Z",
        due_at="2026-02-08T09:00:00Z",
        deposit_held_cents=40000,
    )
    insert_returned_rental(
        store,
        3,
        gamma,
        [gen],
        checked_out_at="2026-02-04T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=0,
    )
    # Window charges: ACME net 55,000, BETA 30,000, GAMMA -5,000.
    insert_charge(store, 1, "rental", 60000, "2026-02-02T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-12T09:00:00Z")
    insert_charge(store, 2, "rental", 30000, "2026-02-03T09:00:00Z")
    insert_charge(store, 3, "rental", 10000, "2026-02-04T09:00:00Z")
    insert_charge(store, 3, "cleaning", -15000, "2026-02-09T09:00:00Z")
    # Prior window (28 days before February): ACME and BETA 20,000 each.
    insert_charge(store, 1, "rental", 20000, "2026-01-10T09:00:00Z")
    insert_charge(store, 2, "rental", 20000, "2026-01-10T09:00:00Z")
    # Before the prior window: counts in the balance, not the trend.
    insert_charge(store, 1, "other", 777, "2026-01-02T09:00:00Z")
    # Balances at 1 March: ACME owes 50,000, BETA 30,000, GAMMA -5,000.
    insert_payment(store, acme, 1, "deposit", 50000, "2026-02-02T09:00:00Z")
    insert_payment(store, acme, 1, "payment", 25777, "2026-02-20T09:00:00Z")
    insert_payment(store, acme, 1, "refund", 20000, "2026-02-13T09:00:00Z", "deposit refund")
    insert_payment(store, beta, 2, "payment", 20000, "2026-02-20T09:00:00Z")
    # Forward pipeline: confirmed from 1 March only.
    insert_reservation(
        store,
        acme,
        [(gen, 10000)],
        starts_at="2026-03-05T09:00:00Z",
        ends_at="2026-03-09T09:00:00Z",
        status="confirmed",
        quoted_cents=40000,
    )
    insert_reservation(
        store,
        beta,
        [(saw, 10000)],
        starts_at="2026-03-06T09:00:00Z",
        ends_at="2026-03-07T09:00:00Z",
        status="confirmed",
        quoted_cents=10000,
    )
    insert_reservation(
        store,
        gamma,
        [(gen, 10000)],
        starts_at="2026-03-06T09:00:00Z",
        ends_at="2026-03-07T09:00:00Z",
        status="draft",
        quoted_cents=99999,
    )
    insert_reservation(
        store,
        beta,
        [(saw, 10000)],
        starts_at="2026-02-20T09:00:00Z",
        ends_at="2026-02-21T09:00:00Z",
        status="confirmed",
        quoted_cents=7777,
    )


def test_customer_concentration_exact(store: Store) -> None:
    _seed(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log", ())
    report = customer_concentration.customer_concentration_report(store, FEB, MAR)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log", ())
    assert before == after  # read-only

    assert report["prior_starts_at"] == "2026-01-04T00:00:00Z"
    totals = report["totals"]
    assert totals["customer_count"] == 4
    assert totals["active_customer_count"] == 3
    assert totals["gross_cents"] == 100000
    assert totals["credits_cents"] == 20000
    assert totals["net_cents"] == 80000
    assert totals["positive_net_cents"] == 85000
    assert totals["prior_net_cents"] == 40000
    assert totals["receivables_cents"] == 80000
    assert totals["credit_balances_cents"] == 5000
    assert totals["custody_cents"] == 70000
    assert totals["pipeline_cents"] == 50000
    assert totals["pipeline_booking_count"] == 2
    assert totals["band_counts"] == {
        "dominant": 1,
        "high": 1,
        "material": 0,
        "moderate": 0,
        "low": 2,
        "unrated": 0,
    }
    assert report["watchlist"] == ["ACME", "BETA"]
    assert report["flags"] == [
        "single_customer_majority",
        "top_three_majority",
        "receivables_concentrated",
        "pipeline_concentrated",
        "largest_customer_blocked",
        "negative_net_customer",
    ]

    acme, beta, never, gamma = report["customers"]
    assert (acme["customer_code"], acme["rank"], acme["band"]) == ("ACME", 1, "dominant")
    assert acme["blocked"] is True
    assert acme["net_cents"] == 55000
    assert acme["net_share_percent"] == 68.75
    assert acme["positive_net_share_percent"] == 64.71
    assert acme["prior_positive_net_share_percent"] == 50.0
    assert acme["share_change_points"] == 14.71
    assert acme["balance_cents"] == 50000
    assert acme["receivables_share_percent"] == 62.5
    assert acme["custody_cents"] == 30000
    assert acme["custody_share_percent"] == 42.86
    assert acme["pipeline_share_percent"] == 80.0
    assert acme["dependency_percent"] == 67.98
    assert acme["cumulative_dependency_percent"] == 67.98

    assert (beta["customer_code"], beta["rank"], beta["band"]) == ("BETA", 2, "high")
    assert beta["positive_net_share_percent"] == 35.29
    assert beta["share_change_points"] == -14.71
    assert beta["dependency_percent"] == 32.02
    assert beta["cumulative_dependency_percent"] == 100.0

    assert (never["customer_code"], never["rank"]) == ("NEVER", 3)
    assert never["dependency_percent"] == 0.0
    assert gamma["customer_code"] == "GAMMA"
    assert gamma["net_share_percent"] == -6.25
    assert gamma["credit_balance_cents"] == 5000
    assert gamma["receivables_cents"] == 0

    dimensions = report["dimensions"]
    assert dimensions["revenue"]["hhi"] == 5432.53
    assert dimensions["revenue"]["effective_customer_count"] == 1.84
    assert dimensions["revenue"]["top_1_share_percent"] == 64.71
    assert dimensions["revenue"]["top_3_share_percent"] == 100.0
    assert dimensions["prior_revenue"]["hhi"] == 5000.0
    assert dimensions["receivables"]["hhi"] == 5312.5
    assert dimensions["custody"]["hhi"] == 5102.04
    assert dimensions["custody"]["top_1_share_percent"] == 57.14
    assert dimensions["pipeline"]["hhi"] == 6800.0

    lose_one = report["scenarios"]["lose_top_1"]
    assert lose_one["customer_codes"] == ["ACME"]
    assert lose_one["lost_net_cents"] == 55000
    assert lose_one["lost_share_percent"] == 68.75
    assert lose_one["remaining_net_cents"] == 25000
    assert lose_one["lost_receivables_cents"] == 50000
    assert lose_one["lost_pipeline_cents"] == 40000
    lose_three = report["scenarios"]["lose_top_3"]
    assert lose_three["customer_codes"] == ["ACME", "BETA"]
    assert lose_three["lost_net_cents"] == 85000
    assert lose_three["lost_share_percent"] == 106.25
    assert lose_three["remaining_net_cents"] == -5000


def test_limit_single_and_rows(store: Store) -> None:
    _seed(store)
    limited = customer_concentration.customer_concentration_report(store, FEB, MAR, limit=1)
    assert [c["customer_code"] for c in limited["customers"]] == ["ACME"]
    assert limited["truncated"] is True
    assert limited["totals"]["net_cents"] == 80000  # totals cover everyone

    single = customer_concentration.customer_concentration(store, "BETA", FEB, MAR)
    assert single["customer"]["rank"] == 2
    assert single["customer"]["dependency_percent"] == 32.02
    with raises_code(NotFoundError, "customer_not_found"):
        customer_concentration.customer_concentration(store, "NOPE", FEB, MAR)

    rows = customer_concentration.customer_concentration_rows(limited)
    assert rows[0]["customer_code"] == "ACME"
    with raises_code(ValidationError, "bad_report"):
        customer_concentration.customer_concentration_rows({"customers": [{"x": 1}]})
    with raises_code(ValidationError, "bad_report"):
        customer_concentration.customer_concentration_rows({})


def test_over_refunded_custody_floored(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", depot, category)
    acme = insert_customer(store, "ACME")
    insert_returned_rental(
        store,
        1,
        acme,
        [gen],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-12T09:00:00Z",
        deposit_held_cents=10000,
    )
    insert_charge(store, 1, "rental", 10000, "2026-02-02T09:00:00Z")
    insert_payment(store, acme, 1, "refund", 15000, "2026-02-13T09:00:00Z", "Deposit Refund")
    report = customer_concentration.customer_concentration_report(store, FEB, MAR)
    assert report["totals"]["custody_cents"] == 0
    assert report["totals"]["over_refunded_rental_count"] == 1
    assert "over_refunded_deposits" in report["flags"]
    # The deposit refund is custody, never settlement: balance intact.
    assert report["customers"][0]["balance_cents"] == 10000


def test_empty_store_unrated(store: Store) -> None:
    insert_customer(store, "ACME")
    report = customer_concentration.customer_concentration_report(store, FEB, MAR)
    assert report["customers"][0]["band"] == "unrated"
    assert report["customers"][0]["dependency_percent"] is None
    assert report["dimensions"]["revenue"]["hhi"] is None
    assert report["scenarios"]["lose_top_1"]["customer_codes"] == []
    assert report["flags"] == []


def test_validation(store: Store) -> None:
    _seed(store)
    report = customer_concentration.customer_concentration_report(
        store, "2026-02-01T01:00:00+01:00", "2026-03-01T01:00:00+01:00"
    )
    assert report["totals"]["net_cents"] == 80000  # offset normalised
    with raises_code(ValidationError, "bad_window"):
        customer_concentration.customer_concentration_report(store, MAR, FEB)
    with raises_code(ValidationError, "bad_time"):
        customer_concentration.customer_concentration_report(store, "2026-02-01T00:00:00.500Z", MAR)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

    naive_effective = datetime(2026, 2, 1, tzinfo=OffsetLess())
    with raises_code(ValidationError, "bad_time"):
        customer_concentration.customer_concentration_report(
            store, naive_effective, datetime(2026, 3, 1, tzinfo=UTC)
        )
    with raises_code(ValidationError, "bad_int"):
        customer_concentration.customer_concentration_report(store, FEB, MAR, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        customer_concentration.customer_concentration_report(store, FEB, MAR, limit=True)
    with pytest.raises(ValidationError):
        customer_concentration.customer_concentration_report(store, FEB, MAR, limit=0)
