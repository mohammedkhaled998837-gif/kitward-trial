"""Fuel purchases and consumption: exact litres, cents and anomalies."""

from __future__ import annotations

from datetime import timezone

import pytest

from conftest import at, audit_actions, raises_code, seed_fleet
from kitward import fuel_tracking, meter_log
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_fleet(store)
    return store


def set_meter(store: Store, code: str, meter_hours: int) -> None:
    store.connection.execute(
        "UPDATE assets SET meter_hours = ? WHERE code = ?", (meter_hours, code)
    )


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


@pytest.fixture()
def world(seeded: Store, actor: str) -> Store:
    """February window: one working generator, three anomaly shapes."""
    set_meter(seeded, "GEN-1", 100)
    meter_log.record_reading(
        seeded, actor, "GEN-1", 110, at=at(days=1), fuel_millilitres=20_000, source="fuel"
    )
    meter_log.record_reading(
        seeded, actor, "GEN-1", 130, at=at(days=3), fuel_millilitres=10_000, source="fuel"
    )
    fuel_tracking.record_purchase(
        seeded, actor, "GEN-1", 25_000, 3_750, at=at(days=1), supplier="Depot Fuel"
    )
    fuel_tracking.record_purchase(seeded, actor, "GEN-1", 15_000, 2_400, at=at(days=2))
    fuel_tracking.record_purchase(seeded, actor, "GEN-2", 10_000, 1_500, at=at(days=2))
    set_meter(seeded, "DRILL-1", 50)
    meter_log.record_reading(
        seeded, actor, "DRILL-1", 50, at=at(days=1), fuel_millilitres=5_000, source="fuel"
    )
    set_meter(seeded, "SAW-1", 20)
    meter_log.record_reading(seeded, actor, "SAW-1", 30, at=at(days=2))
    return seeded


def row_for(report: dict, code: str) -> dict:
    return next(row for row in report["assets"] if row["asset_code"] == code)


def test_record_purchase_shape_and_audit(seeded: Store, actor: str) -> None:
    purchase = fuel_tracking.record_purchase(
        seeded, actor, "GEN-1", 12_345, 1_852, at=at(days=1), supplier="Depot Fuel"
    )
    assert purchase["asset_code"] == "GEN-1"
    assert purchase["millilitres"] == 12_345
    assert purchase["litres"] == 12.345
    assert purchase["total_cost_cents"] == 1_852
    assert purchase["cost_per_litre_cents"] == 150.02  # 1852 * 1000 / 12345
    assert purchase["supplier"] == "Depot Fuel"
    assert audit_actions(seeded, "asset", 1) == ["fuel.purchase"]


def test_report_exact_figures(world: Store) -> None:
    report = fuel_tracking.fuel_report(world, at(), at(days=10))
    gen = row_for(report, "GEN-1")
    assert gen["opening_meter_hours"] == 100
    assert gen["closing_meter_hours"] == 130
    assert gen["hours_used"] == 30
    assert gen["fuel_added_millilitres"] == 30_000
    assert gen["fuel_added_litres"] == 30.0
    assert gen["millilitres_per_meter_hour"] == 1000.0
    assert gen["litres_per_meter_hour"] == 1.0
    assert gen["purchase_count"] == 2
    assert gen["purchased_millilitres"] == 40_000
    assert gen["purchased_litres"] == 40.0
    assert gen["purchase_cost_cents"] == 6_150
    assert gen["average_cost_per_litre_cents"] == 153.75
    # 30,000 ml at the window average price: 30000 * 6150 / 40000.
    assert gen["estimated_consumption_cost_cents"] == 4_613  # 4612.5 half up
    assert gen["cost_per_meter_hour_cents"] == 153.77
    assert gen["anomalies"] == []


def test_report_anomalies_and_none_rates(world: Store) -> None:
    report = fuel_tracking.fuel_report(world, at(), at(days=10))
    gen2 = row_for(report, "GEN-2")
    assert gen2["hours_used"] == 0
    assert gen2["millilitres_per_meter_hour"] is None
    assert gen2["litres_per_meter_hour"] is None
    assert gen2["estimated_consumption_cost_cents"] == 0
    assert [a["kind"] for a in gen2["anomalies"]] == ["purchases_without_additions"]
    drill = row_for(report, "DRILL-1")
    assert drill["estimated_consumption_cost_cents"] is None
    assert drill["average_cost_per_litre_cents"] is None
    assert [a["kind"] for a in drill["anomalies"]] == [
        "fuel_without_hours",
        "additions_without_purchases",
    ]
    saw = row_for(report, "SAW-1")
    assert saw["hours_used"] == 10
    assert saw["millilitres_per_meter_hour"] == 0.0
    assert [a["kind"] for a in saw["anomalies"]] == ["missing_fuel_figures"]
    assert report["anomaly_count"] == 4


def test_report_totals_reconcile(world: Store) -> None:
    totals = fuel_tracking.fuel_report(world, at(), at(days=10))["totals"]
    assert totals["hours_used"] == 40
    assert totals["fuel_added_millilitres"] == 35_000
    assert totals["fuel_added_litres"] == 35.0
    assert totals["millilitres_per_meter_hour"] == 875.0
    assert totals["litres_per_meter_hour"] == 0.875
    assert totals["purchase_count"] == 3
    assert totals["purchased_millilitres"] == 50_000
    assert totals["purchase_cost_cents"] == 7_650
    assert totals["average_cost_per_litre_cents"] == 153.0
    assert totals["estimated_consumption_cost_cents"] == 4_613


def test_consumption_threshold_anomaly(world: Store) -> None:
    report = fuel_tracking.fuel_report(world, at(), at(days=10), max_millilitres_per_hour=900)
    gen = row_for(report, "GEN-1")
    assert gen["anomalies"] == [
        {
            "kind": "consumption_over_threshold",
            "millilitres_per_meter_hour": 1000.0,
            "max_millilitres_per_hour": 900,
        }
    ]
    at_threshold = fuel_tracking.fuel_report(
        world, at(), at(days=10), "GEN-1", max_millilitres_per_hour=1000
    )
    assert at_threshold["assets"][0]["anomalies"] == []


def test_clock_anomaly_named(seeded: Store, actor: str) -> None:
    set_meter(seeded, "GEN-1", 100)
    meter_log.record_reading(seeded, actor, "GEN-1", 100, at=at(days=1))
    meter_log.record_reading(
        seeded, actor, "GEN-1", 130, at=at(days=1, hours=2), fuel_millilitres=1_000
    )
    report = fuel_tracking.fuel_report(seeded, at(), at(days=10), "GEN-1")
    kinds = [a["kind"] for a in report["assets"][0]["anomalies"]]
    assert "exceeds_elapsed" in kinds
    anomaly = next(a for a in report["assets"][0]["anomalies"] if a["kind"] == "exceeds_elapsed")
    assert anomaly["delta_hours"] == 30
    assert anomaly["elapsed_seconds"] == 7_200


def test_list_purchases_window_and_totals(world: Store, actor: str) -> None:
    fuel_tracking.record_purchase(world, actor, "GEN-1", 1_000, 999, at=at(days=10))
    listing = fuel_tracking.list_purchases(world, at(), at(days=10))
    assert listing["count"] == 3  # the day-10 purchase is the next window
    assert listing["millilitres"] == 50_000
    assert listing["total_cost_cents"] == 7_650
    assert [p["asset_code"] for p in listing["purchases"]] == ["GEN-1", "GEN-1", "GEN-2"]
    assert listing["purchases"][0]["litres"] == 25.0
    assert listing["purchases"][0]["cost_per_litre_cents"] == 150.0
    only_gen = fuel_tracking.list_purchases(world, at(), at(days=10), "GEN-1")
    assert only_gen["count"] == 2
    assert only_gen["total_cost_cents"] == 6_150


def test_named_asset_zero_filled_and_unknown_refused(world: Store) -> None:
    report = fuel_tracking.fuel_report(world, at(days=20), at(days=30), "GEN-1")
    assert report["asset_count"] == 1
    row = report["assets"][0]
    assert row["hours_used"] == 0
    assert row["fuel_added_millilitres"] == 0
    assert row["anomalies"] == []
    with raises_code(NotFoundError, "asset_not_found"):
        fuel_tracking.fuel_report(world, at(), at(days=10), "NOPE-1")


def test_report_is_read_only(world: Store) -> None:
    before = audit_count(world)
    fuel_tracking.fuel_report(world, at(), at(days=10))
    fuel_tracking.list_purchases(world, at(), at(days=10))
    assert audit_count(world) == before


def test_corrupt_marker_counted_not_guessed(world: Store) -> None:
    world.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('tester', 'fuel.purchase', 'asset', 1, 'not json', '2026-02-03T09:00:00Z')"
    )
    report = fuel_tracking.fuel_report(world, at(), at(days=10))
    assert report["unreadable_records"] == 1
    assert report["totals"]["purchase_cost_cents"] == 7_650


def test_purchase_refusals_write_nothing(seeded: Store, actor: str) -> None:
    before = audit_count(seeded)
    with raises_code(ValidationError, "bad_int"):
        fuel_tracking.record_purchase(seeded, actor, "GEN-1", 0, 100, at=at(days=1))
    with raises_code(ValidationError, "bad_int"):
        fuel_tracking.record_purchase(seeded, actor, "GEN-1", 10**12, 100, at=at(days=1))
    with raises_code(ValidationError, "bad_money"):
        fuel_tracking.record_purchase(seeded, actor, "GEN-1", 1_000, -1, at=at(days=1))
    with raises_code(ValidationError, "bad_money"):
        fuel_tracking.record_purchase(seeded, actor, "GEN-1", 1_000, 10**30, at=at(days=1))
    with raises_code(ValidationError, "bad_time"):
        fuel_tracking.record_purchase(
            seeded, actor, "GEN-1", 1_000, 100, at=at(days=1).replace(tzinfo=None)
        )
    with raises_code(NotFoundError, "asset_not_found"):
        fuel_tracking.record_purchase(seeded, actor, "NOPE-1", 1_000, 100, at=at(days=1))
    seeded.connection.execute("UPDATE assets SET status = 'retired' WHERE code = 'GEN-1'")
    with raises_code(ValidationError, "asset_retired"):
        fuel_tracking.record_purchase(seeded, actor, "GEN-1", 1_000, 100, at=at(days=1))
    assert audit_count(seeded) == before


def test_window_refusals(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        fuel_tracking.fuel_report(world, at(days=10), at())
    with raises_code(ValidationError, "bad_int"):
        fuel_tracking.fuel_report(world, at(), at(days=10), max_millilitres_per_hour=0)
