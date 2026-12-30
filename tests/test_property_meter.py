"""Property laws for meter readings: seeded walks, listing/usage models, CLI."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from conftest import START, BrokenTz, OffsetlessTz, WideTz, at, seed_fleet, stamp
from kitward import meter_log
from kitward.errors import KitwardError
from kitward.meter_log import list_readings, record_reading, usage_report
from kitward.store import Store

CODES = ["GEN-1", "GEN-2", "DRILL-1", "SAW-1"]


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_fleet(store)
    return store


def snapshot(store: Store) -> tuple[Any, ...]:
    return (
        store.fetch_all("SELECT * FROM meter_readings ORDER BY id"),
        store.fetch_all("SELECT * FROM assets ORDER BY id"),
        store.fetch_all("SELECT * FROM audit_log ORDER BY id"),
    )


def insert_rental(store, rental_id, asset_ids, customer_id, out, returned) -> None:
    due = returned if returned is not None else out + timedelta(days=3)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, "
            "created_at) VALUES (?, ?, ?, ?, ?)",
            (rental_id, customer_id, stamp(out), stamp(due), stamp(out)),
        )
        for asset_id in asset_ids:
            conn.execute(
                "INSERT INTO reservation_lines(reservation_id, asset_id, "
                "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)",
                (rental_id, asset_id),
            )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                rental_id,
                rental_id,
                stamp(out),
                stamp(due),
                stamp(returned) if returned else None,
                "returned" if returned else "out",
                stamp(out),
            ),
        )


def test_seeded_walk_matches_model_after_every_operation(seeded: Store) -> None:
    rng, conn = random.Random(20261226), seeded.connection
    # code -> [asset meter, latest logged value or None, latest time, status]
    model: dict[str, list[Any]] = {code: [0, None, None, "available"] for code in CODES}
    clocks = {code: START for code in CODES}
    counts = dict.fromkeys(["ok", "backwards", "order", "state", "external", "status"], 0)
    next_id = 1
    for step in range(260):
        code, roll = rng.choice(CODES), rng.random()
        state = model[code]
        if roll < 0.14:  # external advance or knock-down, unlogged
            state[0] = max(0, state[0] + rng.choice([-30, -5, 0, 7, 40]))
            conn.execute("UPDATE assets SET meter_hours=? WHERE code=?", (state[0], code))
            counts["external"] += 1
        elif roll < 0.26:  # status flips, mostly back to serviceable
            state[3] = rng.choice(["available", "available", "maintenance", "retired", "lost"])
            conn.execute("UPDATE assets SET status=? WHERE code=?", (state[3], code))
            counts["status"] += 1
        else:
            clocks[code] += timedelta(seconds=rng.choice([0, 0, 3600, 86400, 3 * 86400]))
            moment = clocks[code]
            if state[2] is not None and rng.random() < 0.18:
                moment = state[2] - timedelta(seconds=rng.choice([1, 3600, 86400]))
            previous = state[0] if state[1] is None else max(state[0], state[1])
            value = max(0, previous + rng.choice([-4, -1, 0, 0, 1, 9, 55]))
            fuel = rng.choice([None, None, 0, 1, 12_345, meter_log.MAX_FUEL_MILLILITRES])
            source, note = rng.choice(meter_log.READING_SOURCES), rng.choice(["", " site "])
            if state[3] in ("retired", "lost"):
                expected, key = f"asset_{state[3]}", "state"
            elif state[2] is not None and moment < state[2]:
                expected, key = "meter_reading_out_of_order", "order"
            elif value < previous:
                expected, key = "meter_backwards", "backwards"
            else:
                expected, key = None, "ok"
            call = dict(at=moment, note=note, fuel_millilitres=fuel, source=source)
            if expected is not None:
                counts[key] += 1
                with pytest.raises(KitwardError) as caught:
                    record_reading(seeded, " tester ", code, value, **call)
                assert caught.value.code == expected, (step, code, value, moment)
            else:
                row = record_reading(seeded, " tester ", code, value, **call)
                assert row["id"] == next_id
                next_id += 1
                assert (row["asset_code"], row["previous_meter_hours"]) == (code, previous)
                assert (row["meter_hours"], row["delta_hours"]) == (value, value - previous)
                assert (row["fuel_millilitres"], row["source"]) == (fuel, source)
                assert (row["note"], row["recorded_by"]) == (note.strip(), "tester")
                assert row["recorded_at"] == stamp(moment) and row["asset_meter_hours"] == value
                state[0], state[1], state[2] = value, value, moment
                counts["ok"] += 1
        row = seeded.fetch_one("SELECT meter_hours FROM assets WHERE code = ?", (code,))
        assert row is not None and int(row["meter_hours"]) == state[0]
        ids = [int(r["id"]) for r in seeded.fetch_all("SELECT id FROM meter_readings ORDER BY id")]
        assert ids == list(range(1, next_id))
        audits = seeded.fetch_all(
            "SELECT entity_id FROM audit_log WHERE action='meter_reading.record' ORDER BY id"
        )
        assert [int(r["entity_id"]) for r in audits] == ids
    assert counts["ok"] > 45 and counts["backwards"] >= 3 and counts["order"] >= 3, counts
    assert counts["state"] >= 2 and counts["external"] > 15 and counts["status"] > 15, counts
    for code in CODES:  # logged deltas never exceed the span (external gaps aside)
        rows = list_readings(seeded, code, limit=10_000)
        if rows:
            total = sum(int(r["delta_hours"]) for r in rows)
            span = int(rows[-1]["meter_hours"]) - int(rows[0]["previous_meter_hours"])
            assert 0 <= total <= span
            values = [int(r["meter_hours"]) for r in rows]
            assert values == sorted(values)
            times = [str(r["recorded_at"]) for r in rows]
            assert times == sorted(times)


def test_listing_law_filters_ties_windows_limits_and_purity(seeded: Store, actor: str) -> None:
    rng = random.Random(7)
    recorded: list[tuple[datetime, int, str]] = []  # moment, id, code
    values = {code: 0 for code in CODES}
    for moment in [at(days=d, hours=h) for d in range(6) for h in (0, 0, 5)]:
        for code in rng.sample(CODES, rng.randint(1, 4)):  # ties across assets
            values[code] += rng.choice([0, 3, 17])
            row = record_reading(seeded, actor, code, values[code], at=moment)
            recorded.append((moment, int(row["id"]), code))
    recorded.sort(key=lambda item: (item[0], item[1]))
    before = snapshot(seeded)

    def ids(rows: list[dict[str, Any]]) -> list[int]:
        return [int(r["id"]) for r in rows]

    assert ids(list_readings(seeded, limit=10_000)) == [r[1] for r in recorded]
    for code in CODES:
        expect = [r[1] for r in recorded if r[2] == code]
        assert ids(list_readings(seeded, code, limit=10_000)) == expect
        assert ids(list_readings(seeded, f" {code} ", limit=10_000)) == expect
    for start_day, end_day in [(0, 1), (1, 4), (2, 5), (5, 9), (-2, 0)]:
        start, end = at(days=start_day), at(days=end_day)
        expect = [r[1] for r in recorded if start <= r[0] < end]
        assert ids(list_readings(seeded, None, start, end, limit=10_000)) == expect
        gen = [r[1] for r in recorded if r[2] == "GEN-1" and start <= r[0] < end]
        assert ids(list_readings(seeded, "GEN-1", start, end, limit=10_000)) == gen
    assert ids(list_readings(seeded, None, at(days=3), None, limit=10_000)) == [
        r[1] for r in recorded if r[0] >= at(days=3)
    ]
    assert ids(list_readings(seeded, None, None, at(days=1), limit=10_000)) == [
        r[1] for r in recorded if r[0] < at(days=1)
    ]
    for limit in (1, 2, 7, len(recorded), 10_000):
        assert ids(list_readings(seeded, limit=limit)) == [r[1] for r in recorded[:limit]]
    plus_two = timezone(timedelta(hours=2))  # offset bounds select the same rows
    shifted = list_readings(
        seeded, None, at(days=1).astimezone(plus_two), at(days=3).astimezone(plus_two)
    )
    assert ids(shifted) == [r[1] for r in recorded if at(days=1) <= r[0] < at(days=3)]
    assert snapshot(seeded) == before  # listing is a pure read
    refusals = [
        (("NOPE-1",), {}, "asset_not_found"),
        (("  ",), {}, "blank"),
        (("bad code!",), {}, "bad_code"),
        ((None,), {"limit": 0}, "bad_int"),
        (("NOPE-1", datetime(2026, 2, 2, 9, 0)), {}, "bad_time"),
        (("NOPE-1", at(days=3), at(days=3)), {}, "bad_window"),
        (("GEN-1", at(days=3), at(days=2)), {}, "bad_window"),
        *[(("GEN-1",), {"limit": bad}, "bad_int") for bad in (10_001, True, 2.5, 10**5000)],
        (("GEN-1", "2026-02-02T09:00:00Z"), {}, "bad_time"),
    ]
    for args, kwargs, code in refusals:
        with pytest.raises(KitwardError) as caught:
            list_readings(seeded, *args, **kwargs)
        assert caught.value.code == code and len(caught.value.message) < 200
    assert snapshot(seeded) == before


def model_usage(readings, rentals, start, end, threshold, current_meter):
    # readings: (id, moment, value, previous, delta, fuel); rentals: (id, customer, out, returned)
    baseline = [r for r in readings if r[1] < start]
    inside = [r for r in readings if start <= r[1] < end]
    if inside:
        opening = baseline[-1][2] if baseline else inside[0][3]
        closing = inside[-1][2]
    else:
        opening = closing = baseline[-1][2] if baseline else current_meter
    hours = closing - opening
    fuel = sum(r[5] for r in inside if r[5] is not None)
    anomalies, previous = [], baseline[-1] if baseline else None
    for rid, moment, value, _prev, delta, _fuel in inside:
        reasons = ["jump_over_threshold"] if delta > threshold else []
        elapsed = None
        if previous is not None:
            elapsed = int((moment - previous[1]).total_seconds())
            if delta * 3600 > elapsed:
                reasons.append("exceeds_elapsed")
        if reasons:
            anomalies.append(
                dict(
                    reading_id=rid,
                    recorded_at=stamp(moment),
                    meter_hours=value,
                    delta_hours=delta,
                    elapsed_seconds=elapsed,
                    reasons=reasons,
                )
            )
        previous = (rid, moment, value, _prev, delta, _fuel)
    overlaps = []
    for rental in sorted(rentals, key=lambda r: (r[2], r[0])):
        held_to = end if rental[3] is None else min(rental[3], end)
        seconds = int((held_to - max(rental[2], start)).total_seconds())
        if seconds > 0:
            overlaps.append((rental, seconds))
    total_seconds = sum(seconds for _, seconds in overlaps)
    attributed = [0] * len(overlaps)
    if overlaps and hours:
        exact = [Fraction(hours * seconds, total_seconds) for _, seconds in overlaps]
        attributed = [share.numerator // share.denominator for share in exact]
        order = sorted(range(len(overlaps)), key=lambda i: exact[i] - attributed[i], reverse=True)
        for index in order[: hours - sum(attributed)]:
            attributed[index] += 1
    return {
        "opening_meter_hours": opening,
        "closing_meter_hours": closing,
        "hours_used": hours,
        "readings": len(inside),
        "fuel_millilitres": fuel,
        "fuel_readings": sum(1 for r in inside if r[5] is not None),
        "fuel_millilitres_per_hour": round(fuel / hours, 2) if hours > 0 else None,
        "anomalies": anomalies,
        "unattributed_hours": hours - sum(attributed),
        "rentals": [
            dict(
                rental_id=rental[0],
                customer_code=rental[1],
                status="returned" if rental[3] else "out",
                checked_out_at=stamp(rental[2]),
                returned_at=stamp(rental[3]) if rental[3] else None,
                overlap_seconds=seconds,
                attributed_hours=attributed[index],
                share_percent=round(100 * seconds / total_seconds, 2),
            )
            for index, (rental, seconds) in enumerate(overlaps)
        ],
    }


def test_usage_report_matches_model_over_random_windows(seeded: Store, actor: str) -> None:
    rng = random.Random(99)
    seeded.connection.execute("UPDATE assets SET meter_hours=40 WHERE code='GEN-1'")
    readings, value, previous = [], 40, 40
    days = (-9, -4, 0, 1, 3, 6, 10, 15, 21, 30)
    for day, jump in zip(days, (26, 5, 0, 130, 26, 5, 0, 130, 26, 5), strict=True):
        value += jump
        fuel = rng.choice([None, 0, 7_500, 40_000])
        moment = at(days=day, hours=rng.choice([0, 3]))
        row = record_reading(
            seeded, actor, "GEN-1", value, at=moment, fuel_millilitres=fuel, source="fuel"
        )
        readings.append((int(row["id"]), moment, value, previous, jump, fuel))
        previous = value
    rentals: list[Any] = []
    specs = [
        (1, [1], 1, at(days=-3), at(days=2)),
        (2, [1, 3], 2, at(days=2), at(days=9)),
        (3, [1], 1, at(days=9), None),
        (4, [2], 2, at(days=0), at(days=20)),
        (5, [1], 2, at(days=-20), at(days=-13)),
        (6, [1], 1, at(days=12, hours=1), at(days=12, hours=2)),
    ]
    for rental_id, asset_ids, customer_id, out, returned in specs:
        insert_rental(seeded, rental_id, asset_ids, customer_id, out, returned)
        if 1 in asset_ids:  # multi-asset hire counts once; other-asset hire never
            rentals.append((rental_id, f"CUST-{customer_id}", out, returned))
    before = snapshot(seeded)
    seen = dict.fromkeys(["empty", "baseline", "anomaly", "rentals", "unattributed"], 0)
    windows = [(-12, -5), (-5, 0), (0, 7), (2, 12), (7, 31), (31, 40), (-12, 40), (4, 5)]
    windows += [(rng.randint(-12, 25), rng.randint(26, 40)) for _ in range(14)]
    for start_day, end_day in windows:
        start, end = at(days=start_day), at(days=end_day)
        threshold = rng.choice([0, 25, 100, 10_000])
        report = usage_report(seeded, "GEN-1", start, end, anomaly_threshold_hours=threshold)
        expect = model_usage(readings, rentals, start, end, threshold, value)
        for key, expected in expect.items():
            assert report[key] == expected, (start_day, end_day, threshold, key)
        assert report["asset_code"] == "GEN-1" and report["asset_status"] == "available"
        assert report["starts_at"] == stamp(start) and report["ends_at"] == stamp(end)
        assert report["anomaly_threshold_hours"] == threshold
        seen["empty"] += report["readings"] == 0
        seen["baseline"] += any(r[1] < start for r in readings)
        seen["anomaly"] += bool(report["anomalies"])
        seen["rentals"] += bool(report["rentals"])
        seen["unattributed"] += report["unattributed_hours"] > 0
    assert all(count > 0 for count in seen.values()), seen
    assert snapshot(seeded) == before  # reporting is a pure read
    seeded.connection.execute(  # later advance does not rewrite the window
        "UPDATE assets SET meter_hours=meter_hours+500, status='maintenance' WHERE code='GEN-1'"
    )
    report = usage_report(seeded, "GEN-1", START, at(days=7))
    expect = model_usage(readings, rentals, START, at(days=7), 100, value)
    assert report["hours_used"] == expect["hours_used"]
    assert report["asset_status"] == "maintenance"  # status is read at report time


def test_anomaly_boundaries_exact(seeded: Store, actor: str) -> None:
    record_reading(seeded, actor, "GEN-1", 0, at=at(days=-10))
    # threshold edge, elapsed edge, same-instant flat/jump, both rules
    values, days, hours = (
        (100, 201, 202, 204, 204, 205, 500),
        (0, 10, 10, 10, 10, 10, 10),
        (0, 0, 1, 2, 2, 2, 3),
    )
    points = list(zip(values, days, hours, strict=True))
    ids = []
    for v, d, h in points:
        ids.append(int(record_reading(seeded, actor, "GEN-1", v, at=at(days=d, hours=h))["id"]))
    report = usage_report(seeded, "GEN-1", START, at(days=11))
    got = [
        (r["reading_id"], r["delta_hours"], r["elapsed_seconds"], r["reasons"])
        for r in report["anomalies"]
    ]
    assert got == [
        (ids[1], 101, 10 * 86_400, ["jump_over_threshold"]),
        (ids[3], 2, 3600, ["exceeds_elapsed"]),
        (ids[5], 1, 0, ["exceeds_elapsed"]),
        (ids[6], 295, 3600, ["jump_over_threshold", "exceeds_elapsed"]),
    ]
    zero = usage_report(seeded, "GEN-1", START, at(days=11), anomaly_threshold_hours=0)
    assert [r["reading_id"] for r in zero["anomalies"]] == [ids[i] for i in (0, 1, 2, 3, 5, 6)]
    record_reading(seeded, actor, "DRILL-1", 50, at=START)  # no baseline
    assert usage_report(seeded, "DRILL-1", START, at(days=1))["anomalies"] == []
    strict = usage_report(seeded, "DRILL-1", START, at(days=1), anomaly_threshold_hours=49)
    assert [(r["delta_hours"], r["elapsed_seconds"]) for r in strict["anomalies"]] == [(50, None)]


def test_validation_precedence_and_boundaries(seeded: Store, actor: str) -> None:
    record_reading(seeded, actor, "GEN-1", 50, at=at(days=2))
    seeded.connection.execute("UPDATE assets SET status='retired' WHERE code='SAW-1'")
    before = snapshot(seeded)
    a, g = actor, "GEN-1"
    max_m, max_f = meter_log.MAX_METER_HOURS, meter_log.MAX_FUEL_MILLILITRES
    far = datetime(9999, 12, 31, 23, tzinfo=timezone(-timedelta(hours=2)))
    cases = [
        ("  ", g, {"meter": -1}, "blank"),
        ("x" * 121, g, {"meter": 60}, "too_long"),
        *[
            (a, g, {"meter": bad}, "bad_int")
            for bad in (True, 60.0, "60", None, -1, max_m + 1, 10**5000, -(10**5000))
        ],
        (a, g, {"meter": 60, "fuel": -1, "source": "guess"}, "bad_int"),
        (a, g, {"meter": 60, "fuel": max_f + 1}, "bad_int"),
        (a, g, {"meter": 60, "fuel": True}, "bad_int"),
        (a, g, {"meter": 60, "source": "guess", "note": 7}, "bad_choice"),
        *[
            (a, g, {"meter": 60, "source": bad}, "bad_choice")
            for bad in (" manual", "MANUAL", None)
        ],
        (a, g, {"meter": 60, "note": 7}, "bad_text"),
        (a, g, {"meter": 60, "note": None}, "bad_text"),
        (a, g, {"meter": 60, "at": at(days=3) + timedelta(microseconds=1)}, "bad_time"),
        *[
            (a, g, {"meter": 60, "at": datetime(2026, 2, 5, 9, tzinfo=tz)}, "bad_time")
            for tz in (OffsetlessTz(), BrokenTz(), WideTz())
        ],
        (a, g, {"meter": 60, "at": far}, "bad_time"),
        (a, g, {"meter": 60, "note": "x" * 501}, "too_long"),
        (a, "NOPE-1", {"meter": 60, "at": datetime(2026, 2, 5, 9, 0)}, "bad_time"),
        (a, "NOPE-1", {"meter": 60, "at": "2026-02-05T09:00:00Z"}, "bad_time"),
        (a, "  ", {"meter": 60}, "blank"),
        (a, "bad code!", {"meter": 60}, "bad_code"),
        (a, "NOPE-1", {"meter": 60}, "asset_not_found"),
        (a, "SAW-1", {"meter": 0}, "asset_retired"),
        (a, g, {"meter": 10, "at": at(days=1)}, "meter_reading_out_of_order"),
        (a, g, {"meter": 49}, "meter_backwards"),
    ]
    for who, code, overrides, expected in cases:
        kwargs: dict[str, Any] = {"at": at(days=3), **overrides}
        meter = kwargs.pop("meter")
        if "fuel" in kwargs:
            kwargs["fuel_millilitres"] = kwargs.pop("fuel")
        with pytest.raises(KitwardError) as caught:
            record_reading(seeded, who, code, meter, **kwargs)
        assert caught.value.code == expected, (who, code, overrides)
        assert len(caught.value.message) < 250
    assert snapshot(seeded) == before  # every refusal wrote nothing
    row = record_reading(
        seeded,
        "a" * 120,
        "DRILL-1",
        max_m,
        at=at(days=3),
        note="n" * 500,
        fuel_millilitres=max_f,
        source="other",
    )
    assert row["delta_hours"] == max_m
    for source in meter_log.READING_SOURCES:
        flat = record_reading(seeded, actor, "DRILL-1", max_m, at=at(days=4), source=source)
        assert flat["source"] == source and flat["delta_hours"] == 0
    plus_two = timezone(timedelta(hours=2))  # offset instant stored as UTC
    shifted = record_reading(seeded, actor, "GEN-2", 5, at=at(days=3).astimezone(plus_two))
    assert shifted["recorded_at"] == stamp(at(days=3))
    for threshold in (-1, True, 1.5):  # threshold judged before the asset
        with pytest.raises(KitwardError) as caught:
            usage_report(seeded, "NOPE-1", START, at(days=7), anomaly_threshold_hours=threshold)
        assert caught.value.code == "bad_int"
    with pytest.raises(KitwardError) as caught:
        usage_report(seeded, "NOPE-1", at(days=7), at(days=7))
    assert caught.value.code == "bad_window"
    bad_moment = datetime(2026, 2, 5, 9, tzinfo=OffsetlessTz())
    calls = [
        lambda: list_readings(seeded, starts_at=bad_moment),
        lambda: usage_report(seeded, g, bad_moment, at(days=7)),
    ]
    for call in calls:
        with pytest.raises(KitwardError) as caught:
            call()
        assert caught.value.code == "bad_time"


def test_cli_meter_record_and_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from conftest import run_cli_json, seed_cli

    db = str(tmp_path / "cli.db")
    seed_cli(db, capsys)

    def cli(*args: str) -> tuple[int, Any]:
        return run_cli_json(db, capsys, *args)

    args = (
        "meter",
        "record",
        "--asset",
        "DRILL-1",
        "--hours",
        "42",
        "--source",
        "fuel",
        "--at",
        "2026-02-03T09:00:00Z",
        "--fuel-millilitres",
        "9000",
        "--note",
        "site",
    )
    code, doc = cli(*args)
    assert code == 0 and doc["asset_code"] == "DRILL-1"
    assert (doc["previous_meter_hours"], doc["delta_hours"]) == (0, 42)
    assert doc["fuel_millilitres"] == 9000 and doc["source"] == "fuel"
    code, doc = cli(
        "meter", "record", "--asset", "DRILL-1", "--hours", "42", "--at", "2026-02-04T09:00:00Z"
    )
    assert code == 0 and doc["delta_hours"] == 0 and doc["fuel_millilitres"] is None
    code, doc = cli("meter", "list", "--asset", "DRILL-1")
    assert code == 0 and [r["meter_hours"] for r in doc] == [42, 42]
    for args in [
        ("meter", "list", "--from", "2026-02-04T09:00:00Z", "--to", "2026-02-05T09:00:00Z"),
        ("meter", "list", "--limit", "1"),
    ]:
        code, doc = cli(*args)
        assert code == 0 and len(doc) == 1
    backwards = (
        "meter",
        "record",
        "--asset",
        "DRILL-1",
        "--hours",
        "41",
        "--at",
        "2026-02-05T09:00:00Z",
    )
    refusals = [
        (backwards, 2, "meter_backwards"),
        (("meter", "record", "--asset", "NOPE-1", "--hours", "1"), 1, "asset_not_found"),
        (("meter", "list", "--asset", "NOPE-1"), 1, "asset_not_found"),
        (("meter", "list", "--limit", "0"), 2, "bad_int"),
    ]
    for args, exit_code, error in refusals:
        code, doc = cli(*args)
        assert code == exit_code and doc["error"] == error
