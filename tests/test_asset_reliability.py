"""Asset reliability: exact MTBF, MTTR, availability and bands."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

from conftest import insert_category, insert_customer, insert_depot, raises_code
from kitward import asset_reliability
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = "2026-03-01T00:00:00Z"
END = "2026-04-30T00:00:00Z"  # sixty days


def make_asset(
    store: Store,
    code: str,
    *,
    created_at: str = "2026-01-01T00:00:00Z",
    depot_code: str = "NORTH",
    status: str = "available",
) -> int:
    depot = store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_code,))
    depot_id = int(depot["id"]) if depot else insert_depot(store, depot_code)
    category = store.fetch_one("SELECT id FROM categories WHERE code = 'POWER'")
    category_id = int(category["id"]) if category else insert_category(store, "POWER")
    cursor = store.connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, status, created_at) "
        "VALUES (?, ?, ?, ?, 10000, 50000, 900000, ?, ?)",
        (code, f"Asset {code}", category_id, depot_id, status, created_at),
    )
    return int(cursor.lastrowid or 0)


def make_order(
    store: Store,
    asset_id: int,
    starts_at: str,
    ends_at: str,
    *,
    status: str = "done",
    cost_cents: int = 0,
) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, 'repair', ?, ?, ?, ?, ?)",
        (asset_id, starts_at, ends_at, status, cost_cents, starts_at),
    )


def make_inspection(
    store: Store, asset_id: int, result: str, created_at: str, damage_cents: int = 0
) -> None:
    store.connection.execute(
        "INSERT INTO inspections(asset_id, result, damage_cents, created_at) VALUES (?, ?, ?, ?)",
        (asset_id, result, damage_cents, created_at),
    )


def make_hire(store: Store, asset_id: int, checked_out: str, returned: str) -> None:
    customer_id = insert_customer(store, "CUST-1")
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (?, ?, ?, 'fulfilled', ?)",
        (customer_id, checked_out, returned, checked_out),
    )
    reservation_id = int(cursor.lastrowid or 0)
    store.connection.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (?, ?, 10000, 50000)",
        (reservation_id, asset_id),
    )
    store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, ?, ?, ?, 'returned', ?)",
        (reservation_id, checked_out, returned, returned, checked_out),
    )


def entry(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(asset for asset in report["assets"] if asset["asset_code"] == code)


def seed_world(store: Store) -> None:
    gen = make_asset(store, "GEN-1")
    # Three failures: 2 + 1 + 2 repair days, gaps of 10 and 38 days.
    make_order(store, gen, "2026-03-03T00:00:00Z", "2026-03-05T00:00:00Z", cost_cents=10000)
    make_order(store, gen, "2026-03-13T00:00:00Z", "2026-03-14T00:00:00Z", cost_cents=5000)
    make_order(
        store,
        gen,
        "2026-04-20T00:00:00Z",
        "2026-04-22T00:00:00Z",
        status="in_progress",
        cost_cents=15000,
    )
    # Scheduled and cancelled orders are counted, never failures.
    make_order(store, gen, "2026-03-25T00:00:00Z", "2026-03-26T00:00:00Z", status="scheduled")
    make_order(store, gen, "2026-04-01T00:00:00Z", "2026-04-02T00:00:00Z", status="cancelled")
    make_hire(store, gen, "2026-03-06T00:00:00Z", "2026-03-16T00:00:00Z")
    make_inspection(store, gen, "pass", "2026-03-16T00:00:00Z")
    make_inspection(store, gen, "pass", "2026-04-22T00:00:00Z")
    make_inspection(store, gen, "fail", "2026-04-23T00:00:00Z", damage_cents=7000)

    # Registered twenty days into the window: forty exposure days.
    drill = make_asset(store, "DRILL-1", created_at="2026-03-21T00:00:00Z", depot_code="SOUTH")
    make_order(store, drill, "2026-03-25T00:00:00Z", "2026-03-26T00:00:00Z", cost_cents=4000)

    make_asset(store, "SAW-1")
    old = make_asset(store, "OLD-1", status="retired")
    make_order(store, old, "2026-03-10T00:00:00Z", "2026-03-12T00:00:00Z", cost_cents=9999)
    make_asset(store, "FUTURE-1", created_at="2026-05-01T00:00:00Z")


def test_reliability_exact_figures(store: Store) -> None:
    seed_world(store)
    report = asset_reliability.reliability_report(store, START, END)
    assert [asset["asset_code"] for asset in report["assets"]] == ["GEN-1", "DRILL-1", "SAW-1"]

    gen = entry(report, "GEN-1")
    assert gen["rank"] == 1
    assert gen["exposure_days"] == 60.0
    assert gen["repair_seconds"] == 5 * 86_400
    assert gen["uptime_seconds"] == 55 * 86_400
    assert gen["availability_percent"] == 91.67
    assert gen["failure_count"] == 3
    assert gen["scheduled_orders"] == 1
    assert gen["cancelled_orders"] == 1
    assert gen["mtbf_days"] == 18.33
    assert gen["mttr_days"] == 1.67
    assert gen["failure_rate_per_1000_days"] == 50.0
    assert gen["longest_repair_seconds"] == 2 * 86_400
    assert gen["maintenance_cost_cents"] == 30000
    assert gen["cost_per_failure_cents"] == 10000.0
    assert gen["hire_days"] == 10.0
    assert gen["hires_started"] == 1
    assert gen["hires_completed"] == 1
    assert gen["failures_per_100_hire_days"] == 30.0
    assert gen["inspection_pass_rate_percent"] == 66.67
    assert gen["inspection_damage_cents"] == 7000
    assert gen["mean_gap_days"] == 24.0
    assert gen["min_gap_days"] == 10.0
    assert gen["max_gap_days"] == 38.0
    assert gen["repeat_failures_within_30_days"] == 1
    assert gen["failures_first_half"] == 2
    assert gen["failures_second_half"] == 1
    assert gen["trend"] == "improving"
    assert gen["last_failure_at"] == "2026-04-20T00:00:00Z"
    assert gen["days_since_last_failure"] == 10.0
    assert gen["band"] == "watch"
    assert gen["reasons"] == ["repeat_failures"]

    drill = entry(report, "DRILL-1")
    assert drill["partial_window"] is True
    assert drill["exposure_days"] == 40.0
    assert drill["availability_percent"] == 97.5
    assert drill["mtbf_days"] == 39.0
    assert drill["mttr_days"] == 1.0
    assert drill["failure_rate_per_1000_days"] == 25.0
    assert drill["failures_per_100_hire_days"] is None
    assert drill["inspection_pass_rate_percent"] is None
    assert drill["mean_gap_days"] is None
    assert drill["band"] == "good"

    saw = entry(report, "SAW-1")
    assert saw["availability_percent"] == 100.0
    assert saw["failure_count"] == 0
    assert saw["mtbf_days"] is None
    assert saw["mttr_days"] is None
    assert saw["failure_rate_per_1000_days"] == 0.0
    assert saw["trend"] == "no_failures"
    assert saw["last_failure_at"] is None
    assert saw["band"] == "excellent"
    assert saw["reasons"] == ["no_failures"]

    totals = report["totals"]
    assert totals["asset_count"] == 3
    assert totals["excluded_assets"] == 1
    assert totals["excluded_not_in_service"] == 1
    assert totals["exposure_seconds"] == 160 * 86_400
    assert totals["repair_seconds"] == 6 * 86_400
    assert totals["availability_percent"] == 96.25
    assert totals["failure_count"] == 4
    assert totals["mtbf_days"] == 38.5
    assert totals["mttr_days"] == 1.5
    assert totals["maintenance_cost_cents"] == 34000
    assert totals["assets_with_failures"] == 2
    assert totals["assets_without_failures"] == 1
    assert totals["repeat_failure_assets"] == 1
    assert totals["median_mtbf_days"] == 28.67
    assert totals["worst_asset_code"] == "GEN-1"
    assert totals["band_counts"] == {
        "excellent": 1,
        "good": 1,
        "watch": 1,
        "poor": 0,
        "critical": 0,
        "insufficient_data": 0,
    }
    north = next(row for row in report["by_depot"] if row["depot_code"] == "NORTH")
    assert north["asset_count"] == 2
    assert north["exposure_seconds"] == 120 * 86_400
    assert north["availability_percent"] == 95.83
    assert north["failure_count"] == 3
    south = next(row for row in report["by_depot"] if row["depot_code"] == "SOUTH")
    assert south["availability_percent"] == 97.5
    assert report["by_category"][0]["category_code"] == "POWER"
    assert report["by_category"][0]["failure_count"] == 4


def test_limit_caps_list_not_totals(store: Store) -> None:
    seed_world(store)
    report = asset_reliability.reliability_report(store, START, END, limit=1)
    assert [asset["asset_code"] for asset in report["assets"]] == ["GEN-1"]
    assert report["totals"]["asset_count"] == 3
    rows = asset_reliability.reliability_rows(
        asset_reliability.reliability_report(store, START, END)
    )
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["band"] == "watch"
    assert rows[0]["mtbf_days"] == 18.33
    with raises_code(ValidationError, "bad_report"):
        asset_reliability.reliability_rows({"assets": [{"asset_code": "X"}]})


def test_single_asset_and_filters(store: Store) -> None:
    seed_world(store)
    old = asset_reliability.asset_reliability(store, "OLD-1", START, END)
    assert old["status"] == "retired"
    assert old["failure_count"] == 1
    assert old["availability_percent"] == 96.67
    south = asset_reliability.reliability_report(store, START, END, depot_code="SOUTH")
    assert [asset["asset_code"] for asset in south["assets"]] == ["DRILL-1"]
    with raises_code(ValidationError, "bad_time"):
        asset_reliability.asset_reliability(store, "FUTURE-1", START, END)
    with raises_code(NotFoundError, "asset_not_found"):
        asset_reliability.asset_reliability(store, "NOPE-1", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_reliability.reliability_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_reliability.reliability_report(store, START, END, category_code="NOPE")


def test_short_exposure_and_worsening(store: Store) -> None:
    new = make_asset(store, "NEW-1", created_at="2026-04-27T00:00:00Z")
    make_order(store, new, "2026-04-28T00:00:00Z", "2026-04-29T00:00:00Z", cost_cents=100)
    report = asset_reliability.reliability_report(store, START, END)
    fresh = entry(report, "NEW-1")
    assert fresh["exposure_days"] == 3.0
    assert fresh["band"] == "insufficient_data"
    assert "short_exposure" in fresh["reasons"]


def test_offset_text_equivalence_and_read_only(store: Store) -> None:
    seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    plain = asset_reliability.reliability_report(store, START, END)
    offset = asset_reliability.reliability_report(
        store, "2026-03-01T02:00:00+02:00", "2026-04-30T02:00:00+02:00"
    )
    assert offset == plain
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert int(after["n"]) == int(before["n"])


def test_empty_store(store: Store) -> None:
    report = asset_reliability.reliability_report(store, START, END)
    assert report["assets"] == []
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["availability_percent"] is None
    assert report["totals"]["mtbf_days"] is None
    assert report["totals"]["worst_asset_code"] is None


class OffsetLess(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_validation(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_time"):
        asset_reliability.reliability_report(store, "2026-03-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        asset_reliability.reliability_report(store, datetime(2026, 3, 1), END)
    with raises_code(ValidationError, "bad_time"):
        asset_reliability.reliability_report(store, datetime(2026, 3, 1, tzinfo=OffsetLess()), END)
    with raises_code(ValidationError, "bad_time"):
        asset_reliability.reliability_report(
            store, datetime(2026, 3, 1, microsecond=1, tzinfo=UTC), END
        )
    with raises_code(ValidationError, "bad_window"):
        asset_reliability.reliability_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        asset_reliability.reliability_report(store, "2015-01-01T00:00:00Z", END)
    for bad_limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            asset_reliability.reliability_report(store, START, END, limit=bad_limit)  # type: ignore[arg-type]
