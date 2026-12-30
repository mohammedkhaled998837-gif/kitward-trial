"""Maintenance effectiveness: exact planned share, fix and repeat rates."""

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import audit_count, insert_asset, insert_category, insert_depot, raises_code
from kitward.errors import NotFoundError, ValidationError
from kitward.maintenance_effectiveness import (
    asset_maintenance_effectiveness,
    maintenance_effectiveness_report,
    maintenance_effectiveness_rows,
)
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-04-01T00:00:00Z"  # 90 days


def _order(
    store: Store, asset_id: int, kind: str, starts: str, ends: str, status: str, cost: int
) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, '2025-12-01T00:00:00Z')",
        (asset_id, kind, starts, ends, status, cost),
    )


def _plan(store: Store, asset_id: int, name: str, *, active: int = 1) -> None:
    store.connection.execute(
        "INSERT INTO service_plans(asset_id, name, interval_days, last_done_at, active, "
        "created_at) VALUES (?, ?, 90, '2025-12-01T00:00:00Z', ?, '2025-12-01T00:00:00Z')",
        (asset_id, name, active),
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", south, power)
    future = insert_asset(store, "FUTURE-1", north, power)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-04-15T00:00:00Z' WHERE id = ?", (future,)
    )
    _plan(store, gen, "annual service")
    _plan(store, saw, "blade check", active=0)
    # GEN-1: two services, each followed by a breakdown inside 30 days;
    # the breakdowns themselves hold, the last order is unjudged.
    _order(
        store, gen, "Annual Service", "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z", "done", 10_000
    )
    _order(
        store, gen, "hydraulic leak", "2026-01-10T00:00:00Z", "2026-01-12T00:00:00Z", "done", 30_000
    )
    _order(
        store, gen, "annual service", "2026-02-01T00:00:00Z", "2026-02-02T00:00:00Z", "done", 10_000
    )
    _order(
        store, gen, "starter motor", "2026-02-20T00:00:00Z", "2026-02-21T00:00:00Z", "done", 20_000
    )
    _order(store, gen, "belt wear", "2026-03-25T00:00:00Z", "2026-03-26T00:00:00Z", "done", 5_000)
    # SAW-1: one planned check (inactive plan still classifies), no
    # breakdown after it; open and cancelled work beside the cohort.
    _order(store, saw, "blade check", "2026-01-05T00:00:00Z", "2026-01-06T00:00:00Z", "done", 4_000)
    _order(
        store,
        saw,
        "blade check",
        "2026-03-10T00:00:00Z",
        "2026-03-11T00:00:00Z",
        "scheduled",
        4_000,
    )
    _order(
        store,
        saw,
        "motor fault",
        "2026-02-10T00:00:00Z",
        "2026-02-11T00:00:00Z",
        "cancelled",
        9_000,
    )


def _by_code(report: dict) -> dict:
    return {entry["asset_code"]: entry for entry in report["assets"]}


def test_exact_effectiveness_ranking_and_bands(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = maintenance_effectiveness_report(store, START, END)
    assert audit_count(store) == before  # read-only
    assert report["asset_count"] == 3
    assert report["excluded_not_in_service"] == 1
    assert report["repeat_window_days"] == 30
    assert [e["asset_code"] for e in report["assets"]] == ["GEN-1", "SAW-1", "IDLE-1"]
    assert report["by_band"] == {
        "excellent": 1,
        "effective": 0,
        "mixed": 1,
        "ineffective": 0,
        "unrated": 1,
    }

    gen = _by_code(report)["GEN-1"]
    assert gen["rank"] == 1
    assert (gen["orders"], gen["preventive_orders"], gen["corrective_orders"]) == (5, 2, 3)
    assert gen["planned_share_percent"] == 40.0
    assert gen["cost_cents"] == 75_000
    assert gen["preventive_cost_cents"] == 20_000
    assert gen["planned_cost_share_percent"] == 26.67
    assert gen["downtime_days"] == 6.0
    assert gen["planned_downtime_share_percent"] == 33.33
    assert gen["mean_downtime_hours_per_order"] == 28.8
    assert gen["cost_per_downtime_hour_cents"] == 520.83
    assert (gen["judged_orders"], gen["first_time_fix_orders"], gen["unjudged_orders"]) == (4, 2, 1)
    assert gen["first_time_fix_percent"] == 50.0
    assert gen["repeat_orders"] == 2
    assert gen["repeat_rate_percent"] == 66.67
    assert gen["mean_days_to_repeat"] == 12.5  # gaps of 7 and 18 days
    assert gen["availability_percent"] == 93.33  # 84 of 90 days
    assert gen["effectiveness_score"] == 52.33
    assert gen["band"] == "mixed"
    assert gen["flags"] == ["corrective_dominant", "repeat_failures", "low_first_time_fix"]
    points = {c["name"]: c["points"] for c in gen["components"]}
    assert points == {
        "planned_share": 12.0,
        "first_time_fix": 15.0,
        "no_repeat_failures": 6.67,
        "availability": 18.67,
    }

    saw = _by_code(report)["SAW-1"]
    assert saw["planned_share_percent"] == 100.0
    assert saw["first_time_fix_percent"] == 100.0
    assert saw["repeat_rate_percent"] is None  # nothing corrective
    assert (saw["open_orders"], saw["cancelled_orders"]) == (1, 1)
    assert saw["effectiveness_score"] == 99.78
    assert saw["band"] == "excellent"
    assert saw["flags"] == []

    idle = _by_code(report)["IDLE-1"]
    assert idle["orders"] == 0
    assert idle["effectiveness_score"] is None
    assert idle["band"] == "unrated"
    assert idle["availability_percent"] == 100.0


def test_totals_rollups_kinds_and_months_reconcile(store: Store) -> None:
    _seed(store)
    report = maintenance_effectiveness_report(store, START, END)
    totals = report["totals"]
    assert totals["asset_count"] == 3
    assert (totals["orders"], totals["preventive_orders"], totals["corrective_orders"]) == (6, 3, 3)
    assert totals["planned_share_percent"] == 50.0
    assert totals["cost_cents"] == 79_000
    assert (totals["judged_orders"], totals["first_time_fix_orders"]) == (5, 3)
    assert totals["first_time_fix_percent"] == 60.0
    assert totals["repeat_rate_percent"] == 66.67
    assert totals["availability_percent"] == 97.41  # 263 of 270 asset-days
    assert totals["effectiveness_score"] == 59.15
    assert totals["flagged_count"] == 1

    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["orders"] == 5
    assert depots["SOUTH"]["orders"] == 1
    assert depots["SOUTH"]["asset_count"] == 2
    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["POWER"]["cost_cents"] == 75_000
    assert categories["TOOL"]["cost_cents"] == 4_000
    for rollup in (report["by_depot"], report["by_category"]):
        assert sum(row["orders"] for row in rollup) == totals["orders"]
        assert sum(row["cost_cents"] for row in rollup) == totals["cost_cents"]
        assert sum(row["repeat_orders"] for row in rollup) == totals["repeat_orders"]

    kinds = {row["kind"].casefold(): row for row in report["by_kind"]}
    assert kinds["annual service"]["orders"] == 2
    assert kinds["annual service"]["preventive"] is True
    assert kinds["annual service"]["first_time_fix_percent"] == 0.0
    assert kinds["hydraulic leak"]["repeat_orders"] == 1
    assert sum(row["orders"] for row in report["by_kind"]) == 6

    months = {row["month"]: row for row in report["by_month"]}
    assert list(months) == ["2026-01", "2026-02", "2026-03"]
    assert (
        months["2026-01"]["orders"],
        months["2026-02"]["orders"],
        months["2026-03"]["orders"],
    ) == (3, 2, 1)
    assert months["2026-03"]["unjudged_orders"] == 1


def test_filters_limit_single_and_rows(store: Store) -> None:
    _seed(store)
    north = maintenance_effectiveness_report(store, START, END, depot_code="NORTH")
    assert [e["asset_code"] for e in north["assets"]] == ["GEN-1"]
    assert north["totals"]["orders"] == 5
    limited = maintenance_effectiveness_report(store, START, END, limit=1)
    assert [e["asset_code"] for e in limited["assets"]] == ["GEN-1"]
    assert limited["truncated"] is True
    assert limited["totals"]["orders"] == 6  # limit caps the list only

    single = asset_maintenance_effectiveness(store, "SAW-1", START, END)
    assert single["rank"] == 2
    assert single["effectiveness_score"] == 99.78
    with raises_code(NotFoundError, "asset_not_found"):
        asset_maintenance_effectiveness(store, "NOPE-1", START, END)
    with raises_code(ValidationError, "bad_time"):
        asset_maintenance_effectiveness(store, "FUTURE-1", START, END)

    rows = maintenance_effectiveness_rows(limited)
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["effectiveness_score"] == 52.33
    with raises_code(ValidationError, "bad_report"):
        maintenance_effectiveness_rows({"assets": "nope"})
    with raises_code(NotFoundError, "depot_not_found"):
        maintenance_effectiveness_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        maintenance_effectiveness_report(store, START, END, category_code="NOPE")


def test_repeat_boundary_and_censoring(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    _plan(store, asset, "service")
    # Service ends Jan 31; breakdown starts exactly 30 days later:
    # boundary included, so not a first-time fix and a repeat.
    _order(store, asset, "service", "2026-01-30T00:00:00Z", "2026-01-31T00:00:00Z", "done", 1_000)
    _order(store, asset, "fault", "2026-03-02T00:00:00Z", "2026-03-03T00:00:00Z", "done", 2_000)
    report = maintenance_effectiveness_report(store, START, END)
    entry = report["assets"][0]
    assert entry["first_time_fix_percent"] == 0.0  # judged: Mar 2 + 30d > Apr 1? no, service judged
    assert entry["judged_orders"] == 1
    assert entry["unjudged_orders"] == 1
    assert entry["repeat_orders"] == 1
    assert entry["mean_days_to_repeat"] == 30.0
    # A tighter repeat window clears both judgements.
    tight = maintenance_effectiveness_report(store, START, END, repeat_window_days=29)
    assert tight["assets"][0]["first_time_fix_percent"] == 100.0
    assert tight["assets"][0]["repeat_orders"] == 0


def test_unjudged_score_renormalises(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    _plan(store, asset, "service")
    _order(store, asset, "service", "2026-03-20T00:00:00Z", "2026-03-21T00:00:00Z", "done", 1_000)
    entry = maintenance_effectiveness_report(store, START, END)["assets"][0]
    assert entry["judged_orders"] == 0
    assert entry["first_time_fix_percent"] is None
    # (30 planned + 20 no-repeat + 20*89/90 availability) / 70 * 100
    assert entry["effectiveness_score"] == 99.68
    assert entry["flags"] == ["mostly_unjudged"]


def test_empty_store_and_validation(store: Store) -> None:
    report = maintenance_effectiveness_report(store, START, END)
    assert report["assets"] == []
    assert report["totals"]["effectiveness_score"] is None
    assert [row["month"] for row in report["by_month"]] == ["2026-01", "2026-02", "2026-03"]

    with raises_code(ValidationError, "bad_window"):
        maintenance_effectiveness_report(store, END, START)
    with raises_code(ValidationError, "bad_time"):
        maintenance_effectiveness_report(store, "2026-01-01T00:00:00.5Z", END)
    with raises_code(ValidationError, "bad_time"):
        maintenance_effectiveness_report(store, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_int"):
        maintenance_effectiveness_report(store, START, END, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        maintenance_effectiveness_report(store, START, END, repeat_window_days=0)
    with raises_code(ValidationError, "bad_int"):
        maintenance_effectiveness_report(store, START, END, repeat_window_days=True)


class _OffsetLess(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_offset_equivalence_and_offset_less_refused(store: Store) -> None:
    _seed(store)
    plus_two = timezone(timedelta(hours=2))
    shifted = maintenance_effectiveness_report(
        store,
        datetime(2026, 1, 1, 2, tzinfo=plus_two),
        datetime(2026, 4, 1, 2, tzinfo=plus_two),
    )
    assert shifted["totals"]["orders"] == 6
    assert shifted["starts_at"] == START
    with raises_code(ValidationError, "bad_time"):
        maintenance_effectiveness_report(store, datetime(2026, 1, 1, tzinfo=_OffsetLess()), END)


@pytest.mark.parametrize("repeat_days", [1, 365])
def test_repeat_window_bounds(store: Store, repeat_days: int) -> None:
    _seed(store)
    report = maintenance_effectiveness_report(store, START, END, repeat_window_days=repeat_days)
    assert report["repeat_window_days"] == repeat_days
