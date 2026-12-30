"""Asset turnover, exact from revenue over replacement cost."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_reservation,
    insert_returned_rental,
    raises_code,
)
from kitward.asset_turnover import asset_turnover, asset_turnover_report, turnover_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-01-11T00:00:00Z"  # ten days; assets register at START


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    first = insert_customer(store, "CUST-1")
    second = insert_customer(store, "CUST-2")
    gen1 = insert_asset(store, "GEN-1", north, power, replacement_cents=1_000_000)
    gen2 = insert_asset(store, "GEN-2", north, power, replacement_cents=500_000)
    old = insert_asset(store, "OLD-1", north, power, replacement_cents=900_000, status="retired")
    saw = insert_asset(store, "SAW-1", south, tool, replacement_cents=300_000)
    insert_asset(store, "ZERO-1", south, tool, replacement_cents=0)
    insert_returned_rental(
        store,
        1,
        first,
        [gen1],
        checked_out_at=START,
        due_at="2026-01-06T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        2,
        first,
        [gen1, gen2],
        checked_out_at="2026-01-03T00:00:00Z",
        due_at="2026-01-08T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        3,
        second,
        [saw],
        checked_out_at="2026-01-02T00:00:00Z",
        due_at="2026-01-04T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_returned_rental(
        store,
        4,
        second,
        [old],
        checked_out_at=START,
        due_at="2026-01-03T00:00:00Z",
        deposit_held_cents=0,
    )
    # A draft hire is not booked time.
    insert_reservation(
        store,
        first,
        [(saw, 10000)],
        starts_at=START,
        ends_at=END,
        status="draft",
        quoted_cents=100_000,
    )
    insert_charge(store, 1, "rental", 50_001, "2026-01-05T00:00:00Z")
    insert_charge(store, 1, "damage", -1, "2026-01-05T00:00:00Z")
    insert_charge(store, 2, "rental", 30_001, "2026-01-04T00:00:00Z")
    insert_charge(store, 3, "rental", 20_000, "2026-01-03T00:00:00Z")
    insert_charge(store, 4, "rental", 9_000, "2026-01-02T00:00:00Z")
    insert_charge(store, 3, "rental", 777, END)  # at the end: excluded
    insert_maintenance_order(
        store,
        saw,
        "2026-01-05T00:00:00Z",
        "done",
        5_000,
        ends_at="2026-01-06T00:00:00Z",
    )
    insert_maintenance_order(
        store,
        saw,
        "2026-01-07T00:00:00Z",
        "scheduled",
        99_000,
        ends_at="2026-01-08T00:00:00Z",
    )


def _entry(report: dict, code: str) -> dict:
    return next(e for e in report["assets"] if e["asset_code"] == code)


def test_turnover_exact_and_ranked(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = asset_turnover_report(store, START, END)
    assert audit_count(store) == before  # read-only
    assert report["window_seconds"] == 10 * 86_400
    assert [e["asset_code"] for e in report["assets"]] == [
        "SAW-1",
        "GEN-1",
        "GEN-2",
        "OLD-1",
        "ZERO-1",
    ]

    gen1 = _entry(report, "GEN-1")
    # 50,000 net alone plus 15,001 of the shared 30,001 (remainder
    # to the first line by depot then asset code).
    assert gen1["revenue_cents"] == 65_001
    assert gen1["gross_billed_cents"] == 65_002
    assert gen1["credits_cents"] == 1
    assert gen1["turnover_ratio"] == 0.065
    assert gen1["turnover_percent"] == 6.5
    assert gen1["annualised_turnover_percent"] == 237.25
    assert gen1["band"] == "fast"
    assert gen1["rank"] == 2
    assert gen1["implied_payback_days"] == 153.84
    assert gen1["booked_seconds"] == 7 * 86_400  # merged overlap
    assert gen1["utilisation_percent"] == 70.0
    assert gen1["idle_seconds"] == 3 * 86_400
    assert gen1["hires_started"] == 2
    assert gen1["hires_completed"] == 2
    assert gen1["hires_still_out"] == 0
    assert gen1["distinct_customers"] == 1
    assert gen1["average_hire_days"] == 5.0
    assert gen1["revenue_per_booked_day_cents"] == 9285.86
    assert gen1["revenue_per_capacity_day_cents"] == 6500.1

    saw = _entry(report, "SAW-1")
    assert saw["rank"] == 1
    assert saw["revenue_cents"] == 20_000
    assert saw["maintenance_cost_cents"] == 5_000  # scheduled ignored
    assert saw["net_contribution_cents"] == 15_000
    assert saw["turnover_percent"] == 6.67
    assert saw["annualised_turnover_percent"] == 243.33
    assert saw["implied_payback_days"] == 200.0
    assert saw["utilisation_percent"] == 20.0  # draft not booked

    gen2 = _entry(report, "GEN-2")
    assert gen2["revenue_cents"] == 15_000
    assert gen2["annualised_turnover_percent"] == 109.5
    assert gen2["band"] == "fast"

    old = _entry(report, "OLD-1")
    assert old["revenue_cents"] == 9_000  # historical revenue counts
    assert old["utilisation_percent"] is None  # no retirement instant
    assert old["idle_seconds"] is None
    assert old["annualised_turnover_percent"] == 36.5
    assert old["band"] == "slow"

    zero = _entry(report, "ZERO-1")
    assert zero["turnover_percent"] is None  # no capital to turn over
    assert zero["annualised_turnover_percent"] is None
    assert zero["band"] == "unrated"
    assert zero["implied_payback_days"] is None
    assert zero["rank"] == 5

    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["rentable_count"] == 4
    assert totals["retired_count"] == 1
    assert totals["replacement_cents"] == 2_700_000
    assert totals["rentable_replacement_cents"] == 1_800_000
    assert totals["revenue_cents"] == 109_001
    assert totals["gross_billed_cents"] == 109_002
    assert totals["credits_cents"] == 1
    assert totals["maintenance_cost_cents"] == 5_000
    assert totals["net_contribution_cents"] == 104_001
    assert totals["total_charges_cents"] == 109_001
    assert totals["out_of_scope_revenue_cents"] == 0
    assert totals["unattributed_revenue_cents"] == 0
    assert totals["booked_seconds"] == 16 * 86_400  # incl. retired OLD-1
    assert totals["rentable_booked_seconds"] == 14 * 86_400
    assert totals["capacity_seconds"] == 40 * 86_400
    assert totals["utilisation_percent"] == 35.0
    assert totals["turnover_percent"] == 4.04
    assert totals["annualised_turnover_percent"] == 147.35
    assert totals["median_annualised_turnover_percent"] == 173.38
    assert totals["band_counts"] == {
        "fast": 3,
        "steady": 0,
        "slow": 1,
        "sluggish": 0,
        "no_revenue": 0,
        "negative": 0,
        "unrated": 1,
    }
    assert totals["idle_rentable_assets"] == ["ZERO-1"]
    assert totals["top_asset_code"] == "GEN-1"
    assert totals["top_asset_revenue_share_percent"] == 59.63
    assert totals["excluded_not_in_service"] == 0


def test_rollups_reconcile(store: Store) -> None:
    _seed(store)
    report = asset_turnover_report(store, START, END)
    categories = {row["category_code"]: row for row in report["by_category"]}
    assert list(categories) == ["EMPTY", "POWER", "TOOL"]
    power = categories["POWER"]
    assert power["asset_count"] == 3
    assert power["replacement_cents"] == 2_400_000
    assert power["revenue_cents"] == 89_001
    assert power["utilisation_percent"] == 60.0
    assert power["turnover_percent"] == 3.71
    assert power["annualised_turnover_percent"] == 135.36
    tool = categories["TOOL"]
    assert tool["revenue_cents"] == 20_000
    assert tool["net_contribution_cents"] == 15_000
    assert tool["annualised_turnover_percent"] == 243.33
    empty = categories["EMPTY"]
    assert empty["asset_count"] == 0
    assert empty["turnover_percent"] is None
    assert sum(row["revenue_cents"] for row in categories.values()) == 109_001

    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["revenue_cents"] == 89_001
    assert depots["SOUTH"]["revenue_cents"] == 20_000
    assert depots["SOUTH"]["maintenance_cost_cents"] == 5_000


def test_filters_limit_single_and_rows(store: Store) -> None:
    _seed(store)
    south = asset_turnover_report(store, START, END, depot_code="SOUTH")
    assert [e["asset_code"] for e in south["assets"]] == ["SAW-1", "ZERO-1"]
    assert [row["depot_code"] for row in south["by_depot"]] == ["SOUTH"]
    # The shared charge's GEN shares are out of scope, not absorbed.
    north = asset_turnover_report(store, START, END, depot_code="NORTH")
    assert north["totals"]["revenue_cents"] == 89_001
    assert north["totals"]["out_of_scope_revenue_cents"] == 20_000
    assert (
        north["totals"]["revenue_cents"]
        + north["totals"]["out_of_scope_revenue_cents"]
        + north["totals"]["unattributed_revenue_cents"]
        == north["totals"]["total_charges_cents"]
    )
    power = asset_turnover_report(store, START, END, category_code="POWER")
    assert [row["category_code"] for row in power["by_category"]] == ["POWER"]
    assert power["totals"]["asset_count"] == 3

    limited = asset_turnover_report(store, START, END, limit=2)
    assert [e["asset_code"] for e in limited["assets"]] == ["SAW-1", "GEN-1"]
    assert limited["assets_truncated"] is True
    assert limited["totals"]["asset_count"] == 5

    single = asset_turnover(store, "GEN-1", START, END)
    assert single["rank"] == 2
    assert single["asset_count"] == 5
    assert single["annualised_turnover_percent"] == 237.25
    with raises_code(NotFoundError, "asset_not_found"):
        asset_turnover(store, "NOPE", START, END)
    with raises_code(NotFoundError, "depot_not_found"):
        asset_turnover_report(store, START, END, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        asset_turnover_report(store, START, END, category_code="NOPE")

    rows = turnover_rows(asset_turnover_report(store, START, END))
    assert rows[0]["asset_code"] == "SAW-1"
    assert rows[0]["band"] == "fast"
    assert rows[0]["implied_payback_days"] == 200.0
    with raises_code(ValidationError, "bad_report"):
        turnover_rows({"assets": [{"nope": 1}]})


def test_mid_window_registration_and_still_out(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    late = insert_asset(store, "LATE-1", north, power, replacement_cents=100_000)
    future = insert_asset(store, "FUTURE-1", north, power, replacement_cents=100_000)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-01-06T00:00:00Z' WHERE id = ?", (late,)
    )
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-02-01T00:00:00Z' WHERE id = ?", (future,)
    )
    reservation = insert_reservation(
        store,
        customer,
        [(late, 10000)],
        starts_at="2026-01-09T00:00:00Z",
        ends_at="2026-01-20T00:00:00Z",
        status="fulfilled",
        quoted_cents=110_000,
    )
    store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (?, ?, ?, NULL, 'out', 0, ?)",
        (reservation, "2026-01-09T00:00:00Z", "2026-01-20T00:00:00Z", START),
    )
    rental_id = store.fetch_one("SELECT id FROM rentals")
    assert rental_id is not None
    insert_charge(store, int(rental_id["id"]), "rental", 10_000, "2026-01-09T00:00:00Z")
    # A charge on a rental with no lines is unattributed, not guessed.
    bare = insert_reservation(
        store,
        customer,
        [],
        starts_at=START,
        ends_at="2026-01-03T00:00:00Z",
        status="fulfilled",
        quoted_cents=0,
    )
    store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (bare, START, "2026-01-03T00:00:00Z", "2026-01-03T00:00:00Z", START),
    )
    bare_id = store.fetch_one("SELECT MAX(id) AS id FROM rentals")
    assert bare_id is not None
    insert_charge(store, int(bare_id["id"]), "other", 700, "2026-01-03T00:00:00Z")

    report = asset_turnover_report(store, START, END)
    assert [e["asset_code"] for e in report["assets"]] == ["LATE-1"]
    assert report["totals"]["excluded_not_in_service"] == 1
    entry = report["assets"][0]
    assert entry["exposure_seconds"] == 5 * 86_400
    assert entry["capacity_seconds"] == 5 * 86_400
    assert entry["turnover_percent"] == 10.0
    # Annualised on five days of exposure, not the ten-day window.
    assert entry["annualised_turnover_percent"] == 730.0
    assert entry["implied_payback_days"] == 50.0
    assert entry["hires_started"] == 1
    assert entry["hires_completed"] == 0
    assert entry["hires_still_out"] == 1
    assert entry["average_hire_days"] == 2.0  # clipped at window end
    assert report["totals"]["unattributed_revenue_cents"] == 700
    assert report["totals"]["total_charges_cents"] == 10_700
    with raises_code(ValidationError, "bad_time"):
        asset_turnover(store, "FUTURE-1", START, END)


def test_negative_and_no_revenue_bands(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    neg = insert_asset(store, "NEG-1", north, power, replacement_cents=100_000)
    insert_asset(store, "IDLE-1", north, power, replacement_cents=100_000)
    insert_returned_rental(
        store,
        1,
        customer,
        [neg],
        checked_out_at=START,
        due_at="2026-01-03T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 1, "damage", -500, "2026-01-03T00:00:00Z")
    report = asset_turnover_report(store, START, END)
    entry = _entry(report, "NEG-1")
    assert entry["revenue_cents"] == -500
    assert entry["gross_billed_cents"] == 0
    assert entry["credits_cents"] == 500
    assert entry["band"] == "negative"
    assert entry["implied_payback_days"] is None
    idle = _entry(report, "IDLE-1")
    assert idle["band"] == "no_revenue"
    assert idle["annualised_turnover_percent"] == 0.0
    assert report["totals"]["top_asset_code"] is None
    assert report["totals"]["idle_rentable_assets"] == ["IDLE-1"]


class _Offsetless(tzinfo):
    def utcoffset(self, dt: datetime | None) -> None:
        return None


def test_empty_store_offset_and_validation(store: Store) -> None:
    report = asset_turnover_report(store, START, END)
    assert report["assets"] == []
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["turnover_percent"] is None
    assert report["totals"]["median_annualised_turnover_percent"] is None
    _seed(store)
    offset = asset_turnover_report(store, "2026-01-01T02:00:00+02:00", "2026-01-11T02:00:00+02:00")
    assert offset["totals"] == asset_turnover_report(store, START, END)["totals"]
    aware = asset_turnover_report(
        store,
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=10),
    )
    assert aware["starts_at"] == START
    with raises_code(ValidationError, "bad_window"):
        asset_turnover_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        asset_turnover_report(store, START, START)
    with raises_code(ValidationError, "bad_time"):
        asset_turnover_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        asset_turnover_report(store, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        asset_turnover_report(store, datetime(2026, 1, 1, tzinfo=_Offsetless()), END)
    for limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            asset_turnover_report(store, START, END, limit=limit)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        asset_turnover_report(store, "2020-01-01T00:00:00Z", "2031-01-01T00:00:00Z")
