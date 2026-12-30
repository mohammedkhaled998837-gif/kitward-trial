"""Depot growth: exact window against the equal prior window."""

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
    insert_returned_rental,
    raises_code,
    stamp,
)
from kitward import depot_growth
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
END = START + timedelta(days=28)
DAY = 86_400


def _rental(
    store: Store,
    rental_id: int,
    customer: int,
    assets: list[int],
    checkout: datetime,
    days: int,
) -> None:
    insert_returned_rental(
        store,
        rental_id,
        customer,
        assets,
        checked_out_at=stamp(checkout),
        due_at=stamp(checkout + timedelta(days=days)),
        deposit_held_cents=50_000,
    )


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0)
    insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    acme = insert_customer(store, "ACME")
    beta = insert_customer(store, "BETA")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    drill = insert_asset(store, "DRILL-1", south, power)
    insert_asset(store, "OLD-1", east, power, status="retired")
    new = insert_asset(store, "NEW-1", north, power)
    # Registered inside the current window: joins the current fleet.
    store.connection.execute(
        "UPDATE assets SET created_at = ? WHERE id = ?",
        (stamp(datetime(2026, 3, 10, 9, 0, tzinfo=UTC)), new),
    )

    feb = datetime(2026, 2, 1, 9, 0, tzinfo=UTC)
    # Prior window (1 Feb - 1 Mar): NORTH 20,000, SOUTH 10,000.
    _rental(store, 1, acme, [gen1], feb + timedelta(days=2), 2)
    insert_charge(store, 1, "rental", 20_000, stamp(feb + timedelta(days=2)))
    _rental(store, 2, beta, [drill], feb + timedelta(days=4), 1)
    insert_charge(store, 2, "rental", 10_000, stamp(feb + timedelta(days=4)))
    # Current window: a cross-depot hire splits 30,001 as 15,001 to
    # NORTH (first line by depot code) and 15,000 to SOUTH.
    _rental(store, 3, acme, [gen1, drill], START + timedelta(days=2), 3)
    insert_charge(store, 3, "rental", 30_001, stamp(START + timedelta(days=2)))
    _rental(store, 4, beta, [gen2], START + timedelta(days=9), 2)
    insert_charge(store, 4, "rental", 10_000, stamp(START + timedelta(days=9)))
    insert_charge(store, 4, "damage", -2_000, stamp(START + timedelta(days=11)))
    _rental(store, 5, acme, [drill], START + timedelta(days=14), 1)
    insert_charge(store, 5, "rental", 5_000, stamp(START + timedelta(days=14)))
    # Line-less rental: its charge is unattributed, never guessed.
    _rental(store, 6, beta, [], START + timedelta(days=16), 1)
    insert_charge(store, 6, "other", 777, stamp(START + timedelta(days=16)))
    return store


def _by_code(report: dict) -> dict:
    return {entry["depot_code"]: entry for entry in report["depots"]}


def test_growth_exact(world: Store) -> None:
    before = audit_count(world)
    report = depot_growth.growth_report(world, START, END)
    assert audit_count(world) == before  # read-only
    assert report["prior_starts_at"] == "2026-02-01T09:00:00Z"
    assert report["prior_ends_at"] == "2026-03-01T09:00:00Z"
    assert report["window_days"] == 28.0
    assert [entry["depot_code"] for entry in report["depots"]] == [
        "SOUTH",
        "NORTH",
        "EAST",
        "WEST",
    ]
    depots = _by_code(report)

    south = depots["SOUTH"]
    assert south["rank"] == 1
    assert south["band"] == "surging"
    assert south["gross_cents"] == 20_000
    assert south["net_cents"] == 20_000
    assert south["prior_net_cents"] == 10_000
    assert south["net_change_cents"] == 10_000
    assert south["net_growth_percent"] == 100.0
    assert south["annualised_growth_percent"] is None  # window under 90 days
    assert south["contribution_percent"] == 72.58
    assert south["revenue_share_percent"] == 45.69
    assert south["prior_revenue_share_percent"] == 33.33
    assert south["booked_seconds"] == 4 * DAY
    assert south["prior_booked_seconds"] == 1 * DAY
    assert south["booked_growth_percent"] == 300.0
    assert south["hires"] == 2
    assert south["prior_hires"] == 1
    assert south["customers"] == 1
    assert south["rentable_asset_count"] == 1
    assert south["fleet_change"] == 0
    assert south["revenue_per_asset_cents"] == 20_000.0
    assert south["reasons"] == []

    north = depots["NORTH"]
    assert north["rank"] == 2
    assert north["band"] == "growing"
    assert north["gross_cents"] == 25_001
    assert north["credits_cents"] == 2_000
    assert north["net_cents"] == 23_001
    assert north["prior_net_cents"] == 20_000
    assert north["net_change_cents"] == 3_001
    assert north["net_growth_percent"] == 15.01
    assert north["contribution_percent"] == 21.78
    assert north["revenue_share_percent"] == 52.54
    assert north["prior_revenue_share_percent"] == 66.67
    assert north["share_change_points"] == -14.13
    assert north["booked_days"] == 5.0
    assert north["prior_booked_days"] == 2.0
    assert north["booked_growth_percent"] == 150.0
    assert north["hires"] == 2
    assert north["customers"] == 2
    assert north["rentable_asset_count"] == 3
    assert north["prior_rentable_asset_count"] == 2
    assert north["fleet_change"] == 1
    assert north["fleet_growth_percent"] == 50.0
    assert north["replacement_cents"] == 2_700_000
    assert north["prior_replacement_cents"] == 1_800_000
    assert north["revenue_per_asset_cents"] == 7_667.0
    assert north["prior_revenue_per_asset_cents"] == 10_000.0
    assert north["reasons"] == ["fleet_growing"]

    east = depots["EAST"]
    assert east["band"] == "dormant"
    assert east["net_growth_percent"] is None
    assert east["unrentable_asset_count"] == 1
    assert east["reasons"] == ["inactive", "no_fleet"]
    assert depots["WEST"]["band"] == "dormant"
    assert depots["WEST"]["reasons"] == ["no_fleet"]

    totals = report["totals"]
    assert totals["gross_cents"] == 45_778
    assert totals["credits_cents"] == 2_000
    assert totals["net_cents"] == 43_778
    assert totals["prior_net_cents"] == 30_000
    assert totals["net_change_cents"] == 13_778
    assert totals["net_growth_percent"] == 45.93
    assert totals["unattributed_net_cents"] == 777
    assert totals["prior_unattributed_net_cents"] == 0
    # Attributed plus unattributed reconciles to every charge.
    assert (
        sum(entry["net_cents"] for entry in report["depots"]) + totals["unattributed_net_cents"]
        == totals["net_cents"]
    )
    assert totals["booked_seconds"] == 9 * DAY
    assert totals["prior_booked_seconds"] == 3 * DAY
    assert totals["distinct_hires"] == 4
    assert totals["prior_distinct_hires"] == 2
    assert totals["distinct_customers"] == 2
    assert totals["rentable_asset_count"] == 4
    assert totals["prior_rentable_asset_count"] == 3
    assert totals["fastest_growing_depot_code"] == "SOUTH"
    assert totals["band_counts"]["surging"] == 1
    assert totals["band_counts"]["growing"] == 1
    assert totals["band_counts"]["dormant"] == 2

    months = {row["month"]: row for row in report["by_month"]}
    assert months["2026-02"]["net_cents"] == 30_000
    assert months["2026-02"]["charge_count"] == 2
    assert months["2026-03"]["gross_cents"] == 45_778
    assert months["2026-03"]["credits_cents"] == 2_000
    assert months["2026-03"]["net_cents"] == 43_778


def test_limit_single_and_rows(world: Store) -> None:
    limited = depot_growth.growth_report(world, START, END, limit=1)
    assert [entry["depot_code"] for entry in limited["depots"]] == ["SOUTH"]
    assert limited["totals"]["net_cents"] == 43_778  # totals cover all

    single = depot_growth.depot_growth(world, "NORTH", START, END)
    assert single["depot"]["rank"] == 2
    assert single["depot"]["net_cents"] == 23_001
    with raises_code(NotFoundError, "depot_not_found"):
        depot_growth.depot_growth(world, "NOWHERE", START, END)

    rows = depot_growth.growth_rows(depot_growth.growth_report(world, START, END))
    assert rows[0]["depot_code"] == "SOUTH"
    assert rows[0]["net_growth_percent"] == 100.0
    assert rows[1]["reasons"] == "fleet_growing"
    with raises_code(ValidationError, "bad_report"):
        depot_growth.growth_rows({"depots": "nope"})
    with raises_code(ValidationError, "bad_report"):
        depot_growth.growth_rows({})


def test_new_and_declining_bands(store: Store) -> None:
    depot = insert_depot(store, "ONLY")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    asset = insert_asset(store, "GEN-1", depot, power)
    # Prior revenue only in the first scenario's mirror: current
    # window earns, prior window silent, so the depot is new.
    _rental(store, 1, customer, [asset], START + timedelta(days=1), 1)
    insert_charge(store, 1, "rental", 4_000, stamp(START + timedelta(days=1)))
    report = depot_growth.growth_report(store, START, END)
    entry = report["depots"][0]
    assert entry["band"] == "new"
    assert entry["net_growth_percent"] is None
    assert entry["contribution_percent"] == 100.0
    assert "new_revenue" in entry["reasons"]

    # The following window compares against that earning window and
    # finds silence: collapsing, contribution the whole decline.
    later = depot_growth.growth_report(store, END, END + timedelta(days=28))
    entry = later["depots"][0]
    assert entry["band"] == "collapsing"
    assert entry["net_growth_percent"] == -100.0
    assert entry["contribution_percent"] == 100.0
    assert "revenue_declining" in entry["reasons"]
    assert "no_bookings" in entry["reasons"]


def test_annualised_long_window(store: Store) -> None:
    depot = insert_depot(store, "ONLY")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    asset = insert_asset(store, "GEN-1", depot, power)
    start = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
    # 365-day window against the 365 days before: 10,000 -> 15,000
    # annualises to exactly 50 percent.
    _rental(store, 1, customer, [asset], start - timedelta(days=300), 1)
    insert_charge(store, 1, "rental", 10_000, stamp(start - timedelta(days=300)))
    _rental(store, 2, customer, [asset], start + timedelta(days=30), 1)
    insert_charge(store, 2, "rental", 15_000, stamp(start + timedelta(days=30)))
    report = depot_growth.growth_report(store, start, start + timedelta(days=365))
    assert report["depots"][0]["annualised_growth_percent"] == 50.0
    assert report["totals"]["annualised_growth_percent"] == 50.0


def test_empty_store_and_offset_equivalence(store: Store) -> None:
    report = depot_growth.growth_report(store, START, END)
    assert report["depots"] == []
    assert report["totals"]["net_cents"] == 0
    assert report["totals"]["net_growth_percent"] is None
    assert report["totals"]["fastest_growing_depot_code"] is None

    insert_depot(store, "ONLY")
    aware = depot_growth.growth_report(store, START, END)
    offset = depot_growth.growth_report(
        store, "2026-03-01T11:00:00+02:00", "2026-03-29T11:00:00+02:00"
    )
    assert offset == aware


class _NoOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_validation(store: Store) -> None:
    insert_depot(store, "ONLY")
    with raises_code(ValidationError, "bad_window"):
        depot_growth.growth_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        depot_growth.growth_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        depot_growth.growth_report(store, START, START + timedelta(days=3_661))
    with raises_code(ValidationError, "bad_time"):
        depot_growth.growth_report(store, START.replace(microsecond=1), END)
    with raises_code(ValidationError, "bad_time"):
        depot_growth.growth_report(store, START.replace(tzinfo=None), END)
    with raises_code(ValidationError, "bad_time"):
        depot_growth.growth_report(store, START.replace(tzinfo=_NoOffset()), END)
    with raises_code(ValidationError, "bad_time"):
        depot_growth.growth_report(store, "2026-03-01T09:00:00.500Z", END)
    for bad_limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            depot_growth.growth_report(store, START, END, limit=bad_limit)  # type: ignore[arg-type]
