"""Kit utilization trend: weekly whole/partial seconds and slopes, exact."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

from conftest import CREATED, raises_code, seed_fleet, set_asset_status, stamp
from kitward import kit_utilization_trend
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

DAY = 86_400
WEEK = 7 * DAY
# Monday 2026-02-02 00:00 UTC; four complete weeks end 2026-03-02.
FIRST = datetime(2026, 2, 2, tzinfo=timezone.utc)
AS_OF = FIRST + timedelta(days=30)  # Wednesday of the following week


def _reservation(
    store: Store,
    reservation_id: int,
    asset_ids: list[int],
    starts: datetime,
    ends: datetime,
    status: str = "confirmed",
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, 1, ?, ?, ?, ?)",
            (reservation_id, stamp(starts), stamp(ends), status, CREATED),
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 50000)",
            [(reservation_id, asset_id) for asset_id in asset_ids],
        )


def _seed_world(store: Store) -> None:
    """KIT-A hired whole 1, 2, 3 then 4 days in successive weeks.

    GEN-1 (1) and DRILL-1 (3) go out together, so KIT-B (GEN-2 +
    DRILL-1) is partial for exactly the drill's days and GEN-2 (2)
    never moves.
    """
    seed_fleet(store, kits=True)
    for index, days in enumerate((1, 2, 3, 4)):
        start = FIRST + timedelta(days=7 * index)
        _reservation(store, index + 1, [1, 3], start, start + timedelta(days=days))


def test_exact_weekly_trend_and_slopes(store: Store) -> None:
    _seed_world(store)
    report = kit_utilization_trend.kit_utilization_trend_report(store, as_of=AS_OF, weeks=4)
    assert report["window_start"] == "2026-02-02T00:00:00Z"
    assert report["window_end"] == "2026-03-02T00:00:00Z"
    assert report["weeks"] == 4
    assert [kit["kit_code"] for kit in report["kits"]] == ["KIT-A", "KIT-B", "KIT-EMPTY"]

    kit_a, kit_b, empty = report["kits"]
    assert kit_a["rank"] == 1
    assert [week["week_start"] for week in kit_a["weeks"]] == [
        "2026-02-02T00:00:00Z",
        "2026-02-09T00:00:00Z",
        "2026-02-16T00:00:00Z",
        "2026-02-23T00:00:00Z",
    ]
    # Component-days 2, 4, 6, 8 of fourteen each week.
    assert [week["component_booked_seconds"] for week in kit_a["weeks"]] == [
        2 * DAY,
        4 * DAY,
        6 * DAY,
        8 * DAY,
    ]
    assert [week["utilization_percent"] for week in kit_a["weeks"]] == [
        14.29,
        28.57,
        42.86,
        57.14,
    ]
    assert [week["delta_percentage_points"] for week in kit_a["weeks"]] == [
        None,
        14.29,
        14.29,
        14.29,
    ]
    assert [week["direction"] for week in kit_a["weeks"]] == [None, "up", "up", "up"]
    # Hired whole, so whole equals any and partial is zero.
    assert [week["whole_kit_seconds"] for week in kit_a["weeks"]] == [
        DAY,
        2 * DAY,
        3 * DAY,
        4 * DAY,
    ]
    assert [week["whole_kit_percent"] for week in kit_a["weeks"]] == [
        14.29,
        28.57,
        42.86,
        57.14,
    ]
    assert all(week["partial_seconds"] == 0 for week in kit_a["weeks"])
    assert [week["idle_seconds"] for week in kit_a["weeks"]] == [
        6 * DAY,
        5 * DAY,
        4 * DAY,
        3 * DAY,
    ]
    for week in kit_a["weeks"]:
        assert week["whole_kit_seconds"] + week["partial_seconds"] + week["idle_seconds"] == WEEK
    assert [week["whole_kit_reservations"] for week in kit_a["weeks"]] == [1, 1, 1, 1]
    assert [week["reservation_lines"] for week in kit_a["weeks"]] == [2, 2, 2, 2]
    assert kit_a["component_booked_seconds"] == 20 * DAY
    assert kit_a["component_capacity_seconds"] == 56 * DAY
    assert kit_a["utilization_percent"] == 35.71
    assert kit_a["whole_kit_seconds"] == 10 * DAY
    assert kit_a["whole_kit_percent"] == 35.71
    assert kit_a["first_week_percent"] == 14.29
    assert kit_a["last_week_percent"] == 57.14
    assert kit_a["change_percentage_points"] == 42.86
    assert kit_a["direction"] == "up"
    assert kit_a["slope_percentage_points_per_week"] == 14.29
    assert kit_a["whole_kit_slope_percentage_points_per_week"] == 14.29
    assert kit_a["trend"] == "improving"
    assert kit_a["peak_week_start"] == "2026-02-23T00:00:00Z"
    assert kit_a["trough_week_start"] == "2026-02-02T00:00:00Z"
    assert kit_a["active_weeks"] == 4
    assert kit_a["idle_weeks"] == 0
    assert kit_a["reasons"] == []

    # The drill counts again in KIT-B, always partial.
    assert kit_b["rank"] == 2
    assert [week["component_booked_seconds"] for week in kit_b["weeks"]] == [
        DAY,
        2 * DAY,
        3 * DAY,
        4 * DAY,
    ]
    assert [week["utilization_percent"] for week in kit_b["weeks"]] == [
        7.14,
        14.29,
        21.43,
        28.57,
    ]
    assert kit_b["whole_kit_seconds"] == 0
    assert kit_b["partial_seconds"] == 10 * DAY
    assert kit_b["utilization_percent"] == 17.86
    assert kit_b["slope_percentage_points_per_week"] == 7.14
    assert kit_b["whole_kit_slope_percentage_points_per_week"] == 0.0
    assert kit_b["trend"] == "improving"
    assert kit_b["whole_kit_reservations"] == 0
    assert kit_b["partial_reservations"] == 4
    assert kit_b["reasons"] == ["never_whole", "mostly_partial"]

    assert empty["rank"] is None
    assert empty["empty"] is True
    assert empty["utilization_percent"] is None
    assert empty["slope_percentage_points_per_week"] is None
    assert empty["trend"] == "insufficient_data"
    assert empty["idle_weeks"] == 4
    assert empty["current_idle_streak_weeks"] == 4
    assert all(week["utilization_percent"] is None for week in empty["weeks"])

    fleet = report["fleet_weeks"]
    assert [week["component_booked_seconds"] for week in fleet] == [
        3 * DAY,
        6 * DAY,
        9 * DAY,
        12 * DAY,
    ]
    assert [week["utilization_percent"] for week in fleet] == [10.71, 21.43, 32.14, 42.86]
    assert [week["active_kits"] for week in fleet] == [2, 2, 2, 2]

    totals = report["totals"]
    assert totals["kit_count"] == 3
    assert totals["empty_kit_count"] == 1
    assert totals["component_slots"] == 4
    assert totals["distinct_component_assets"] == 3
    assert totals["component_booked_seconds"] == 30 * DAY
    assert totals["component_capacity_seconds"] == 112 * DAY
    assert totals["utilization_percent"] == 26.79
    assert totals["whole_kit_seconds"] == 10 * DAY
    assert totals["partial_seconds"] == 10 * DAY
    assert totals["change_percentage_points"] == 32.14
    assert totals["slope_percentage_points_per_week"] == 10.71
    assert totals["improving_kit_count"] == 2
    assert totals["declining_kit_count"] == 0
    assert totals["insufficient_data_kit_count"] == 1
    assert totals["idle_latest_week_kit_count"] == 0


def test_declining_idle_streak_and_clipping(store: Store) -> None:
    seed_fleet(store, kits=True)
    # Straddles the window start: two days land in week one, merged
    # with an overlapping line; then nothing. Drafts hold nothing.
    _reservation(store, 1, [1, 3], FIRST - timedelta(days=2), FIRST + timedelta(days=2))
    _reservation(store, 2, [1], FIRST + timedelta(days=1), FIRST + timedelta(days=3))
    _reservation(store, 3, [1, 3], FIRST + timedelta(days=7), FIRST + timedelta(days=14), "draft")
    _reservation(store, 4, [3], FIRST + timedelta(days=14), FIRST + timedelta(days=15), "cancelled")

    kit_a = kit_utilization_trend.kit_utilization_trend(store, "KIT-A", as_of=AS_OF, weeks=4)
    first, rest = kit_a["weeks"][0], kit_a["weeks"][1:]
    # GEN-1 merged days 0-3, DRILL-1 days 0-2: whole two, partial one.
    assert first["component_booked_seconds"] == 5 * DAY
    assert first["whole_kit_seconds"] == 2 * DAY
    assert first["partial_seconds"] == DAY
    assert first["idle_seconds"] == 4 * DAY
    assert first["reservation_lines"] == 3
    assert first["whole_kit_reservations"] == 1
    assert first["partial_reservations"] == 1
    assert all(week["any_component_seconds"] == 0 for week in rest)
    assert kit_a["first_week_percent"] == 35.71
    assert kit_a["last_week_percent"] == 0.0
    assert kit_a["change_percentage_points"] == -35.71
    assert kit_a["direction"] == "down"
    # Least squares over 35.71, 0, 0, 0 is -75/7 points per week.
    assert kit_a["slope_percentage_points_per_week"] == -10.71
    assert kit_a["trend"] == "declining"
    assert kit_a["active_weeks"] == 1
    assert kit_a["idle_weeks"] == 3
    assert kit_a["longest_idle_streak_weeks"] == 3
    assert kit_a["current_idle_streak_weeks"] == 3
    assert kit_a["reasons"] == ["declining", "idle_latest_week"]


def test_filter_limit_single_and_rows(store: Store) -> None:
    _seed_world(store)
    only_b = kit_utilization_trend.kit_utilization_trend_report(
        store, as_of=AS_OF, weeks=4, kit_code="KIT-B"
    )
    assert [kit["kit_code"] for kit in only_b["kits"]] == ["KIT-B"]
    assert only_b["totals"]["kit_count"] == 1
    assert only_b["totals"]["utilization_percent"] == 17.86

    limited = kit_utilization_trend.kit_utilization_trend_report(
        store, as_of=AS_OF, weeks=4, limit=1
    )
    assert [kit["kit_code"] for kit in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["kit_count"] == 3
    assert limited["totals"]["component_booked_seconds"] == 30 * DAY
    assert len(limited["fleet_weeks"]) == 4

    single = kit_utilization_trend.kit_utilization_trend(store, "KIT-B", as_of=AS_OF, weeks=4)
    assert single["rank"] == 2
    assert single["weeks_count"] == 4
    assert single["slope_percentage_points_per_week"] == 7.14

    report = kit_utilization_trend.kit_utilization_trend_report(store, as_of=AS_OF, weeks=4)
    rows = kit_utilization_trend.kit_utilization_trend_rows(report)
    assert len(rows) == 12
    assert rows[0] == {
        "kit_code": "KIT-A",
        "week_start": "2026-02-02T00:00:00Z",
        "week_end": "2026-02-09T00:00:00Z",
        "component_booked_seconds": 2 * DAY,
        "component_capacity_seconds": 14 * DAY,
        "utilization_percent": 14.29,
        "delta_percentage_points": None,
        "direction": None,
        "whole_kit_seconds": DAY,
        "whole_kit_percent": 14.29,
        "any_component_seconds": DAY,
        "partial_seconds": 0,
        "idle_seconds": 6 * DAY,
        "active_components": 2,
        "reservation_lines": 2,
        "whole_kit_reservations": 1,
        "partial_reservations": 0,
    }
    assert [row["kit_code"] for row in rows] == ["KIT-A"] * 4 + ["KIT-B"] * 4 + ["KIT-EMPTY"] * 4
    with raises_code(ValidationError, "bad_report"):
        kit_utilization_trend.kit_utilization_trend_rows({"kits": [{"kit_code": "KIT-A"}]})
    with raises_code(ValidationError, "bad_report"):
        kit_utilization_trend.kit_utilization_trend_rows({})


def test_single_week_retired_and_offset_equivalence(store: Store) -> None:
    _seed_world(store)
    one = kit_utilization_trend.kit_utilization_trend_report(store, as_of=AS_OF, weeks=1)
    assert one["window_start"] == "2026-02-23T00:00:00Z"
    kit_a = one["kits"][0]
    assert kit_a["kit_code"] == "KIT-A"
    assert kit_a["utilization_percent"] == 57.14
    assert kit_a["slope_percentage_points_per_week"] is None
    assert kit_a["change_percentage_points"] is None
    assert kit_a["trend"] == "insufficient_data"

    set_asset_status(store, "GEN-2", "retired")
    kit_b = kit_utilization_trend.kit_utilization_trend(store, "KIT-B", as_of=AS_OF, weeks=4)
    assert kit_b["has_unrentable_component"] is True
    assert "unrentable_component" in kit_b["reasons"]
    assert kit_b["component_booked_seconds"] == 10 * DAY

    offset = kit_utilization_trend.kit_utilization_trend_report(
        store, as_of="2026-03-04T02:00:00+02:00", weeks=4
    )
    plain = kit_utilization_trend.kit_utilization_trend_report(
        store, as_of="2026-03-04T00:00:00Z", weeks=4
    )
    assert offset["window_start"] == plain["window_start"] == "2026-02-02T00:00:00Z"
    assert offset["totals"] == plain["totals"]


def test_empty_store_and_read_only(store: Store) -> None:
    report = kit_utilization_trend.kit_utilization_trend_report(store, as_of=AS_OF, weeks=4)
    assert report["kits"] == []
    assert report["totals"]["kit_count"] == 0
    assert report["totals"]["utilization_percent"] is None
    assert report["totals"]["slope_percentage_points_per_week"] is None
    assert all(week["utilization_percent"] is None for week in report["fleet_weeks"])

    _seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    kit_utilization_trend.kit_utilization_trend_report(store, as_of=AS_OF, weeks=4)
    kit_utilization_trend.kit_utilization_trend(store, "KIT-A", as_of=AS_OF, weeks=4)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after


class _Offsetless(tzinfo):
    """A tzinfo whose offset is unknown: naive in effect."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None


def test_validation_matrix(store: Store) -> None:
    seed_fleet(store, kits=True)
    with raises_code(ValidationError, "bad_time"):
        kit_utilization_trend.kit_utilization_trend_report(store, as_of=datetime(2026, 3, 4))
    with raises_code(ValidationError, "bad_time"):
        kit_utilization_trend.kit_utilization_trend_report(
            store, as_of=datetime(2026, 3, 4, tzinfo=_Offsetless())
        )
    with raises_code(ValidationError, "bad_time"):
        kit_utilization_trend.kit_utilization_trend_report(store, as_of="2026-03-04T00:00:00.500Z")
    for bad_weeks in (0, 53, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            kit_utilization_trend.kit_utilization_trend_report(store, as_of=AS_OF, weeks=bad_weeks)
    for bad_limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            kit_utilization_trend.kit_utilization_trend_report(store, as_of=AS_OF, limit=bad_limit)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_utilization_trend.kit_utilization_trend_report(store, as_of=AS_OF, kit_code="KIT-Z")
    with raises_code(NotFoundError, "kit_not_found"):
        kit_utilization_trend.kit_utilization_trend(store, "KIT-Z", as_of=AS_OF)
    with raises_code(ValidationError, "bad_code"):
        kit_utilization_trend.kit_utilization_trend(store, "not a kit!", as_of=AS_OF)
