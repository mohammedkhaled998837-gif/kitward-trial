"""Property laws for the committed occupancy forecast: Monday weeks,
depot/category cells, gross booked and maintenance asset-days against
merged occupied time, peak concurrent lines, and capacity-weighted
rollups. A rich seeded fleet is checked whole-dict against a
first-principles model across random anchors, horizons and filters,
then exact status bands, clipping, validation, register and CLI law.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    run_cli_json,
)
from kitward import occupancy_forecast as occ
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
DAY, WEEK = timedelta(days=1), timedelta(days=7)
BASE = datetime(2026, 3, 2, tzinfo=UTC)  # a Monday
WEEK_SECONDS = 7 * 24 * 60 * 60
RANK = {"ok": 0, "tight": 1, "full": 2, "overbooked": 3}
World = dict[str, Any]  # depots/categories/assets/lines/orders, see build_world
def stamp(when: datetime) -> str: return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def rounded(value: Fraction, places: int) -> float:
    scaled = value * 10 ** places  # half-up, ties away from zero
    whole = (scaled + Fraction(1, 2)).__floor__() if scaled >= 0 else \
        -((-scaled + Fraction(1, 2)).__floor__())
    return whole / 10 ** places
def days(seconds: int) -> float:
    return rounded(Fraction(seconds, 86400), 4)
def percent(part: int, whole: int) -> float | None:
    return None if whole <= 0 else rounded(Fraction(part * 100, whole), 2)
def merged(intervals: list[tuple[datetime, datetime]]) -> int:
    total, start, end = 0, None, None
    for lo, hi in sorted(intervals):
        if start is None or end is None or lo > end:
            if start is not None and end is not None:
                total += int((end - start).total_seconds())
            start, end = lo, hi
        elif hi > end:
            end = hi
    return total + (int((end - start).total_seconds()) if start and end else 0)
def peak(intervals: list[tuple[datetime, datetime]]) -> int:
    events = sorted([(lo, 1) for lo, _ in intervals] + [(hi, -1) for _, hi in intervals],
                    key=lambda event: (event[0], event[1]))  # ends before starts
    live = best = 0
    for _moment, delta in events:
        best = max(best, live := live + delta)
    return best
def status(occupied: int, fleet: int, peak_booked: int) -> str:
    capacity = fleet * WEEK_SECONDS
    return ("overbooked" if peak_booked > fleet or occupied > capacity
            else "full" if capacity and occupied * 100 >= 95 * capacity
            else "tight" if capacity and occupied * 100 >= 85 * capacity else "ok")
def model_report(world: World, as_of: datetime, horizon: int, depot_code: str | None = None,
                 category_code: str | None = None) -> dict[str, Any]:
    anchor = as_of.astimezone(UTC)
    start = (anchor - timedelta(days=anchor.weekday())).replace(hour=0, minute=0, second=0)
    end = start + horizon * WEEK
    depots = [d for d in sorted(world["depots"]) if depot_code is None or d[0] == depot_code]
    categories = [c for c in sorted(world["categories"])
                  if category_code is None or c[0] == category_code]
    depot_codes, category_codes = {d[0] for d in depots}, {c[0] for c in categories}
    assets = {a[0]: a for a in world["assets"]
              if a[1] in depot_codes and a[2] in category_codes}
    weeks: dict[tuple[str, str], list[dict[str, Any]]] = {}
    scoped: dict[str, list[tuple[datetime, datetime]]] = {}
    def blank() -> dict[str, Any]:
        return {"lines": 0, "booked": 0, "orders": 0, "maint": 0, "by_asset": {}, "pieces": []}
    def load(entries: list[tuple[str, datetime, datetime, str]], wanted: tuple[str, ...],
             maintenance: bool) -> None:
        for code, lo, hi, state in entries:
            if state not in wanted or code not in assets:
                continue
            lo, hi = max(lo, start), min(hi, end)
            if lo >= hi:
                continue
            cell = (assets[code][1], assets[code][2])
            cell_weeks = weeks.setdefault(cell, [blank() for _ in range(horizon)])
            for index in range(horizon):
                week_start = start + index * WEEK
                piece = (max(lo, week_start), min(hi, week_start + WEEK))
                seconds = int((piece[1] - piece[0]).total_seconds())
                if seconds <= 0:
                    continue
                week = cell_weeks[index]
                week["by_asset"].setdefault(code, []).append(piece)
                if maintenance:
                    week["orders"], week["maint"] = week["orders"] + 1, week["maint"] + seconds
                else:
                    week["lines"], week["booked"] = week["lines"] + 1, week["booked"] + seconds
                    week["pieces"].append(piece)
                    for scope in (f"depot:{cell[0]}", f"category:{cell[1]}", "all"):
                        scoped.setdefault(scope, []).append(piece)
    load(world["lines"], ("confirmed", "fulfilled"), False)
    load(world["orders"], ("scheduled", "in_progress"), True)
    cells, exact = [], {}
    for depot in depots:
        for category in categories:
            cell = (depot[0], category[0])
            members = [a for a in assets.values() if (a[1], a[2]) == cell]
            if not members and cell not in weeks:
                continue
            counts = {state: sum(1 for a in members if a[3] == state)
                      for state in ("available", "maintenance", "retired", "lost")}
            fleet = counts["available"] + counts["maintenance"]
            cell_weeks = weeks.get(cell) or [blank() for _ in range(horizon)]
            rows, occupied_total = [], 0
            for index, week in enumerate(cell_weeks):
                occupied = sum(merged(v) for v in week["by_asset"].values())
                occupied_total += occupied
                capacity = fleet * WEEK_SECONDS
                week_peak = peak(week["pieces"])
                rows.append({
                    "week_start": stamp(start + index * WEEK),
                    "week_end": stamp(start + (index + 1) * WEEK),
                    "reservation_lines": week["lines"], "booked_seconds": week["booked"],
                    "booked_asset_days": days(week["booked"]),
                    "average_assets_booked": rounded(Fraction(week["booked"], WEEK_SECONDS), 4),
                    "booked_percent": percent(week["booked"], capacity),
                    "maintenance_orders": week["orders"], "maintenance_seconds": week["maint"],
                    "maintenance_asset_days": days(week["maint"]),
                    "occupied_seconds": occupied, "occupied_asset_days": days(occupied),
                    "overlap_seconds": week["booked"] + week["maint"] - occupied,
                    "occupancy_percent": percent(occupied, capacity),
                    "free_asset_days": days(capacity - occupied),
                    "peak_concurrent_booked": week_peak,
                    "peak_booked_percent": percent(week_peak, fleet),
                    "status": status(occupied, fleet, week_peak)})
            booked = sum(w["booked"] for w in cell_weeks)
            maint = sum(w["maint"] for w in cell_weeks)
            peak_week = max(rows, key=lambda row: row["occupied_seconds"])
            statuses = [row["status"] for row in rows]
            exact[cell] = (fleet, booked, maint, occupied_total)
            cells.append({
                "depot_code": depot[0], "depot_name": depot[1], "depot_active": depot[2],
                "category_code": category[0], "category_name": category[1], "fleet_size": fleet,
                "available_assets": counts["available"],
                "maintenance_assets": counts["maintenance"], "retired_assets": counts["retired"],
                "lost_assets": counts["lost"], "weeks": rows,
                "booked_asset_days": days(booked), "maintenance_asset_days": days(maint),
                "occupied_asset_days": days(occupied_total),
                "average_occupancy_percent": percent(occupied_total,
                                                     fleet * horizon * WEEK_SECONDS),
                "peak_occupancy_percent": peak_week["occupancy_percent"],
                "peak_week_start": peak_week["week_start"] if occupied_total else None,
                "peak_concurrent_booked": max(r["peak_concurrent_booked"] for r in rows),
                "overbooked_weeks": statuses.count("overbooked"),
                "full_weeks": statuses.count("full"), "tight_weeks": statuses.count("tight"),
                "status": max(statuses, key=lambda s: RANK[s])})
    def rollup(selected: list[dict[str, Any]], scope: str) -> dict[str, Any]:
        keys = [(c["depot_code"], c["category_code"]) for c in selected]
        fleet, booked = sum(exact[k][0] for k in keys), sum(exact[k][1] for k in keys)
        maint, occupied = sum(exact[k][2] for k in keys), sum(exact[k][3] for k in keys)
        statuses = [c["status"] for c in selected]
        return {"cell_count": len(selected), "fleet_size": fleet,
                "booked_asset_days": days(booked), "maintenance_asset_days": days(maint),
                "occupied_asset_days": days(occupied),
                "average_occupancy_percent": percent(occupied, fleet * horizon * WEEK_SECONDS),
                "peak_concurrent_booked": peak(scoped.get(scope, [])),
                "overbooked_cells": statuses.count("overbooked"),
                "full_cells": statuses.count("full"), "tight_cells": statuses.count("tight"),
                "status": max(statuses, key=lambda s: RANK[s], default="ok")}
    return {"as_of": stamp(anchor), "horizon_start": stamp(start), "horizon_end": stamp(end),
            "horizon_weeks": horizon, "cells": cells,
            "by_depot": [{"depot_code": d[0], "depot_name": d[1], "depot_active": d[2],
                          **rollup([c for c in cells if c["depot_code"] == d[0]], f"depot:{d[0]}")}
                         for d in depots],
            "by_category": [{"category_code": c[0], "category_name": c[1],
                             **rollup([x for x in cells if x["category_code"] == c[0]],
                                      f"category:{c[0]}")} for c in categories],
            "totals": rollup(cells, "all"),
            "overbooked_cells": [f"{c['depot_code']}/{c['category_code']}"
                                 for c in cells if c["status"] == "overbooked"]}
def model_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"depot_code": cell["depot_code"], "category_code": cell["category_code"],
             "fleet_size": cell["fleet_size"],
             **{key: week[key] for key in ("week_start", "week_end", "reservation_lines",
                "booked_asset_days", "maintenance_asset_days", "occupied_asset_days",
                "occupancy_percent", "peak_concurrent_booked", "status")}}
            for cell in report["cells"] for week in cell["weeks"]]
def seed_line(store: Store, customer: int, asset_id: int, lo: datetime, hi: datetime,
              state: str) -> None:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')", (customer, stamp(lo), stamp(hi), state))
    store.connection.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (?, ?, 10000, 50000)", (int(cursor.lastrowid or 0), asset_id))
def seed_order(store: Store, asset_id: int, lo: datetime, hi: datetime, state: str) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "created_at) VALUES (?, 'service', ?, ?, ?, '2026-01-01T00:00:00Z')",
        (asset_id, stamp(lo), stamp(hi), state))
def build_world(store: Store) -> World:
    world: World = {
        "depots": [("NORTH", "North yard", True), ("SOUTH", "South — ünïcode", True),
                   ("EAST", "East (closed)", False), ("WEST", "West empty", True)],
        "categories": [("POWER", "Power"), ("LIFT", "Lifting"), ("EMPTY", "Nothing here"),
                       ("TOOL", "Tools")],
        "assets": [("GEN-1", "NORTH", "POWER", "available"),
                   ("GEN-2", "NORTH", "POWER", "available"),
                   ("GEN-3", "NORTH", "POWER", "maintenance"),
                   ("OLD-1", "NORTH", "POWER", "retired"),
                   ("LIFT-1", "NORTH", "LIFT", "available"),
                   ("GEN-4", "SOUTH", "POWER", "available"),
                   ("GEN-5", "SOUTH", "POWER", "lost"), ("LIFT-2", "SOUTH", "LIFT", "retired"),
                   ("GEN-6", "EAST", "POWER", "available"),
                   ("LIFT-3", "EAST", "LIFT", "maintenance"),
                   ("GEN-7", "WEST", "TOOL", "available")],
        "lines": [], "orders": []}
    rng = random.Random(20260302)
    for code, _depot, _category, _state in world["assets"][:-1]:  # GEN-7 is hand-seeded
        for _ in range(4):
            lo = BASE + timedelta(days=rng.randint(-12, 24), hours=rng.choice([0, 0, 6, 12, 18]))
            hi = lo + timedelta(hours=rng.choice([1, 12, 24, 72, 120, 168]))
            world["lines"].append((code, lo, hi, rng.choice(
                ["confirmed", "confirmed", "fulfilled", "draft", "cancelled"])))
        for _ in range(3):
            lo = BASE + timedelta(days=rng.randint(-9, 21), hours=rng.choice([0, 8, 16]))
            hi = lo + timedelta(hours=rng.choice([4, 24, 96, 240]))
            world["orders"].append((code, lo, hi, rng.choice(
                ["scheduled", "in_progress", "done", "cancelled"])))
    world["lines"] += [("GEN-4", BASE, BASE + WEEK, "confirmed"),  # double-booked
                       ("GEN-4", BASE, BASE + WEEK, "confirmed"),
                       ("GEN-7", BASE, BASE + WEEK, "confirmed"),  # a full week
                       ("GEN-7", BASE + WEEK, BASE + WEEK + 6 * DAY, "confirmed"),  # tight
                       ("GEN-1", BASE + WEEK, BASE + 2 * WEEK, "fulfilled"),
                       ("LIFT-1", BASE + WEEK, BASE + 2 * WEEK, "fulfilled")]
    depot_ids = {code: insert_depot(store, code, name=name, active=int(active))
                 for code, name, active in world["depots"]}
    category_ids = {code: insert_category(store, code, name=name)
                    for code, name in world["categories"]}
    customer = insert_customer(store, "CUST-1")
    asset_ids = {code: insert_asset(store, code, depot_ids[depot], category_ids[category],
                                    status=state)
                 for code, depot, category, state in world["assets"]}
    with store.transaction():
        grouped = world["lines"][-2:]  # one reservation, two lines
        cursor = store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, ?, ?, 'fulfilled', '2026-01-01T00:00:00Z')",
            (customer, stamp(grouped[0][1]), stamp(grouped[0][2])))
        for code, _lo, _hi, _state in grouped:
            store.connection.execute(
                "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
                "deposit_cents) VALUES (?, ?, 10000, 50000)",
                (int(cursor.lastrowid or 0), asset_ids[code]))
        for code, lo, hi, state in world["lines"][:-2]:
            seed_line(store, customer, asset_ids[code], lo, hi, state)
        for code, lo, hi, state in world["orders"]:
            seed_order(store, asset_ids[code], lo, hi, state)
    return world
def test_seeded_sweep_exact_model(store: Store) -> None:
    world = build_world(store)
    rng = random.Random(99)
    counters = dict.fromkeys(["overbooked", "full", "tight", "ok", "overlap", "no_fleet",
                              "peak_over", "filtered", "empty_scope"], 0)
    before = audit_count(store)
    for _ in range(160):
        as_of = BASE + timedelta(days=rng.randint(-16, 16), hours=rng.choice([0, 5, 12, 23]),
                                 minutes=rng.choice([0, 30]), seconds=rng.choice([0, 59]))
        horizon = rng.randint(1, 6)
        depot = rng.choice([None, None, "NORTH", "SOUTH", "EAST", "WEST"])
        category = rng.choice([None, None, "POWER", "LIFT", "EMPTY"])
        expected = model_report(world, as_of, horizon, depot, category)
        report = occ.occupancy_forecast(store, as_of=as_of, horizon_weeks=horizon,
                                        depot_code=depot, category_code=category)
        assert report == expected and occ.occupancy_rows(report) == model_rows(expected)
        counters["filtered"] += bool(depot or category)
        counters["empty_scope"] += not expected["cells"]
        for cell in expected["cells"]:
            counters[cell["status"]] += 1
            for week in cell["weeks"]:
                counters["overlap"] += week["overlap_seconds"] > 0
                counters["no_fleet"] += cell["fleet_size"] == 0 and week["occupied_seconds"] > 0
                counters["peak_over"] += week["peak_concurrent_booked"] > cell["fleet_size"]
    assert audit_count(store) == before
    assert all(counters[key] >= 3 for key in ("overbooked", "full", "tight", "ok", "overlap",
                                              "no_fleet", "peak_over", "filtered")), counters
def small_world(store: Store, fleet: int, *, retired: int = 0) -> World:
    world: World = {"depots": [("NORTH", "North", True)], "categories": [("POWER", "Power")],
                    "assets": [(f"GEN-{i + 1}", "NORTH", "POWER", "available")
                               for i in range(fleet)]
                    + [(f"OLD-{i + 1}", "NORTH", "POWER", "retired") for i in range(retired)],
                    "lines": [], "orders": []}
    depot = insert_depot(store, "NORTH", name="North")
    category = insert_category(store, "POWER", name="Power")
    world["customer"] = insert_customer(store, "CUST-1")
    world["ids"] = {code: insert_asset(store, code, depot, category, status=state)
                    for code, _d, _c, state in world["assets"]}
    return world
def add_line(store: Store, world: World, code: str, lo: datetime, hi: datetime,
             state: str = "confirmed") -> None:
    world["lines"].append((code, lo, hi, state))
    with store.transaction():
        seed_line(store, world["customer"], world["ids"][code], lo, hi, state)
def add_order(store: Store, world: World, code: str, lo: datetime, hi: datetime,
              state: str = "scheduled") -> None:
    world["orders"].append((code, lo, hi, state))
    with store.transaction():
        seed_order(store, world["ids"][code], lo, hi, state)
def only_cell(store: Store, world: World, as_of: datetime = BASE,
              horizon: int = 1) -> dict[str, Any]:
    report = occ.occupancy_forecast(store, as_of=as_of, horizon_weeks=horizon)
    assert report == model_report(world, as_of, horizon) and len(report["cells"]) == 1
    return report["cells"][0]
def test_status_bands_and_clipping_boundaries(store: Store) -> None:
    world = small_world(store, 20)  # 85% is exactly 17 asset-weeks, 95% exactly 19
    for i in range(17):
        add_line(store, world, f"GEN-{i + 1}", BASE, BASE + WEEK)
    cell = only_cell(store, world)
    assert cell["weeks"][0]["occupancy_percent"] == 85.0
    assert cell["weeks"][0]["status"] == "tight"  # equality enters the band
    assert cell["weeks"][0]["peak_concurrent_booked"] == 17
    add_line(store, world, "GEN-18", BASE, BASE + WEEK)
    add_line(store, world, "GEN-19", BASE, BASE + WEEK)
    cell = only_cell(store, world)
    assert cell["weeks"][0]["occupancy_percent"] == 95.0
    assert cell["weeks"][0]["status"] == "full"
    add_line(store, world, "GEN-20", BASE - WEEK, BASE)  # ends at horizon start: outside
    add_line(store, world, "GEN-20", BASE + WEEK, BASE + 2 * WEEK)  # starts at end: outside
    add_line(store, world, "GEN-20", BASE + 6 * DAY, BASE + 8 * DAY)  # clipped to one day
    cell = only_cell(store, world)
    assert cell["weeks"][0]["reservation_lines"] == 20
    assert cell["weeks"][0]["booked_asset_days"] == 134.0
    assert cell["weeks"][0]["peak_concurrent_booked"] == 20  # == fleet, not overbooked
    assert cell["weeks"][0]["status"] == "full"
    add_line(store, world, "GEN-20", BASE + 6 * DAY, BASE + 6 * DAY + timedelta(hours=1))
    cell = only_cell(store, world)  # second line on one asset peaks past the fleet
    assert cell["weeks"][0]["peak_concurrent_booked"] == 21
    assert cell["weeks"][0]["status"] == "overbooked"
    assert cell["weeks"][0]["overlap_seconds"] == 3600
    for as_of in (BASE, BASE + 2 * DAY + timedelta(hours=12),
                  BASE + 6 * DAY + timedelta(hours=23, minutes=59, seconds=59)):
        report = occ.occupancy_forecast(store, as_of=as_of, horizon_weeks=1)
        assert report["horizon_start"] == stamp(BASE)  # any weekday floors to Monday
        assert report == model_report(world, as_of, 1)
    report = occ.occupancy_forecast(store, as_of=BASE + WEEK, horizon_weeks=26)
    assert report["horizon_end"] == stamp(BASE + 27 * WEEK)
    assert report == model_report(world, BASE + WEEK, 26)
def test_exact_band_edges_and_no_fleet(store: Store) -> None:
    world = small_world(store, 1, retired=1)
    add_line(store, world, "GEN-1", BASE, BASE + timedelta(seconds=514079))  # 85% is 514080s
    cell = only_cell(store, world)
    assert cell["weeks"][0]["occupancy_percent"] == 85.0  # presented, not decided
    assert cell["weeks"][0]["status"] == "ok"
    add_order(store, world, "GEN-1", BASE + timedelta(seconds=514079),
              BASE + timedelta(seconds=514080))
    cell = only_cell(store, world)
    assert cell["weeks"][0]["status"] == "tight"
    assert cell["weeks"][0]["overlap_seconds"] == 0  # touching, not overlapping
    add_line(store, world, "OLD-1", BASE, BASE + WEEK)  # retired: occupied past capacity
    cell = only_cell(store, world)
    assert cell["fleet_size"] == 1 and cell["retired_assets"] == 1
    assert cell["weeks"][0]["occupied_asset_days"] == 12.95
    assert cell["weeks"][0]["free_asset_days"] == -5.95
    assert cell["weeks"][0]["status"] == "overbooked"
    add_order(store, world, "OLD-1", BASE + WEEK, BASE + WEEK + timedelta(seconds=1),
              state="in_progress")
    report = occ.occupancy_forecast(store, as_of=BASE, horizon_weeks=2)
    assert report == model_report(world, BASE, 2)
    week2 = report["cells"][0]["weeks"][1]  # one second presents as 0.0 days / 0.0%
    assert week2["maintenance_seconds"] == 1 and week2["maintenance_asset_days"] == 0.0
    assert week2["occupancy_percent"] == 0.0 and week2["status"] == "ok"
def test_validation_precedence_and_boundaries(store: Store) -> None:
    world = build_world(store)
    before = audit_count(store)
    bad_horizon: list[dict[str, Any]] = [{"horizon_weeks": v}
                                         for v in (0, 27, True, 2.5, "4", None, 10 ** 5000)]
    bad_horizon[0]["as_of"] = "garbage"  # horizon judged before as_of
    cases: list[tuple[dict[str, Any], type[Exception], str]] = [
        *[(kwargs, ValidationError, "bad_int") for kwargs in bad_horizon],
        ({"as_of": "garbage", "depot_code": "NOPE"}, ValidationError, "bad_time"),
        ({"as_of": datetime(2026, 3, 4, 12)}, ValidationError, "bad_time"),
        ({"as_of": BASE + timedelta(microseconds=1)}, ValidationError, "bad_time"),
        ({"as_of": "2026-03-04T12:00:00.5Z"}, ValidationError, "bad_time"),
        ({"as_of": "2026-03-04T12:00:00,5Z"}, ValidationError, "bad_time"),
        ({"as_of": ""}, ValidationError, "bad_time"),
        ({"as_of": 20260304}, ValidationError, "bad_time"),
        *[( {"as_of": datetime(2026, 3, 4, 12, tzinfo=tz)}, ValidationError, "bad_time")
          for tz in (OffsetlessTz(), BrokenTz(), WideTz())],
        ({"as_of": "x" * 5000}, ValidationError, "bad_time"),
        ({"as_of": "9999-12-31T00:00:00Z", "horizon_weeks": 26}, ValidationError, "bad_time"),
        ({"as_of": BASE, "depot_code": "NOPE", "category_code": "NOPE"}, NotFoundError,
         "depot_not_found"),
        ({"as_of": BASE, "depot_code": "north"}, NotFoundError, "depot_not_found"),
        ({"as_of": BASE, "category_code": "NOPE"}, NotFoundError, "category_not_found"),
        ({"as_of": BASE, "depot_code": "  "}, ValidationError, "blank"),
        ({"as_of": BASE, "depot_code": 123}, ValidationError, "blank"),
        ({"as_of": BASE, "depot_code": "bad code!"}, ValidationError, "bad_code"),
        ({"as_of": BASE, "depot_code": "x" * 65}, ValidationError, "too_long"),
        ({"as_of": BASE, "category_code": "-POWER"}, ValidationError, "bad_code")]
    for kwargs, error, code in cases:
        with pytest.raises(error) as caught:
            occ.occupancy_forecast(store, **kwargs)
        assert caught.value.code == code, kwargs  # type: ignore[attr-defined]
        assert len(str(caught.value)) < 300, kwargs
    assert audit_count(store) == before
    for horizon in (1, 26):  # boundaries admitted; padded filter codes strip
        report = occ.occupancy_forecast(store, as_of=BASE, horizon_weeks=horizon,
                                        depot_code=" NORTH ", category_code=" POWER ")
        assert report == model_report(world, BASE, horizon, "NORTH", "POWER")
    aware = occ.occupancy_forecast(store, as_of=BASE + timedelta(hours=12), horizon_weeks=2)
    for spelling in ("2026-03-02T14:00:00+02:00", "2026-03-02T12:00:00z",
                     " 2026-03-02T12:00:00Z "):
        assert occ.occupancy_forecast(store, as_of=spelling, horizon_weeks=2) == aware
def test_rows_foreign_and_current_register(store: Store) -> None:
    world = build_world(store)
    report = occ.occupancy_forecast(store, as_of=BASE, horizon_weeks=3)
    rows = occ.occupancy_rows(report)
    assert rows == model_rows(model_report(world, BASE, 3))
    assert len(rows) == 3 * len(report["cells"])
    for foreign in (None, [], {}, {"cells": "nope"}, {"cells": [None]},
                    {"cells": [{"weeks": "nope"}]}, {"cells": [{"weeks": [None]}]}):
        with pytest.raises(ValidationError) as caught:
            occ.occupancy_rows(foreign)  # type: ignore[arg-type]
        assert caught.value.code == "bad_report"
    with store.transaction():  # move, retire and rename: current register restates all
        store.connection.execute(
            "UPDATE assets SET depot_id = (SELECT id FROM depots WHERE code = 'SOUTH') "
            "WHERE code = 'GEN-1'")
        store.connection.execute("UPDATE assets SET status = 'retired' WHERE code = 'GEN-2'")
        store.connection.execute("UPDATE depots SET name = 'North renamed' WHERE code = 'NORTH'")
        store.connection.execute(
            "UPDATE categories SET name = 'Power renamed' WHERE code = 'POWER'")
    world["assets"] = [("GEN-1", "SOUTH", "POWER", "available") if a[0] == "GEN-1"
                       else ("GEN-2", "NORTH", "POWER", "retired") if a[0] == "GEN-2" else a
                       for a in world["assets"]]
    world["depots"] = [("NORTH", "North renamed", True) if d[0] == "NORTH" else d
                       for d in world["depots"]]
    world["categories"] = [("POWER", "Power renamed") if c[0] == "POWER" else c
                           for c in world["categories"]]
    moved = occ.occupancy_forecast(store, as_of=BASE, horizon_weeks=3)
    assert moved == model_report(world, BASE, 3) and moved != report
def test_empty_default_and_filter_scopes(store: Store) -> None:
    empty = occ.occupancy_forecast(store, as_of=BASE, horizon_weeks=2)
    assert empty["cells"] == [] and empty["by_depot"] == [] and empty["by_category"] == []
    assert empty["totals"] == {"cell_count": 0, "fleet_size": 0, "booked_asset_days": 0.0,
                               "maintenance_asset_days": 0.0, "occupied_asset_days": 0.0,
                               "average_occupancy_percent": None, "peak_concurrent_booked": 0,
                               "overbooked_cells": 0, "full_cells": 0, "tight_cells": 0,
                               "status": "ok"}
    world = build_world(store)
    empty_cat = occ.occupancy_forecast(store, as_of=BASE, horizon_weeks=2, category_code="EMPTY")
    assert empty_cat == model_report(world, BASE, 2, None, "EMPTY")  # registered, no assets
    assert empty_cat["cells"] == [] and empty_cat["by_category"][0]["cell_count"] == 0
    assert [r["depot_code"] for r in empty_cat["by_depot"]] == ["EAST", "NORTH", "SOUTH", "WEST"]
    assert all(row["average_occupancy_percent"] is None for row in empty_cat["by_depot"])
    default = occ.occupancy_forecast(store, horizon_weeks=2)  # as_of defaults to now
    anchor = datetime.fromisoformat(default["as_of"].replace("Z", "+00:00"))
    assert anchor.microsecond == 0 and default == model_report(world, anchor, 2)
def test_cli_law(store: Store, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world = build_world(store)
    db = str(tmp_path / "kitward.db")
    expected = model_report(world, BASE, 2)
    assert expected["overbooked_cells"]  # exit stays 0 even when overbooked
    code, report = run_cli_json(db, capsys, "report", "occupancy-forecast",
                                "--at", stamp(BASE), "--horizon-weeks", "2")
    assert code == 0 and report == expected
    code, rows = run_cli_json(db, capsys, "report", "occupancy-forecast-rows",
                              "--at", stamp(BASE), "--horizon-weeks", "2", "--depot", "NORTH")
    assert code == 0 and rows == model_rows(model_report(world, BASE, 2, "NORTH"))
    code, report = run_cli_json(db, capsys, "report", "occupancy-forecast",
                                "--at", stamp(BASE), "--category", "LIFT")
    assert code == 0 and report == model_report(world, BASE, 4, None, "LIFT")
    for args, exit_code, error in [
            (("report", "occupancy-forecast", "--at", stamp(BASE), "--depot", "NOPE"),
             1, "depot_not_found"),
            (("report", "occupancy-forecast", "--at", stamp(BASE), "--category", "NOPE"),
             1, "category_not_found"),
            (("report", "occupancy-forecast", "--horizon-weeks", "0"), 2, "bad_int"),
            (("report", "occupancy-forecast", "--horizon-weeks", "27"), 2, "bad_int")]:
        code, doc = run_cli_json(db, capsys, *args)
        assert code == exit_code and doc["error"] == error, (args, doc)
    for args in (("report", "occupancy-forecast", "--horizon-weeks", "two"),
                 ("report", "occupancy-forecast", "--at", "garbage")):
        with pytest.raises(SystemExit) as caught:
            run_cli_json(db, capsys, *args)
        assert caught.value.code == 2
