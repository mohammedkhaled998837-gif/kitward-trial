"""Kit utilization: whole-kit versus partial seconds, exact."""

from __future__ import annotations

from datetime import datetime, timedelta

from conftest import CREATED, START, raises_code, seed_fleet, set_asset_status, stamp
from kitward import kit_utilization
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

DAY = 86_400
END = START + timedelta(days=10)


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
    """Ten days from START: KIT-A whole, then broken up; KIT-B partial.

    GEN-1 (1) booked days 0-5, DRILL-1 (3) days 0-2 and 4-6,
    GEN-2 (2) never. Reservation 1 hires KIT-A whole.
    """
    seed_fleet(store, kits=True)
    _reservation(store, 1, [1, 3], START, START + timedelta(days=2))
    _reservation(store, 2, [1], START + timedelta(days=2), START + timedelta(days=5))
    _reservation(store, 3, [3], START + timedelta(days=4), START + timedelta(days=6))


def test_exact_whole_partial_and_idle(store: Store) -> None:
    _seed_world(store)
    report = kit_utilization.kit_utilization_report(store, START, END)
    assert report["starts_at"] == "2026-02-02T09:00:00Z"
    assert report["ends_at"] == "2026-02-12T09:00:00Z"
    assert report["window_seconds"] == 10 * DAY
    assert [kit["kit_code"] for kit in report["kits"]] == ["KIT-A", "KIT-B", "KIT-EMPTY"]

    kit_a, kit_b, empty = report["kits"]
    assert kit_a["rank"] == 1
    assert kit_a["component_count"] == 2
    # GEN-1 five days, DRILL-1 four: nine of twenty component-days.
    assert kit_a["component_booked_seconds"] == 9 * DAY
    assert kit_a["component_capacity_seconds"] == 20 * DAY
    assert kit_a["utilization_percent"] == 45.0
    # Together days 0-2 and 4-5; someone booked days 0-6.
    assert kit_a["whole_kit_seconds"] == 3 * DAY
    assert kit_a["whole_kit_percent"] == 30.0
    assert kit_a["any_component_seconds"] == 6 * DAY
    assert kit_a["any_component_percent"] == 60.0
    assert kit_a["partial_seconds"] == 3 * DAY
    assert kit_a["partial_percent"] == 30.0
    assert kit_a["idle_seconds"] == 4 * DAY
    assert kit_a["idle_percent"] == 40.0
    assert (
        kit_a["whole_kit_seconds"] + kit_a["partial_seconds"] + kit_a["idle_seconds"]
        == report["window_seconds"]
    )
    assert kit_a["peak_concurrent_components"] == 2
    assert kit_a["whole_kit_reservations"] == 1
    assert kit_a["partial_reservations"] == 2
    assert kit_a["least_booked_components"] == ["DRILL-1"]
    assert kit_a["most_booked_components"] == ["GEN-1"]
    assert kit_a["has_unrentable_component"] is False
    components = {row["asset_code"]: row for row in kit_a["components"]}
    assert components["GEN-1"]["booked_seconds"] == 5 * DAY
    assert components["GEN-1"]["utilization_percent"] == 50.0
    assert components["GEN-1"]["reservation_lines"] == 2
    assert components["GEN-1"]["last_booked_end"] == "2026-02-07T09:00:00Z"
    assert components["DRILL-1"]["booked_seconds"] == 4 * DAY
    assert components["DRILL-1"]["utilization_percent"] == 40.0
    assert components["DRILL-1"]["depot_code"] == "SOUTH"

    # DRILL-1 counts again in KIT-B; GEN-2 never went out.
    assert kit_b["rank"] == 2
    assert kit_b["component_booked_seconds"] == 4 * DAY
    assert kit_b["utilization_percent"] == 20.0
    assert kit_b["whole_kit_seconds"] == 0
    assert kit_b["whole_kit_percent"] == 0.0
    assert kit_b["any_component_seconds"] == 4 * DAY
    assert kit_b["partial_percent"] == 40.0
    assert kit_b["idle_seconds"] == 6 * DAY
    assert kit_b["peak_concurrent_components"] == 1
    assert kit_b["whole_kit_reservations"] == 0
    assert kit_b["partial_reservations"] == 2
    assert kit_b["least_booked_components"] == ["GEN-2"]
    assert kit_b["most_booked_components"] == ["DRILL-1"]

    assert empty["rank"] is None
    assert empty["empty"] is True
    assert empty["utilization_percent"] is None
    assert empty["whole_kit_percent"] is None
    assert empty["component_booked_seconds"] == 0
    assert empty["idle_seconds"] == 10 * DAY

    totals = report["totals"]
    assert totals["kit_count"] == 3
    assert totals["empty_kit_count"] == 1
    assert totals["component_slots"] == 4
    assert totals["distinct_component_assets"] == 3
    assert totals["component_booked_seconds"] == 13 * DAY
    assert totals["component_capacity_seconds"] == 40 * DAY
    assert totals["utilization_percent"] == 32.5
    assert totals["whole_kit_seconds"] == 3 * DAY
    assert totals["any_component_seconds"] == 10 * DAY
    assert totals["partial_seconds"] == 7 * DAY
    assert totals["whole_kit_reservations"] == 1
    assert totals["partial_reservations"] == 4
    assert totals["idle_kit_count"] == 0
    assert totals["fully_booked_kit_count"] == 0


def test_clipping_merging_and_unheld_statuses(store: Store) -> None:
    seed_fleet(store, kits=True)
    # Straddles the start, then overlaps itself: merged days 0-2.
    _reservation(store, 1, [1], START - timedelta(days=2), START + timedelta(days=1))
    _reservation(store, 2, [1], START + timedelta(hours=12), START + timedelta(days=2))
    # Drafts and cancellations hold nothing; touching the end is out.
    _reservation(store, 3, [1], START + timedelta(days=2), START + timedelta(days=5), "draft")
    _reservation(store, 4, [3], START + timedelta(days=5), START + timedelta(days=6), "cancelled")
    _reservation(store, 5, [1], END, END + timedelta(days=1))
    # Fulfilled straddling the end clips to one day.
    _reservation(store, 6, [3], START + timedelta(days=9), START + timedelta(days=12), "fulfilled")

    kit_a = kit_utilization.kit_utilization(store, "KIT-A", START, END)
    components = {row["asset_code"]: row for row in kit_a["components"]}
    assert components["GEN-1"]["booked_seconds"] == 2 * DAY
    assert components["GEN-1"]["reservation_lines"] == 2
    assert components["DRILL-1"]["booked_seconds"] == DAY
    assert kit_a["utilization_percent"] == 15.0
    assert kit_a["whole_kit_seconds"] == 0
    assert kit_a["any_component_seconds"] == 3 * DAY
    assert kit_a["partial_percent"] == 30.0
    assert kit_a["idle_seconds"] == 7 * DAY
    assert kit_a["peak_concurrent_components"] == 1
    assert kit_a["whole_kit_reservations"] == 0
    assert kit_a["partial_reservations"] == 3


def test_filter_limit_and_single_keep_rank(store: Store) -> None:
    _seed_world(store)
    only_b = kit_utilization.kit_utilization_report(store, START, END, kit_code="KIT-B")
    assert [kit["kit_code"] for kit in only_b["kits"]] == ["KIT-B"]
    assert only_b["totals"]["kit_count"] == 1
    assert only_b["totals"]["utilization_percent"] == 20.0

    limited = kit_utilization.kit_utilization_report(store, START, END, limit=1)
    assert [kit["kit_code"] for kit in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["kit_count"] == 3
    assert limited["totals"]["component_booked_seconds"] == 13 * DAY

    single = kit_utilization.kit_utilization(store, "KIT-B", START, END)
    assert single["rank"] == 2
    assert single["window_seconds"] == 10 * DAY
    assert single["utilization_percent"] == 20.0


def test_retired_component_flagged_history_counts(store: Store) -> None:
    seed_fleet(store, kits=True)
    _reservation(store, 1, [2, 3], START, START + timedelta(days=1))
    set_asset_status(store, "GEN-2", "retired")
    kit_b = kit_utilization.kit_utilization(store, "KIT-B", START, END)
    assert kit_b["has_unrentable_component"] is True
    assert kit_b["whole_kit_seconds"] == DAY
    assert kit_b["whole_kit_percent"] == 10.0
    assert kit_b["whole_kit_reservations"] == 1
    statuses = {row["asset_code"]: row["status"] for row in kit_b["components"]}
    assert statuses == {"DRILL-1": "available", "GEN-2": "retired"}


def test_rows_flatten_and_foreign_refused(store: Store) -> None:
    _seed_world(store)
    report = kit_utilization.kit_utilization_report(store, START, END)
    rows = kit_utilization.kit_utilization_rows(report)
    assert rows[0] == {
        "kit_code": "KIT-A",
        "kit_name": "Generator and drill",
        "rank": 1,
        "component_count": 2,
        "empty": False,
        "has_unrentable_component": False,
        "component_booked_seconds": 9 * DAY,
        "component_capacity_seconds": 20 * DAY,
        "utilization_percent": 45.0,
        "whole_kit_seconds": 3 * DAY,
        "whole_kit_percent": 30.0,
        "any_component_seconds": 6 * DAY,
        "any_component_percent": 60.0,
        "partial_seconds": 3 * DAY,
        "partial_percent": 30.0,
        "idle_seconds": 4 * DAY,
        "idle_percent": 40.0,
        "peak_concurrent_components": 2,
        "whole_kit_reservations": 1,
        "partial_reservations": 2,
    }
    assert [row["kit_code"] for row in rows] == ["KIT-A", "KIT-B", "KIT-EMPTY"]
    with raises_code(ValidationError, "bad_report"):
        kit_utilization.kit_utilization_rows({"kits": [{"kit_code": "KIT-A"}]})
    with raises_code(ValidationError, "bad_report"):
        kit_utilization.kit_utilization_rows({})


def test_empty_store_and_offset_equivalence(store: Store) -> None:
    report = kit_utilization.kit_utilization_report(store, START, END)
    assert report["kits"] == []
    assert report["totals"]["kit_count"] == 0
    assert report["totals"]["utilization_percent"] is None
    assert report["totals"]["component_booked_seconds"] == 0

    _seed_world(store)
    offset = kit_utilization.kit_utilization_report(
        store, "2026-02-02T11:00:00+02:00", "2026-02-12T11:00:00+02:00"
    )
    assert offset["starts_at"] == "2026-02-02T09:00:00Z"
    assert offset["totals"] == kit_utilization.kit_utilization_report(store, START, END)["totals"]


def test_validation_matrix(store: Store) -> None:
    seed_fleet(store, kits=True)
    with raises_code(ValidationError, "bad_time"):
        kit_utilization.kit_utilization_report(store, datetime(2026, 2, 2, 9, 0), END)
    with raises_code(ValidationError, "bad_time"):
        kit_utilization.kit_utilization_report(store, "2026-02-02T09:00:00.500Z", END)
    with raises_code(ValidationError, "bad_window"):
        kit_utilization.kit_utilization_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        kit_utilization.kit_utilization_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        kit_utilization.kit_utilization_report(store, START, START + timedelta(days=3661))
    for bad_limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            kit_utilization.kit_utilization_report(store, START, END, limit=bad_limit)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_utilization.kit_utilization_report(store, START, END, kit_code="KIT-Z")
    with raises_code(NotFoundError, "kit_not_found"):
        kit_utilization.kit_utilization(store, "KIT-Z", START, END)
    with raises_code(ValidationError, "bad_code"):
        kit_utilization.kit_utilization(store, "not a kit!", START, END)


def test_read_only(store: Store) -> None:
    _seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    kit_utilization.kit_utilization_report(store, START, END)
    kit_utilization.kit_utilization(store, "KIT-A", START, END)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after
