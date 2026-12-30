"""Property laws for fuel purchases, additions and consumption rates."""

# ruff: noqa: S311, B023, SIM905 -- seeded cases; closures in-loop

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    at,
    audit_count,
    cli_ok,
    insert_asset,
    raises_code,
    run_cli_json,
    seed_cli,
    seed_fleet,
)
from kitward import meter_log
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.fuel_tracking import MAX_PURCHASE_MILLILITRES as MAX_ML
from kitward.fuel_tracking import fuel_report as report
from kitward.fuel_tracking import list_purchases as listing_of
from kitward.fuel_tracking import record_purchase as buy
from kitward.store import Store

UTC = timezone.utc
START, END = at(), at(days=10)
MAX_CENTS, DAY = 10**14, timedelta(days=1)
ROW_KEYS = (
    "asset_code asset_status depot_code opening_meter_hours closing_meter_hours hours_used "
    "fuel_added_millilitres fuel_added_litres fuel_readings millilitres_per_meter_hour "
    "litres_per_meter_hour purchase_count purchased_millilitres purchased_litres "
    "purchase_cost_cents average_cost_per_litre_cents estimated_consumption_cost_cents "
    "cost_per_meter_hour_cents"
).split()


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def rounded(value: Fraction, places: int) -> float:
    """Half-up rounding from first principles (values here are >= 0)."""
    scaled = value * 10**places
    whole = scaled.numerator // scaled.denominator
    return float(Fraction(whole + (scaled - whole >= Fraction(1, 2)), 10**places))


def litres(millilitres: int) -> float:
    return float(Fraction(millilitres, 1000))


def per_hour(numerator: int, hours: int, places: int) -> float | None:
    return None if hours <= 0 else rounded(Fraction(numerator, hours), places)


def read(store, actor, code, meter, when, fuel=None):  # type: ignore[no-untyped-def]
    return meter_log.record_reading(store, actor, code, meter, at=when, fuel_millilitres=fuel)


def expected_row(code, depot, readings, purchases, threshold):  # type: ignore[no-untyped-def]
    """(Row values in ROW_KEYS order, anomaly kinds), or None when excluded."""
    inside = [r for r in readings if START <= r["at"] < END]
    bought = [p for p in purchases if START <= p["at"] < END]
    if not inside and not bought:
        return None
    baseline = [r for r in readings if r["at"] < START]
    opening = baseline[-1]["meter"] if baseline else inside[0]["previous"] if inside else None
    closing = inside[-1]["meter"] if inside else None
    hours = closing - opening if inside else 0
    added = sum(r["fuel"] for r in inside if r["fuel"] is not None)
    missing = sum(1 for r in inside if r["fuel"] is None)
    bought_ml = sum(p["ml"] for p in bought)
    bought_cost = sum(p["cost"] for p in bought)
    estimated = int(rounded(Fraction(added * bought_cost, bought_ml), 0)) if bought_ml else None
    checks = [(added > 0 and hours == 0, "fuel_without_hours")]
    checks += [(bought_ml > 0 and added == 0, "purchases_without_additions")]
    checks += [(added > 0 and bought_ml == 0, "additions_without_purchases")]
    checks += [(hours > 0 and added > threshold * hours, "consumption_over_threshold")]
    kinds = [kind for flagged, kind in checks if flagged]
    previous = baseline[-1] if baseline else None
    for reading in inside:
        if previous is not None:
            elapsed = int((reading["at"] - previous["at"]).total_seconds())
            if reading["delta"] * 3600 > elapsed:
                kinds.append("exceeds_elapsed")
        previous = reading
    if hours > 0 and missing:
        kinds.append("missing_fuel_figures")
    status = "available" if inside else None
    values = [code, status, depot if inside else None, opening if inside else None, closing]
    values += [hours, added, litres(added), sum(1 for r in inside if r["fuel"] is not None)]
    values += [per_hour(added, hours, 2), per_hour(added, hours * 1000, 5), len(bought)]
    values += [bought_ml, litres(bought_ml), bought_cost]
    values += [per_hour(bought_cost * 1000, bought_ml, 2), estimated]
    values += [per_hour(estimated, hours, 2) if estimated is not None else None]
    return tuple(values), kinds


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_fleet(store)
    return store


def test_seeded_fleet_report_and_listing_match_the_model(seeded: Store, actor: str) -> None:
    rng = random.Random(20260202)
    r = rng.randint
    fleet = [("GEN-1", "NORTH"), ("GEN-2", "NORTH"), ("DRILL-1", "SOUTH"), ("SAW-1", "SOUTH")]
    for index in (5, 6):
        insert_asset(seeded, f"FUEL-{index}", 1 if index % 2 else 2, 1)
        fleet.append((f"FUEL-{index}", "NORTH" if index % 2 else "SOUTH"))
    hour = timedelta(hours=1)
    shapes = [  # per asset: readings (offset, delta, fuel), purchases (offset, ml, cost)
        [
            [(DAY, 4, r(20000, 30000)), (3 * DAY, 6, None)],
            [(5 * hour, 30000, r(4000, 5000)), (2 * DAY, 10000, 0)],
        ],
        ([], [(DAY, r(5000, 15000), r(0, 3000))]),
        ([(DAY, 0, r(1000, 9000)), (2 * DAY, 0, 0)], []),
        ([(hour, 60, r(1000, 9000)), (3 * DAY, 5, None)], [(DAY, 20000, r(2000, 4000))]),
        ([(2 * DAY, 12, 0)], [(DAY, 9000, r(900, 2000))]),
        [
            [(2 * DAY, 8, r(4000, 12000))],
            [(10 * DAY, 9000, 1500), (-timedelta(seconds=1), 9000, 1500)],
        ],
    ]
    model: dict[str, dict[str, list[dict[str, Any]]]] = {}
    pending: list[tuple[str, dict[str, Any]]] = []
    for index, (code, _depot) in enumerate(fleet):
        meter = r(0, 500)
        seeded.connection.execute("UPDATE assets SET meter_hours = ? WHERE code = ?", (meter, code))
        readings: list[dict[str, Any]] = []
        purchases: list[dict[str, Any]] = []
        model[code] = {"readings": readings, "purchases": purchases}

        def reading(when: datetime, delta: int, fuel: int | None) -> None:
            nonlocal meter
            row = read(seeded, actor, code, meter + delta, when, fuel)
            keys = "id at meter previous delta fuel".split()
            values = (row["id"], when, meter + delta, meter, delta, fuel)
            readings.append(dict(zip(keys, values, strict=True)))
            meter += delta

        if index != 1:  # every shape but purchase-only has a baseline
            reading(START - 2 * DAY, r(0, 10), r(0, 9000))
        for offset, delta, fuel in shapes[index][0]:
            reading(START + offset, delta, fuel)
        for offset, ml, cost in shapes[index][1]:
            entry = {"at": START + offset, "ml": ml, "cost": cost}
            purchases.append(entry)
            pending.append((code, entry))
    rng.shuffle(pending)  # recorded out of bought order on purpose
    for code, entry in pending:
        made = buy(seeded, actor, code, entry["ml"], entry["cost"], at=entry["at"])
        entry["id"], entry["code"] = made["id"], code
    before, threshold = audit_count(seeded), 900
    result = report(seeded, START, END, max_millilitres_per_hour=threshold)
    expected = {}
    for code, depot in fleet:
        modelled = expected_row(code, depot, model[code]["readings"], model[code]["purchases"], 900)
        assert modelled is not None
        expected[code] = modelled
    assert [row["asset_code"] for row in result["assets"]] == sorted(expected)
    for row in result["assets"]:
        values, kinds = expected[row["asset_code"]]
        assert tuple(row[key] for key in ROW_KEYS) == values
        assert [a["kind"] for a in row["anomalies"]] == kinds
    rows, totals = result["assets"], result["totals"]
    assert (result["starts_at"], result["ends_at"]) == (stamp(START), stamp(END))
    assert result["asset_count"] == len(rows)
    assert result["anomaly_count"] == sum(len(row["anomalies"]) for row in rows)
    assert result["unreadable_records"] == 0
    hours = sum(row["hours_used"] for row in rows)
    added = sum(row["fuel_added_millilitres"] for row in rows)
    bought_ml = sum(row["purchased_millilitres"] for row in rows)
    bought_cost = sum(row["purchase_cost_cents"] for row in rows)
    assert (totals["hours_used"], totals["fuel_added_millilitres"]) == (hours, added)
    assert totals["fuel_added_litres"] == litres(added)
    assert totals["millilitres_per_meter_hour"] == per_hour(added, hours, 2)
    assert totals["litres_per_meter_hour"] == per_hour(added, hours * 1000, 5)
    assert totals["purchase_count"] == sum(row["purchase_count"] for row in rows)
    assert totals["purchased_millilitres"] == bought_ml
    assert totals["purchased_litres"] == litres(bought_ml)
    assert totals["purchase_cost_cents"] == bought_cost
    assert totals["average_cost_per_litre_cents"] == per_hour(bought_cost * 1000, bought_ml, 2)
    estimates = [r["estimated_consumption_cost_cents"] for r in rows]
    assert totals["estimated_consumption_cost_cents"] == sum(v for v in estimates if v is not None)
    kinds = {"fuel_without_hours", "purchases_without_additions", "additions_without_purchases"}
    kinds |= {"consumption_over_threshold", "exceeds_elapsed", "missing_fuel_figures"}
    assert {a["kind"] for row in rows for a in row["anomalies"]} == kinds
    for code, _depot in fleet:  # named reports agree with the fleet rows
        named = report(seeded, START, END, code, max_millilitres_per_hour=900)
        assert tuple(named["assets"][0][key] for key in ROW_KEYS) == expected[code][0]
    listing = listing_of(seeded, START, END)
    inside = [p for _c, p in pending if START <= p["at"] < END]
    inside.sort(key=lambda p: (p["at"], p["id"]))
    assert listing["count"] == len(inside)
    assert listing["millilitres"] == sum(p["ml"] for p in inside)
    assert listing["total_cost_cents"] == sum(p["cost"] for p in inside)
    shown_ids = [(p["id"], p["asset_code"]) for p in listing["purchases"]]
    assert shown_ids == [(p["id"], p["code"]) for p in inside]
    for shown, entry in zip(listing["purchases"], inside, strict=True):
        assert shown["litres"] == litres(entry["ml"])
        assert shown["cost_per_litre_cents"] == per_hour(entry["cost"] * 1000, entry["ml"], 2)
        assert (shown["bought_at"], shown["recorded_by"]) == (stamp(entry["at"]), actor)
    only = listing_of(seeded, START, END, " GEN-1 ")
    assert (only["count"], only["millilitres"]) == (2, 40000)
    assert report(seeded, START, END, max_millilitres_per_hour=900) == result
    assert audit_count(seeded) == before  # both reads are pure


def test_purchase_recording_law(seeded: Store, actor: str) -> None:
    rng = random.Random(4242)
    depots = {"GEN-1": "NORTH", "GEN-2": "NORTH", "DRILL-1": "SOUTH", "SAW-1": "SOUTH"}
    ids = []
    for _case in range(60):
        code = rng.choice(list(depots))
        ml = rng.choice([1, 999, 1000, 12345, rng.randint(1, 90000)])
        cost = rng.choice([0, 1, 99, rng.randint(0, 200000)])
        offset = timezone(timedelta(hours=rng.choice([-5, 0, 2, 9])))
        when = START + timedelta(days=rng.randint(0, 9), seconds=rng.randint(0, 86399))
        supplier = rng.choice(["", "  Depot Fuel ", "Ünïcode\nFuels", "=formula"])
        made = buy(
            seeded,
            f" {actor} ",
            f" {code} ",
            ml,
            cost,
            at=when.astimezone(offset),
            supplier=supplier,
            note=" note ",
        )
        assert (made["asset_code"], made["depot_code"]) == (code, depots[code])
        assert (made["millilitres"], made["litres"]) == (ml, litres(ml))
        assert made["total_cost_cents"] == cost
        assert made["cost_per_litre_cents"] == per_hour(cost * 1000, ml, 2)
        assert (made["bought_at"], made["supplier"]) == (stamp(when), supplier.strip())
        assert (made["note"], made["recorded_by"]) == ("note", actor)
        ids.append(made["id"])
        detail = seeded.fetch_one("SELECT * FROM audit_log WHERE id = ?", (made["id"],))
        assert detail is not None
        assert (detail["actor"], detail["action"]) == (actor, "fuel.purchase")
        assert detail["entity"] == "asset"
        stored = json.loads(detail["detail"])
        assert (stored["millilitres"], stored["total_cost_cents"]) == (ml, cost)
        assert (stored["bought_at"], stored["supplier"]) == (stamp(when), supplier.strip())
        assert stored["note"] == "note"
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
    buy(seeded, actor, "GEN-1", 1000, 100, at="2026-02-02T11:00:00+02:00")  # offset text
    buy(seeded, actor, "GEN-1", 2000, 100, at=END)
    listing = listing_of(seeded, START, END, "GEN-1")
    assert listing["purchases"][0]["bought_at"] == stamp(START)
    assert all(p["bought_at"] < stamp(END) for p in listing["purchases"])


def test_window_partition_and_baseline_law(seeded: Store, actor: str) -> None:
    seeded.connection.execute("UPDATE assets SET meter_hours = 100 WHERE code = 'GEN-1'")
    read(seeded, actor, "GEN-1", 100, START - 3 * DAY)
    read(seeded, actor, "GEN-1", 105, START - DAY)
    # External advance after the baseline still counts in this window.
    seeded.connection.execute("UPDATE assets SET meter_hours = 112 WHERE code = 'GEN-1'")
    read(seeded, actor, "GEN-1", 120, at(days=2), 8000)
    split = at(days=5)
    read(seeded, actor, "GEN-1", 120, split, 1000)
    read(seeded, actor, "GEN-1", 135, at(days=8), 7000)
    read(seeded, actor, "GEN-1", 140, END, 9999)
    for when, ml, cost in ((START, 10000, 1500), (split, 5000, 800), (END, 7000, 900)):
        buy(seeded, actor, "GEN-1", ml, cost, at=when)
    whole = report(seeded, START, END, "GEN-1")["assets"][0]
    assert (whole["opening_meter_hours"], whole["closing_meter_hours"]) == (105, 135)
    assert (whole["hours_used"], whole["fuel_added_millilitres"]) == (30, 16000)
    first = report(seeded, START, split, "GEN-1")["assets"][0]
    second = report(seeded, split, END, "GEN-1")["assets"][0]
    fields = "hours_used fuel_added_millilitres purchase_count purchased_millilitres"
    for field in [*fields.split(), "purchase_cost_cents"]:
        assert first[field] + second[field] == whole[field], field
    shifted = report(seeded, "2026-02-02T11:00:00+02:00", "2026-02-12T04:00:00-05:00", "GEN-1")
    assert shifted["assets"] == [whole]
    assert (shifted["starts_at"], shifted["ends_at"]) == (stamp(START), stamp(END))
    idle = report(seeded, at(days=30), at(days=40), "GEN-2")
    assert idle["asset_count"] == 1
    row = idle["assets"][0]
    assert (row["opening_meter_hours"], row["closing_meter_hours"]) == (0, 0)
    assert (row["depot_code"], row["anomalies"]) == ("NORTH", [])


def test_anomaly_threshold_and_clock_boundaries(seeded: Store, actor: str) -> None:
    def setup(code: str, meter: int) -> None:
        seeded.connection.execute("UPDATE assets SET meter_hours = ? WHERE code = ?", (meter, code))

    setup("GEN-1", 0)
    read(seeded, actor, "GEN-1", 10, at(days=1), 10000)
    buy(seeded, actor, "GEN-1", 10000, 1000, at=at(days=1))
    at_limit = report(seeded, START, END, "GEN-1", max_millilitres_per_hour=1000)
    assert at_limit["assets"][0]["anomalies"] == []  # exactly at the rate is allowed
    over = report(seeded, START, END, "GEN-1", max_millilitres_per_hour=999)
    anomaly = over["assets"][0]["anomalies"][0]
    assert anomaly["kind"] == "consumption_over_threshold"
    assert anomaly["millilitres_per_meter_hour"] == 1000.0
    assert anomaly["max_millilitres_per_hour"] == 999
    assert len(over["assets"][0]["anomalies"]) == 1
    setup("GEN-2", 0)
    read(seeded, actor, "GEN-2", 0, START)
    read(seeded, actor, "GEN-2", 24, at(days=1), 100)  # 24 meter hours in 24 clock hours
    read(seeded, actor, "GEN-2", 49, at(days=2), 100)  # one more than the clock allowed
    read(seeded, actor, "GEN-2", 50, at(days=2), 100)  # same instant, meter moved
    clock = report(seeded, START, END, "GEN-2")["assets"][0]
    flagged = [a for a in clock["anomalies"] if a["kind"] == "exceeds_elapsed"]
    assert [(a["delta_hours"], a["elapsed_seconds"]) for a in flagged] == [(25, 86400), (1, 0)]
    setup("DRILL-1", 0)  # a first reading with no baseline is not clock-judged
    read(seeded, actor, "DRILL-1", 500, at(hours=1), 100)
    first = report(seeded, START, END, "DRILL-1")["assets"][0]
    assert [a["kind"] for a in first["anomalies"]] == ["additions_without_purchases"]
    setup("SAW-1", 10)  # missing figures named only when hours moved; zero is a figure
    read(seeded, actor, "SAW-1", 10, at(days=1))
    read(seeded, actor, "SAW-1", 10, at(days=2), 0)
    still = report(seeded, START, END, "SAW-1")
    assert still["assets"][0]["anomalies"] == [] and still["assets"][0]["fuel_readings"] == 1
    assert still["assets"][0]["millilitres_per_meter_hour"] is None
    assert still["totals"]["estimated_consumption_cost_cents"] is None
    buy(seeded, actor, "SAW-1", 5000, 700, at=at(days=1))
    bought = report(seeded, START, END, "SAW-1")
    assert bought["assets"][0]["estimated_consumption_cost_cents"] == 0
    assert bought["assets"][0]["cost_per_meter_hour_cents"] is None
    assert bought["totals"]["estimated_consumption_cost_cents"] == 0


def test_validation_precedence_and_boundaries(seeded: Store, actor: str) -> None:
    before = audit_count(seeded)

    def refuse(code: str, call: Any, error: type[Exception] = ValidationError) -> None:
        with raises_code(error, code) as caught:
            call()
        assert len(str(caught.value)) < 300

    # Order: actor, volume, cost, instant, supplier, note, asset, status.
    cases = [
        ("blank", lambda: buy(seeded, " ", "NOPE-1", 0, -1)),
        ("too_long", lambda: buy(seeded, "x" * 121, "GEN-1", 1000, 100)),
        ("bad_int", lambda: buy(seeded, actor, "NOPE-1", 0, -1)),
        ("bad_money", lambda: buy(seeded, actor, "NOPE-1", 1000, -1, at="junk")),
        ("bad_time", lambda: buy(seeded, actor, "NOPE-1", 1000, 100, at="junk", supplier=7)),
        ("bad_text", lambda: buy(seeded, actor, "NOPE-1", 1000, 100, supplier=7, note=7)),
        ("bad_text", lambda: buy(seeded, actor, "NOPE-1", 1000, 100, note=7)),
        ("blank", lambda: buy(seeded, actor, "  ", 1000, 100)),
        ("bad_code", lambda: buy(seeded, actor, "GEN 1", 1000, 100)),
        ("too_long", lambda: buy(seeded, actor, "GEN-1", 1000, 100, supplier="x" * 501)),
        ("too_long", lambda: buy(seeded, actor, "GEN-1", 1000, 100, note="x" * 501)),
    ]
    for code, call in cases:
        refuse(code, call)
    refuse("asset_not_found", lambda: buy(seeded, actor, "NOPE-1", 1000, 100), NotFoundError)
    for bad_ml in (True, 1.5, "1000", 0, -1, MAX_ML + 1, 10**5000, -(10**5000)):
        refuse("bad_int", lambda ml=bad_ml: buy(seeded, actor, "GEN-1", ml, 100))
    for bad_cost in (True, 1.5, "100", -1, MAX_CENTS + 1, 10**5000, -(10**5000)):
        refuse("bad_money", lambda c=bad_cost: buy(seeded, actor, "GEN-1", 1000, c))
    bad_times = [at(days=1).replace(tzinfo=None), at(days=1, seconds=0.5), 20260202, "2026-02-02"]
    bad_times += [at(days=1).replace(tzinfo=tz) for tz in (OffsetlessTz(), BrokenTz(), WideTz())]
    bad_times += ["2026-02-03T09:00:00.5Z", "9999-12-31T23:00:00-05:00"]
    bad_times += [datetime(9999, 12, 31, 23, tzinfo=timezone(timedelta(hours=-5)))]
    for bad_at in bad_times:
        refuse("bad_time", lambda w=bad_at: buy(seeded, actor, "GEN-1", 1000, 100, at=w))
        refuse("bad_time", lambda w=bad_at: report(seeded, w, END))
    for status in ("retired", "lost"):
        seeded.connection.execute("UPDATE assets SET status = ? WHERE code = 'GEN-1'", (status,))
        refuse(f"asset_{status}", lambda: buy(seeded, actor, "GEN-1", 1000, 100))
    seeded.connection.execute("UPDATE assets SET status = 'available' WHERE code = 'GEN-1'")
    assert audit_count(seeded) == before
    made = buy(
        seeded, "x" * 120, "GEN-1", MAX_ML, MAX_CENTS, at=START, supplier="y" * 500, note="z" * 500
    )
    assert (made["litres"], made["millilitres"]) == (100000.0, MAX_ML)
    seeded.connection.execute("UPDATE assets SET status = 'maintenance' WHERE code = 'GEN-2'")
    assert buy(seeded, actor, "GEN-2", 1, 0, at=START)["cost_per_litre_cents"] == 0.0
    # Report/list order: window, then threshold, then the named asset.
    refuse("bad_time", lambda: report(seeded, "junk", "also junk"))
    refuse("bad_window", lambda: report(seeded, END, START, "NOPE-1"))
    refuse("bad_window", lambda: listing_of(seeded, START, START))
    for bad in (0, -1, True, 1.5, "900"):
        call = partial(report, seeded, START, END, "NOPE-1", max_millilitres_per_hour=bad)
        refuse("bad_int", call)
    refuse("asset_not_found", lambda: report(seeded, START, END, "NOPE-1"), NotFoundError)
    refuse("asset_not_found", lambda: listing_of(seeded, START, END, "NOPE-1"), NotFoundError)


def test_corrupt_markers_counted_never_guessed(seeded: Store, actor: str) -> None:
    buy(seeded, actor, "GEN-1", 10000, 1500, at=at(days=1))
    readable = [
        {"millilitres": 5000, "total_cost_cents": 600, "bought_at": stamp(at(days=2))},
        {  # extra fields and an offset instant still read exactly
            "millilitres": MAX_ML + 1,
            "total_cost_cents": MAX_CENTS + 1,
            "supplier": "S",
            "bought_at": "2026-02-04T11:00:00+02:00",
            "note": "N",
            "extra": True,
        },
        {"millilitres": 1000, "total_cost_cents": 0, "bought_at": stamp(END)},
    ]
    good = {"millilitres": 1000, "total_cost_cents": 1, "bought_at": stamp(at(days=1))}
    missing = {k: v for k, v in good.items() if k != "millilitres"}
    unreadable: list[Any] = ["not json", "[1, 2]", '"text"', "null", missing]
    unreadable += [{**good, "millilitres": v} for v in (True, 1.5, "1000", 0, -5)]
    unreadable += [{**good, "total_cost_cents": v} for v in (True, 1.5, -1)]
    unreadable += [{**good, "bought_at": v} for v in (20260203, "junk", "2026-02-03T09:00:00")]

    def marker(
        detail: Any, entity_id: int = 1, action: str = "fuel.purchase", entity: str = "asset"
    ) -> None:
        text = detail if isinstance(detail, str) else json.dumps(detail)
        sql = "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        sql += "VALUES ('tester', ?, ?, ?, ?, ?)"
        values = (action, entity, entity_id, text, stamp(at(days=1)))
        seeded.connection.execute(sql, values)

    for detail in readable + unreadable:
        marker(detail)
    marker("not json", entity_id=2)
    marker("not json", action="meter_reading.record")  # not fuel records below
    marker("not json", entity="customer")
    marker("not json", entity_id=9999)
    listing = listing_of(seeded, START, END)
    assert (listing["unreadable_records"], listing["count"]) == (len(unreadable) + 1, 3)
    assert listing["millilitres"] == 10000 + 5000 + MAX_ML + 1
    assert listing["total_cost_cents"] == 1500 + 600 + MAX_CENTS + 1
    assert (listing["purchases"][1]["supplier"], listing["purchases"][1]["note"]) == ("", "")
    assert listing["purchases"][2]["bought_at"] == stamp(at(days=2))
    result = report(seeded, START, END)
    assert result["unreadable_records"] == len(unreadable) + 1
    assert result["totals"]["purchased_millilitres"] == listing["millilitres"]
    # Unreadable markers have no readable date; a filter narrows the count.
    later = listing_of(seeded, at(days=30), at(days=40))
    assert (later["count"], later["unreadable_records"]) == (0, len(unreadable) + 1)
    only_gen2 = listing_of(seeded, START, END, "GEN-2")
    assert (only_gen2["count"], only_gen2["unreadable_records"]) == (0, 1)


def test_current_register_and_retirement_law(seeded: Store, actor: str) -> None:
    seeded.connection.execute("UPDATE assets SET meter_hours = 40 WHERE code = 'GEN-1'")
    read(seeded, actor, "GEN-1", 55, at(days=1), 9000)
    buy(seeded, actor, "GEN-1", 12000, 1800, at=at(days=1))
    buy(seeded, actor, "GEN-2", 8000, 1000, at=at(days=1))
    sql = "UPDATE assets SET code = 'GEN-9', depot_id = 2, status = 'retired' WHERE code = 'GEN-1'"
    seeded.connection.execute(sql)
    seeded.connection.execute("UPDATE assets SET code = 'GEN-8' WHERE code = 'GEN-2'")
    rows = {row["asset_code"]: row for row in report(seeded, START, END)["assets"]}
    assert (rows["GEN-9"]["depot_code"], rows["GEN-9"]["asset_status"]) == ("SOUTH", "retired")
    assert rows["GEN-9"]["hours_used"] == 15
    # A purchase-only row carries no register snapshot beside its code.
    assert (rows["GEN-8"]["asset_status"], rows["GEN-8"]["depot_code"]) == (None, None)
    listing = listing_of(seeded, START, END)
    assert [p["asset_code"] for p in listing["purchases"]] == ["GEN-9", "GEN-8"]
    with raises_code(NotFoundError, "asset_not_found"):
        report(seeded, START, END, "GEN-1")
    before = audit_count(seeded)
    with raises_code(ValidationError, "asset_retired"):
        buy(seeded, actor, "GEN-9", 1000, 100, at=at(days=2))
    with raises_code(StateError, "asset_retired"):
        read(seeded, actor, "GEN-9", 56, at(days=2))
    assert audit_count(seeded) == before


def test_cli_fuel_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    run, ok = partial(run_cli_json, db, capsys), partial(cli_ok, db, capsys)
    window = ("--from", "2026-02-02T09:00:00Z", "--to", "2026-02-12T09:00:00Z")
    args = ("fuel", "purchase", "DRILL-1", "--millilitres", "12000", "--cost", "180.00")
    made = ok(*args, "--at", "2026-02-03T09:00:00Z", "--supplier", "Depot Fuel")
    assert (made["total_cost_cents"], made["cost_per_litre_cents"]) == (18000, 1500.0)
    args = ("meter", "record", "--asset", "DRILL-1", "--hours", "10")
    ok(*args, "--at", "2026-02-04T09:00:00Z", "--fuel-millilitres", "10000")
    status, result = run("fuel", "report", *window)
    assert status == 0 and result["anomaly_count"] == 0
    assert result["assets"][0]["millilitres_per_meter_hour"] == 1000.0
    assert result["assets"][0]["estimated_consumption_cost_cents"] == 15000
    status, flagged = run("fuel", "report", *window, "--max-ml-per-hour", "999")
    assert status == 1 and flagged["anomaly_count"] == 1
    listing = ok("fuel", "purchases", *window, "--asset", "DRILL-1")
    assert (listing["count"], listing["millilitres"]) == (1, 12000)
    status, document = run("fuel", "purchase", "NOPE-1", "--millilitres", "1000", "--cost", "1.00")
    assert (status, document["error"]) == (1, "asset_not_found")
    status, document = run("fuel", "purchase", "DRILL-1", "--millilitres", "0", "--cost", "1.00")
    assert (status, document["error"]) == (2, "bad_int")
    status, document = run("fuel", "report", "--from", window[3], "--to", window[1])
    assert (status, document["error"]) == (2, "bad_window")
