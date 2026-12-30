"""Meter-reading history, fuel log and usage reporting, exact to the hour."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from conftest import START, at, audit_actions, seed_fleet, stamp
from kitward import meter_log
from kitward.errors import NotFoundError, StateError, ValidationError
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


def asset_meter(store: Store, code: str) -> int:
    row = store.fetch_one("SELECT meter_hours FROM assets WHERE code = ?", (code,))
    assert row is not None
    return int(row["meter_hours"])


# -- migration ---------------------------------------------------------------


def test_migration_eight_creates_table_with_checks(store: Store) -> None:
    versions = {
        int(row["version"]) for row in store.fetch_all("SELECT version FROM schema_migrations")
    }
    assert {1, 2, 3, 4, 5, 6, 7, 8} <= versions
    seed_fleet(store)
    insert = (
        "INSERT INTO meter_readings"
        "(asset_id, meter_hours, previous_meter_hours, delta_hours, fuel_millilitres, "
        "source, recorded_by, recorded_at, created_at) VALUES (1, ?, ?, ?, ?, ?, 'tester', ?, ?)"
    )
    with pytest.raises(sqlite3.IntegrityError):  # delta must match the jump
        store.connection.execute(insert, (120, 100, 15, None, "manual", stamp(START), stamp(START)))
    with pytest.raises(sqlite3.IntegrityError):  # meters do not go backwards
        store.connection.execute(insert, (90, 100, -10, None, "manual", stamp(START), stamp(START)))
    with pytest.raises(sqlite3.IntegrityError):  # negative fuel
        store.connection.execute(insert, (100, 100, 0, -1, "fuel", stamp(START), stamp(START)))
    with pytest.raises(sqlite3.IntegrityError):  # unknown source
        store.connection.execute(insert, (100, 100, 0, None, "guess", stamp(START), stamp(START)))


# -- recording ---------------------------------------------------------------


def test_record_reading_advances_asset_and_audits(seeded: Store, actor: str) -> None:
    set_meter(seeded, "GEN-1", 100)
    row = meter_log.record_reading(
        seeded,
        actor,
        "GEN-1",
        132,
        at=at(days=1),
        note="back from site",
        fuel_millilitres=20_000,
        source="fuel",
    )
    assert row["asset_code"] == "GEN-1"
    assert row["previous_meter_hours"] == 100
    assert row["meter_hours"] == 132
    assert row["delta_hours"] == 32
    assert row["fuel_millilitres"] == 20_000
    assert row["source"] == "fuel"
    assert row["note"] == "back from site"
    assert row["recorded_by"] == actor
    assert row["recorded_at"] == stamp(at(days=1))
    assert row["asset_meter_hours"] == 132
    assert asset_meter(seeded, "GEN-1") == 132
    assert audit_actions(seeded, "meter_reading", int(row["id"])) == ["meter_reading.record"]


def test_unchanged_reading_logs_a_fuel_only_visit(seeded: Store, actor: str) -> None:
    set_meter(seeded, "GEN-1", 100)
    row = meter_log.record_reading(
        seeded, actor, "GEN-1", 100, at=at(days=1), fuel_millilitres=5_000, source="fuel"
    )
    assert row["delta_hours"] == 0
    assert asset_meter(seeded, "GEN-1") == 100
    bare = meter_log.record_reading(seeded, actor, "GEN-1", 101, at=at(days=2))
    assert bare["fuel_millilitres"] is None  # not recorded, not zero
    assert bare["source"] == "manual"


def test_reading_never_goes_backwards(seeded: Store, actor: str) -> None:
    set_meter(seeded, "GEN-1", 100)
    with pytest.raises(ValidationError) as caught:
        meter_log.record_reading(seeded, actor, "GEN-1", 99, at=at(days=1))
    assert caught.value.code == "meter_backwards"
    assert meter_log.list_readings(seeded, "GEN-1") == []
    assert asset_meter(seeded, "GEN-1") == 100


def test_reading_respects_latest_logged_reading_over_asset_meter(seeded: Store, actor: str) -> None:
    meter_log.record_reading(seeded, actor, "GEN-1", 50, at=at(days=1))
    set_meter(seeded, "GEN-1", 40)  # asset figure knocked down out of band
    with pytest.raises(ValidationError) as caught:
        meter_log.record_reading(seeded, actor, "GEN-1", 45, at=at(days=2))
    assert caught.value.code == "meter_backwards"
    row = meter_log.record_reading(seeded, actor, "GEN-1", 55, at=at(days=2))
    assert row["previous_meter_hours"] == 50
    assert row["delta_hours"] == 5


def test_external_meter_advance_becomes_the_starting_point(seeded: Store, actor: str) -> None:
    meter_log.record_reading(seeded, actor, "GEN-1", 30, at=at(days=1))
    set_meter(seeded, "GEN-1", 50)  # a return or service advanced it, unlogged
    row = meter_log.record_reading(seeded, actor, "GEN-1", 60, at=at(days=3))
    assert row["previous_meter_hours"] == 50
    assert row["delta_hours"] == 10


def test_backdated_reading_is_refused(seeded: Store, actor: str) -> None:
    meter_log.record_reading(seeded, actor, "GEN-1", 30, at=at(days=2))
    with pytest.raises(ValidationError) as caught:
        meter_log.record_reading(seeded, actor, "GEN-1", 35, at=at(days=1))
    assert caught.value.code == "meter_reading_out_of_order"
    same_instant = meter_log.record_reading(seeded, actor, "GEN-1", 35, at=at(days=2))
    assert same_instant["delta_hours"] == 5


def test_retired_and_lost_assets_take_no_readings(seeded: Store, actor: str) -> None:
    for status in ("retired", "lost"):
        seeded.connection.execute("UPDATE assets SET status = ? WHERE code = 'GEN-1'", (status,))
        with pytest.raises(StateError) as caught:
            meter_log.record_reading(seeded, actor, "GEN-1", 10, at=at(days=1))
        assert caught.value.code == f"asset_{status}"
    seeded.connection.execute("UPDATE assets SET status = 'maintenance' WHERE code = 'GEN-1'")
    assert meter_log.record_reading(seeded, actor, "GEN-1", 10, at=at(days=1))["delta_hours"] == 10


def test_record_reading_refusals(seeded: Store, actor: str) -> None:
    with pytest.raises(NotFoundError) as caught:
        meter_log.record_reading(seeded, actor, "NOPE-1", 10, at=at(days=1))
    assert caught.value.code == "asset_not_found"
    bad_calls = [
        {"meter_hours": -1},
        {"meter_hours": True},
        {"meter_hours": 10.5},
        {"meter_hours": 10**13},
        {"meter_hours": 10, "fuel_millilitres": -1},
        {"meter_hours": 10, "fuel_millilitres": 10_000_001},
        {"meter_hours": 10, "source": "guess"},
        {"meter_hours": 10, "at": datetime(2026, 2, 3, 9, 0)},  # naive
        {"meter_hours": 10, "at": "2026-02-03T09:00:00Z"},  # text, not a datetime
    ]
    for kwargs in bad_calls:
        with pytest.raises(ValidationError):
            meter_log.record_reading(seeded, actor, "GEN-1", **kwargs)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        meter_log.record_reading(seeded, "  ", "GEN-1", 10, at=at(days=1))
    assert meter_log.list_readings(seeded, "GEN-1") == []


def test_record_reading_is_atomic(seeded: Store, actor: str) -> None:
    set_meter(seeded, "GEN-1", 100)
    seeded.connection.execute(
        "CREATE TRIGGER fail_audit BEFORE INSERT ON audit_log "
        "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
    )
    with pytest.raises(sqlite3.IntegrityError):
        meter_log.record_reading(seeded, actor, "GEN-1", 120, at=at(days=1))
    seeded.connection.execute("DROP TRIGGER fail_audit")
    assert meter_log.list_readings(seeded, "GEN-1") == []
    assert asset_meter(seeded, "GEN-1") == 100


# -- listing -----------------------------------------------------------------


def test_list_readings_filters_window_and_limit(seeded: Store, actor: str) -> None:
    meter_log.record_reading(seeded, actor, "GEN-1", 10, at=at(days=1))
    meter_log.record_reading(seeded, actor, "DRILL-1", 5, at=at(days=1, hours=1))
    meter_log.record_reading(seeded, actor, "GEN-1", 25, at=at(days=2))
    meter_log.record_reading(seeded, actor, "GEN-1", 40, at=at(days=3))

    everything = meter_log.list_readings(seeded)
    assert [row["asset_code"] for row in everything] == ["GEN-1", "DRILL-1", "GEN-1", "GEN-1"]
    gen = meter_log.list_readings(seeded, "GEN-1")
    assert [row["meter_hours"] for row in gen] == [10, 25, 40]
    windowed = meter_log.list_readings(seeded, "GEN-1", at(days=2), at(days=3))
    assert [row["meter_hours"] for row in windowed] == [25]  # half-open: day 3 excluded
    assert [row["meter_hours"] for row in meter_log.list_readings(seeded, "GEN-1", limit=2)] == [
        10,
        25,
    ]
    with pytest.raises(NotFoundError):
        meter_log.list_readings(seeded, "NOPE-1")
    with pytest.raises(ValidationError) as caught:
        meter_log.list_readings(seeded, "GEN-1", at(days=3), at(days=3))
    assert caught.value.code == "bad_window"
    with pytest.raises(ValidationError):
        meter_log.list_readings(seeded, "GEN-1", limit=0)


# -- usage report ------------------------------------------------------------


def seed_usage_world(store: Store, actor: str) -> None:
    """GEN-1: baseline 100 before the window, 130 then 180 inside it."""
    set_meter(store, "GEN-1", 100)
    meter_log.record_reading(store, actor, "GEN-1", 100, at=at(days=-7))
    meter_log.record_reading(
        store, actor, "GEN-1", 130, at=at(days=2), fuel_millilitres=20_000, source="fuel"
    )
    meter_log.record_reading(
        store, actor, "GEN-1", 180, at=at(days=5), fuel_millilitres=30_000, source="fuel"
    )


def insert_rental(
    store: Store, rental_id: int, customer_id: int, checked_out: datetime, returned: datetime
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, 'fulfilled', 0, 0, ?)",
            (rental_id, customer_id, stamp(checked_out), stamp(returned), stamp(checked_out)),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, 1, 10000, 50000)",
            (rental_id,),
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'returned', 0, ?)",
            (
                rental_id,
                rental_id,
                stamp(checked_out),
                stamp(returned),
                stamp(returned),
                stamp(checked_out),
            ),
        )


def test_usage_report_exact_hours_fuel_and_attribution(seeded: Store, actor: str) -> None:
    seed_usage_world(seeded, actor)
    insert_rental(seeded, 1, 1, START, at(days=2))  # CUST-1 holds it 2 of 6 rental-days
    insert_rental(seeded, 2, 2, at(days=2), at(days=6))  # CUST-2 holds it 4
    report = meter_log.usage_report(seeded, "GEN-1", START, at(days=7))
    assert report["opening_meter_hours"] == 100
    assert report["closing_meter_hours"] == 180
    assert report["hours_used"] == 80
    assert report["readings"] == 2
    assert report["fuel_millilitres"] == 50_000
    assert report["fuel_readings"] == 2
    assert report["fuel_millilitres_per_hour"] == 625.0
    assert report["anomalies"] == []
    # 80 hours split 1:2 by overlap, largest remainder: 27 + 53 = 80.
    assert [
        (row["rental_id"], row["customer_code"], row["attributed_hours"], row["share_percent"])
        for row in report["rentals"]
    ] == [(1, "CUST-1", 27, 33.33), (2, "CUST-2", 53, 66.67)]
    assert report["unattributed_hours"] == 0


def test_usage_report_without_baseline_or_rentals(seeded: Store, actor: str) -> None:
    set_meter(seeded, "GEN-1", 40)
    meter_log.record_reading(seeded, actor, "GEN-1", 55, at=at(days=1))
    report = meter_log.usage_report(seeded, "GEN-1", START, at(days=7))
    assert report["opening_meter_hours"] == 40  # first reading's starting point
    assert report["hours_used"] == 15
    assert report["fuel_millilitres"] == 0
    assert report["fuel_millilitres_per_hour"] == 0.0
    assert report["rentals"] == []
    assert report["unattributed_hours"] == 15


def test_usage_report_empty_window_reports_zero(seeded: Store, actor: str) -> None:
    seed_usage_world(seeded, actor)
    report = meter_log.usage_report(seeded, "GEN-1", at(days=10), at(days=17))
    assert report["readings"] == 0
    assert report["opening_meter_hours"] == 180  # last reading before the window
    assert report["closing_meter_hours"] == 180
    assert report["hours_used"] == 0
    assert report["fuel_millilitres_per_hour"] is None
    untouched = meter_log.usage_report(seeded, "SAW-1", START, at(days=7))
    assert untouched["hours_used"] == 0
    assert untouched["opening_meter_hours"] == 0


def test_usage_anomalies_threshold_and_elapsed(seeded: Store, actor: str) -> None:
    meter_log.record_reading(seeded, actor, "GEN-1", 10, at=START)
    # +20 hours in one clock hour: impossible, but under the threshold.
    meter_log.record_reading(seeded, actor, "GEN-1", 30, at=at(hours=1))
    # +150 hours over ten days: possible, but over a 100-hour threshold.
    meter_log.record_reading(seeded, actor, "GEN-1", 180, at=at(days=10))
    # Exactly at the threshold is not over it.
    meter_log.record_reading(seeded, actor, "GEN-1", 280, at=at(days=20))
    report = meter_log.usage_report(
        seeded, "GEN-1", START, at(days=21), anomaly_threshold_hours=100
    )
    assert [
        (row["meter_hours"], row["delta_hours"], row["elapsed_seconds"], row["reasons"])
        for row in report["anomalies"]
    ] == [
        (30, 20, 3600, ["exceeds_elapsed"]),
        (180, 150, 10 * 24 * 3600 - 3600, ["jump_over_threshold"]),
    ]
    assert report["hours_used"] == 280  # opening is the first reading's start, 0


def test_usage_report_refusals(seeded: Store, actor: str) -> None:
    with pytest.raises(NotFoundError):
        meter_log.usage_report(seeded, "NOPE-1", START, at(days=7))
    with pytest.raises(ValidationError) as caught:
        meter_log.usage_report(seeded, "GEN-1", at(days=7), START)
    assert caught.value.code == "bad_window"
    with pytest.raises(ValidationError) as caught:
        meter_log.usage_report(seeded, "GEN-1", datetime(2026, 2, 2, 9, 0), at(days=7))
    assert caught.value.code == "bad_time"
    with pytest.raises(ValidationError):
        meter_log.usage_report(seeded, "GEN-1", START, at(days=7), anomaly_threshold_hours=-1)
