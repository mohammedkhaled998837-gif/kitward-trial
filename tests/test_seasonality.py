"""Seasonality index by month and weekday, exact to the second/cent."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_reservation,
    insert_returned_rental,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.seasonality import seasonality_report, seasonality_rows
from kitward.store import Store

UTC = timezone.utc
DAY = 86400
START = "2026-01-01T00:00:00Z"
END = "2026-04-01T00:00:00Z"


def seed_world(store: Store) -> dict[str, int]:
    """Jan-Mar 2026: 10 booked days in Jan, 20 in Feb, 30 in Mar."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    # January: GEN-1 Mon 5 Jan to Thu 15 Jan, ten days.
    insert_reservation(
        store,
        customer,
        [(gen1, 10000)],
        starts_at="2026-01-05T00:00:00Z",
        ends_at="2026-01-15T00:00:00Z",
        quoted_cents=100000,
    )
    # February: GEN-1 Sun 1 Feb to Sat 21 Feb, twenty days, returned.
    insert_returned_rental(
        store,
        2,
        customer,
        [gen1],
        checked_out_at="2026-02-01T00:00:00Z",
        due_at="2026-02-21T00:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 2, "rental", 280000, "2026-02-10T00:00:00Z")
    insert_charge(store, 2, "damage", -10000, "2026-02-20T00:00:00Z")
    # March: GEN-2 Sun 1 Mar to Tue 31 Mar, thirty days, returned.
    insert_returned_rental(
        store,
        3,
        customer,
        [gen2],
        checked_out_at="2026-03-01T00:00:00Z",
        due_at="2026-03-31T00:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 3, "rental", 310000, "2026-03-15T00:00:00Z")
    # Draft and cancelled bookings never count as demand.
    insert_reservation(
        store,
        customer,
        [(saw, 2500)],
        starts_at="2026-01-05T00:00:00Z",
        ends_at="2026-01-25T00:00:00Z",
        status="draft",
        quoted_cents=50000,
    )
    insert_reservation(
        store,
        customer,
        [(saw, 2500)],
        starts_at="2026-02-01T00:00:00Z",
        ends_at="2026-02-21T00:00:00Z",
        status="cancelled",
        quoted_cents=50000,
    )
    return {"gen1": gen1, "gen2": gen2, "saw": saw, "customer": customer}


def by_name(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["name"]): row for row in rows}


def test_month_indices_exact(store: Store) -> None:
    seed_world(store)
    report = seasonality_report(store, START, END)
    assert report["window_seconds"] == 90 * DAY
    assert report["totals"] == {
        "booked_seconds": 60 * DAY,
        "revenue_cents": 580000,
        "booked_seconds_per_day": 57600.0,
        "revenue_cents_per_day": 6444.44,
    }
    months = by_name(report["months"])
    assert len(report["months"]) == 12
    january = months["January"]
    assert january["month"] == 1
    assert january["exposure_seconds"] == 31 * DAY
    assert january["exposure_days"] == 31.0
    assert january["booked_seconds"] == 10 * DAY
    assert january["booked_share_percent"] == 16.67
    # (10/31) / (60/90) * 100
    assert january["booked_index"] == 48.39
    assert january["revenue_cents"] == 0
    assert january["revenue_index"] == 0.0
    february = months["February"]
    assert february["exposure_days"] == 28.0
    assert february["booked_seconds"] == 20 * DAY
    assert february["booked_index"] == 107.14
    assert february["revenue_cents"] == 270000
    assert february["revenue_share_percent"] == 46.55
    assert february["revenue_index"] == 149.63
    march = months["March"]
    assert march["booked_seconds"] == 30 * DAY
    assert march["booked_index"] == 145.16
    assert march["revenue_cents"] == 310000
    assert march["revenue_index"] == 155.17
    # Untouched months are exposed as such, never as zero demand.
    december = months["December"]
    assert december["exposure_seconds"] == 0
    assert december["booked_seconds"] == 0
    assert december["booked_index"] is None
    assert december["revenue_index"] is None
    assert report["peak_month"] == "March"
    assert report["trough_month"] == "January"
    # Both views reconcile to the same totals.
    assert sum(row["booked_seconds"] for row in report["months"]) == 60 * DAY
    assert sum(row["revenue_cents"] for row in report["months"]) == 580000
    assert sum(row["exposure_seconds"] for row in report["months"]) == 90 * DAY


def test_weekday_indices_exact(store: Store) -> None:
    seed_world(store)
    report = seasonality_report(store, START, END)
    weekdays = by_name(report["weekdays"])
    assert [row["name"] for row in report["weekdays"]] == [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]
    expected_days = {
        "Monday": (13, 10),
        "Tuesday": (13, 9),
        "Wednesday": (12, 9),
        "Thursday": (13, 8),
        "Friday": (13, 8),
        "Saturday": (13, 7),
        "Sunday": (13, 9),
    }
    for name, (exposure, booked) in expected_days.items():
        assert weekdays[name]["exposure_seconds"] == exposure * DAY, name
        assert weekdays[name]["booked_seconds"] == booked * DAY, name
    assert weekdays["Monday"]["weekday"] == 0
    assert weekdays["Monday"]["booked_index"] == 115.38
    assert weekdays["Tuesday"]["booked_index"] == 103.85
    assert weekdays["Wednesday"]["booked_index"] == 112.5
    assert weekdays["Thursday"]["booked_index"] == 92.31
    assert weekdays["Saturday"]["booked_index"] == 80.77
    assert weekdays["Sunday"]["booked_index"] == 103.85
    # Charges fell on Tue 10 Feb, Fri 20 Feb and Sun 15 Mar.
    assert weekdays["Tuesday"]["revenue_cents"] == 280000
    assert weekdays["Friday"]["revenue_cents"] == -10000
    assert weekdays["Sunday"]["revenue_cents"] == 310000
    assert weekdays["Monday"]["revenue_cents"] == 0
    assert report["peak_weekday"] == "Monday"
    assert report["trough_weekday"] == "Saturday"
    assert sum(row["booked_seconds"] for row in report["weekdays"]) == 60 * DAY
    assert sum(row["revenue_cents"] for row in report["weekdays"]) == 580000
    assert sum(row["exposure_seconds"] for row in report["weekdays"]) == 90 * DAY


def test_filters_and_charge_splitting(store: Store) -> None:
    ids = seed_world(store)
    power = seasonality_report(store, START, END, category_code="POWER")
    assert power["totals"]["booked_seconds"] == 60 * DAY
    assert power["totals"]["revenue_cents"] == 580000
    lift = seasonality_report(store, START, END, category_code="LIFT")
    assert lift["totals"] == {
        "booked_seconds": 0,
        "revenue_cents": 0,
        "booked_seconds_per_day": 0.0,
        "revenue_cents_per_day": 0.0,
    }
    assert all(row["booked_index"] is None for row in lift["months"])
    assert lift["peak_month"] is None
    assert lift["trough_weekday"] is None
    south = seasonality_report(store, START, END, depot_code="SOUTH")
    assert south["totals"]["booked_seconds"] == 0
    # A cross-category rental splits its charge; the remainder cent
    # lands on the first line by depot code (NORTH before SOUTH).
    insert_returned_rental(
        store,
        9,
        ids["customer"],
        [ids["gen1"], ids["saw"]],
        checked_out_at="2026-03-10T00:00:00Z",
        due_at="2026-03-12T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 9, "rental", 10001, "2026-03-11T00:00:00Z")
    insert_charge(store, 9, "damage", -1001, "2026-03-11T12:00:00Z")
    power = seasonality_report(store, START, END, category_code="POWER")
    lift = seasonality_report(store, START, END, category_code="LIFT")
    whole = seasonality_report(store, START, END)
    # POWER share 5001 - 501, LIFT share 5000 - 500.
    assert power["totals"]["revenue_cents"] == 580000 + 4500
    assert lift["totals"]["revenue_cents"] == 4500
    assert whole["totals"]["revenue_cents"] == 580000 + 9000
    assert (
        power["totals"]["revenue_cents"] + lift["totals"]["revenue_cents"]
        == whole["totals"]["revenue_cents"]
    )


def test_clipping_overlap_and_partial_days(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    # Straddles the window start and the January/February boundary.
    insert_reservation(
        store,
        customer,
        [(gen1, 10000)],
        starts_at="2026-01-30T12:00:00Z",
        ends_at="2026-02-02T12:00:00Z",
        quoted_cents=30000,
    )
    # Overlapping line on the same asset merges, never double counts.
    insert_reservation(
        store,
        customer,
        [(gen1, 10000)],
        starts_at="2026-02-01T00:00:00Z",
        ends_at="2026-02-03T00:00:00Z",
        quoted_cents=20000,
    )
    report = seasonality_report(store, "2026-01-31T00:00:00Z", "2026-02-03T00:00:00Z")
    months = by_name(report["months"])
    # Clipped: 31 Jan full day, then 1-2 Feb merged to two full days.
    assert months["January"]["booked_seconds"] == DAY
    assert months["February"]["booked_seconds"] == 2 * DAY
    assert report["totals"]["booked_seconds"] == 3 * DAY
    assert months["January"]["exposure_seconds"] == DAY
    assert months["February"]["exposure_seconds"] == 2 * DAY
    # Every exposed day fully booked: index exactly average.
    assert months["January"]["booked_index"] == 100.0
    assert months["February"]["booked_index"] == 100.0
    weekdays = by_name(report["weekdays"])
    # 31 Jan 2026 is a Saturday, 1 Feb Sunday, 2 Feb Monday.
    assert weekdays["Saturday"]["booked_seconds"] == DAY
    assert weekdays["Sunday"]["booked_seconds"] == DAY
    assert weekdays["Monday"]["booked_seconds"] == DAY
    assert weekdays["Tuesday"]["exposure_seconds"] == 0
    assert weekdays["Tuesday"]["booked_index"] is None


def test_offset_equivalence_and_read_only(store: Store) -> None:
    seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    plain = seasonality_report(store, START, END)
    equivalent = seasonality_report(store, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00")
    assert equivalent == plain
    as_datetimes = seasonality_report(
        store,
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 4, 1, tzinfo=UTC),
    )
    assert as_datetimes == plain
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


def test_empty_store_and_rows(store: Store) -> None:
    report = seasonality_report(store, START, END)
    assert report["totals"]["booked_seconds"] == 0
    assert report["peak_month"] is None
    assert all(row["booked_index"] is None for row in report["weekdays"])
    rows = seasonality_rows(report)
    assert len(rows) == 19
    assert rows[0]["dimension"] == "month"
    assert rows[0]["bucket"] == 1
    assert rows[0]["name"] == "January"
    assert rows[12]["dimension"] == "weekday"
    assert rows[12]["bucket"] == 0
    assert rows[12]["name"] == "Monday"
    assert rows[18]["name"] == "Sunday"
    seed_world(store)
    rows = seasonality_rows(seasonality_report(store, START, END))
    march = next(row for row in rows if row["name"] == "March")
    assert march["booked_index"] == 145.16
    assert march["revenue_cents"] == 310000
    with raises_code(ValidationError, "bad_report"):
        seasonality_rows({"months": []})
    with raises_code(ValidationError, "bad_report"):
        seasonality_rows({})


@pytest.mark.parametrize(
    ("starts", "ends", "code"),
    [
        (END, START, "bad_window"),
        (START, START, "bad_window"),
        ("2026-01-01T00:00:00.500Z", END, "bad_time"),
        ("2026-01-01T00:00:00", END, "bad_time"),
        (START, "not-a-time", "bad_time"),
        ("2026-01-01T00:00:00Z", "2037-01-01T00:00:00Z", "bad_window"),
    ],
)
def test_validation_matrix(store: Store, starts: str, ends: str, code: str) -> None:
    with raises_code(ValidationError, code):
        seasonality_report(store, starts, ends)
    with raises_code(ValidationError, "bad_time"):
        seasonality_report(store, datetime(2026, 1, 1), END)
    with raises_code(NotFoundError, "category_not_found"):
        seasonality_report(store, START, END, category_code="NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        seasonality_report(store, START, END, depot_code="NOPE")
