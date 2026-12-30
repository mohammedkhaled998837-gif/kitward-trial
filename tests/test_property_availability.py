"""Property laws for fleet availability: one state per rentable asset at the
evaluation instant, exact merged asset-seconds over the horizon, still-out
and underway work blocking to the horizon end, unknown workshop stays
blocking everything, retired, lost and unborn excluded and counted."""

# ruff: noqa: S311, E702 -- seeded cases; packed model and seed tables
# fmt: off
from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    audit_count,
    insert_category,
    insert_customer,
    insert_depot,
    raises_code,
    run_cli_json,
)
from kitward import fleet_availability as fa
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC, DAY = timezone.utc, timedelta(days=1); BASE = datetime(2026, 7, 1, 9, 0, tzinfo=UTC)
STATES = ("available", "out_on_hire", "in_maintenance", "in_transit",
          "transfer_planned", "reserved")
PRIORITY = {"rental": 0, "maintenance": 1, "transfer": 2, "transfer_planned": 3, "reservation": 4}
STATE_OF = {"rental": "out_on_hire", "maintenance": "in_maintenance", "transfer": "in_transit",
            "transfer_planned": "transfer_planned", "reservation": "reserved"}
def stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def at(days: float = 0, hours: float = 0, seconds: float = 0) -> datetime:
    return BASE + timedelta(days=days, hours=hours, seconds=seconds)
def rounded(value: Fraction) -> float:  # half away from zero, two decimals
    return (-1 if value < 0 else 1) * int(abs(value) * 100 + Fraction(1, 2)) / 100
def percent(part: int, total: int) -> float | None:
    return None if total <= 0 else rounded(Fraction(part * 100, total))
def days(seconds: int) -> float:
    return rounded(Fraction(seconds, 86_400))

# Block: (starts, ends or None when still out, kind, expected, underway).
class World:
    def __init__(self, store: Store) -> None:
        self.store, self.assets = store, []
        self.depots: list[tuple[str, bool]] = []; self.categories: list[str] = []
        self.depot_ids: dict[str, int] = {}; self.category_ids: dict[str, int] = {}
        self.customer = insert_customer(store, "CUST-1")
    def depot(self, code: str, *, active: bool = True) -> None:
        self.depot_ids[code] = insert_depot(self.store, code, active=int(active))
        self.depots.append((code, active))
    def category(self, code: str) -> None:
        self.category_ids[code] = insert_category(self.store, code); self.categories.append(code)
    def asset(self, code, depot, category, status="available", rate=10_000,
              replacement=900_000, created=None):
        born = created or at(days=-180)
        cursor = self.store.connection.execute(
            "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
            "deposit_cents, replacement_cents, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 50000, ?, ?, ?)",
            (code, f"Asset {code}", self.category_ids[category], self.depot_ids[depot],
             rate, replacement, status, stamp(born)))
        asset: dict[str, Any] = {"id": int(cursor.lastrowid), "code": code, "name": f"Asset {code}",
                        "depot": depot, "category": category, "status": status,
                        "rate": rate, "replacement": replacement, "created": born, "blocks": []}
        self.assets.append(asset); return asset
    def rental(self, assets, checkout, due, returned=None):
        old = stamp(at(days=-200))
        with self.store.transaction() as conn:
            rid = int(conn.execute(
                "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
                "VALUES (?, ?, ?, 'fulfilled', ?)",
                (self.customer, stamp(checkout), stamp(due), old)).lastrowid)
            conn.executemany("INSERT INTO reservation_lines(reservation_id, asset_id, "
                             "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)",
                             [(rid, asset["id"]) for asset in assets])
            conn.execute("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
                         "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
                         (rid, stamp(checkout), stamp(due),
                          None if returned is None else stamp(returned),
                          "out" if returned is None else "returned", old))
        expected = due if returned is None else returned
        for asset in assets:
            asset["blocks"].append((checkout, returned, "rental", expected, False))
    def reservation(self, assets, starts, ends, status="confirmed"):
        rid = int(self.store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
            "deposit_cents, created_at) VALUES (?, ?, ?, ?, 10000, 0, ?)",
            (self.customer, stamp(starts), stamp(ends), status, stamp(at(days=-200)))).lastrowid)
        self.store.connection.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 0)", [(rid, a["id"]) for a in assets])
        if status == "confirmed":
            for asset in assets:
                asset["blocks"].append((starts, ends, "reservation", ends, False))
        return rid  # only confirmed reservations block
    def maintenance(self, asset, starts, ends, status):
        cursor = self.store.connection.execute(
            "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
            "cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, 5000, ?)",
            (asset["id"], stamp(starts), stamp(ends), status, stamp(at(days=-200))))
        if status in ("scheduled", "in_progress"):
            asset["blocks"].append((starts, ends, "maintenance", ends, status == "in_progress"))
        return int(cursor.lastrowid)
    def transfer(self, asset, starts, ends, status):
        cursor = self.store.connection.execute(
            "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, ends_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (asset["id"], self.depot_ids[asset["depot"]],
             self.depot_ids["NORTH" if asset["depot"] != "NORTH" else "SOUTH"],
             stamp(starts), stamp(ends), status, stamp(at(days=-200))))
        if status in ("planned", "in_transit"):
            kind = "transfer_planned" if status == "planned" else "transfer"
            asset["blocks"].append((starts, ends, kind, ends, status == "in_transit"))
        return int(cursor.lastrowid)
def seed(store: Store) -> World:
    w = World(store); w.depot("NORTH"); w.depot("SOUTH", active=False); w.depot("EMPTYDEPOT")
    w.category("POWER"); w.category("TOOL"); w.category("EMPTYCAT")
    a, res, rent, shop, move = w.asset, w.reservation, w.rental, w.maintenance, w.transfer
    free = a("FREE-1", "NORTH", "POWER", replacement=100_000)
    for starts, ends, status in ((1, 2, "draft"), (2, 3, "cancelled"), (3, 4, "expired")):
        res([free], at(starts), at(ends), status)
    for shop_status, move_status in (("done", "received"), ("cancelled", "cancelled")):
        shop(free, at(1), at(2), shop_status); move(free, at(1), at(2), move_status)
    a("gen-1", "SOUTH", "TOOL", "available", 0, 0)
    b1 = a("BOOKED-1", "NORTH", "TOOL", replacement=300_000)
    res([b1], at(1), at(3)); res([b1], at(3), at(4))
    out = a("OUT-1", "NORTH", "POWER", replacement=200_000); rent([out], at(-2), at(2))
    res([out], at(5), at(6))
    late = a("LATE-1", "SOUTH", "TOOL", replacement=500_000); rent([late], at(-3), at(-1))
    shop(late, at(2), at(3), "scheduled")
    rent([a("SHARE-1", "NORTH", "POWER"), a("SHARE-2", "SOUTH", "POWER")], at(-1), at(1))
    rent([a("EARLY-1", "NORTH", "TOOL")], at(-1), at(3), returned=at(2))
    r1 = a("RES-1", "NORTH", "TOOL", replacement=400_000)
    res([r1], at(-1), at(1)); move(r1, at(2), at(3), "planned")
    maint = a("MAINT-1", "SOUTH", "TOOL", "maintenance", replacement=600_000)
    for starts, ends, status in ((-1, 1, "in_progress"), (3, 4, "scheduled")):
        shop(maint, at(starts), at(ends), status)
    shop(a("SHOP-1", "NORTH", "POWER", "maintenance"), at(2), at(3), "scheduled")
    shop(a("SHOP-2", "NORTH", "TOOL", "maintenance"), at(-1), at(1), "done")
    rent([a("SHOP-OUT", "SOUTH", "POWER", "maintenance")], at(-2), at(-1))  # out, in shop
    t1 = a("TRANSIT-1", "SOUTH", "POWER", replacement=700_000)
    move(t1, at(-1), at(hours=12), "in_transit"); res([t1], at(hours=12), at(2))
    move(a("PLAN-1", "NORTH", "POWER"), at(hours=-12), at(1), "planned")
    m1 = a("MULTI-1", "NORTH", "TOOL"); res([m1], at(-1), at(2)); move(m1, at(-1), at(2), "planned")
    shop(m1, at(-1), at(2), "in_progress")  # workshop wins over both
    multi2 = a("MULTI-2", "SOUTH", "TOOL")
    shop(multi2, at(-1), at(2), "in_progress"); rent([multi2], at(-2), at(-1))
    e1 = a("EDGE-1", "NORTH", "POWER")
    res([e1], at(-2), BASE); res([e1], at(7), at(8)); rent([e1], at(-5), at(-4), at(-3))
    shop(a("PAST-1", "NORTH", "TOOL"), at(-5), at(-1), "in_progress")
    move(a("TPAST-1", "SOUTH", "TOOL"), at(-5), at(-2), "in_transit")
    s_past = a("SPAST-1", "NORTH", "POWER")
    shop(s_past, at(-5), at(-1), "scheduled"); move(s_past, at(-4), at(-1), "planned")
    res([a("RET-1", "SOUTH", "POWER", "retired", replacement=800_000)], at(-1), at(2))
    a("LOST-1", "SOUTH", "TOOL", "lost", replacement=10**12)
    a("FUTURE-1", "NORTH", "POWER", replacement=900_000, created=at(30))
    a("FUTURE-RET", "NORTH", "POWER", "retired", created=at(30))
    a("NEW-1", "NORTH", "TOOL", created=BASE)
    return w
def model_entry(asset: dict[str, Any], as_of: datetime, horizon_end: datetime) -> dict[str, Any]:
    horizon_seconds, retired = int((horizon_end - as_of).total_seconds()), \
        asset["status"] not in ("available", "maintenance")
    blocks: list[tuple[datetime, datetime, str, datetime | None]] = []
    if retired:
        blocks = [(as_of, horizon_end, "maintenance", None)]
    else:
        for starts, ends, kind, expected, underway in asset["blocks"]:
            end = horizon_end if ends is None or (underway and ends <= as_of) else ends
            if starts < horizon_end and end > as_of:
                blocks.append((starts, end, kind, expected))
    def covering():
        return sorted((b for b in blocks if b[0] <= as_of < b[1]), key=lambda b: PRIORITY[b[2]])
    unknown = asset["status"] == "maintenance" and not any(
        b[2] == "maintenance" for b in covering())
    if unknown:
        blocks.append((as_of, horizon_end, "maintenance", None))
    cover = covering()
    clipped = sorted((max(s, as_of), min(e, horizon_end)) for s, e, _, _ in blocks
                     if max(s, as_of) < min(e, horizon_end))
    merged: list[tuple[datetime, datetime]] = []
    for start, end in clipped:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))  # touching blocks merge into one
    blocked = sum(int((e - s).total_seconds()) for s, e in merged)
    available = horizon_seconds - blocked
    if cover:
        _, _, kind, expected = cover[0]
        state, overdue = STATE_OF[kind], expected is not None and expected <= as_of
        blocked_until = None if expected is None else stamp(expected)
    else:
        state, blocked_until, overdue = "available", None, False
    covering_merged = next(((s, e) for s, e in merged if s <= as_of < e), None)
    available_from: str | None = stamp(as_of) if state == "available" else (
        stamp(covering_merged[1]) if covering_merged is not None
        and covering_merged[1] < horizon_end else None)
    future = [s for s, _ in merged if s > as_of]
    next_block = stamp(min(future)) if future else None
    stretches, cursor = [], as_of
    for start, end in merged:
        stretches.append(int((start - cursor).total_seconds())); cursor = max(cursor, end)
    stretches.append(int((horizon_end - cursor).total_seconds()))
    reasons = [state] + (["overdue"] if overdue else []) + \
        (["no_open_order"] if unknown and not retired else []) + \
        (["no_blocks"] if blocked == 0 else []) + \
        (["fully_blocked"] if available == 0 and not retired else [])
    if retired:
        state, reasons, overdue = asset["status"], [asset["status"]], False
        blocked_until = available_from = next_block = None
    return {"asset_code": asset["code"], "name": asset["name"], "depot_code": asset["depot"],
            "category_code": asset["category"], "status": asset["status"],
            "daily_rate_cents": asset["rate"], "replacement_cents": asset["replacement"],
            "state": state, "available_now": state == "available", "blocked_until": blocked_until,
            "overdue": overdue, "available_from": available_from,
            "free_until": next_block if state == "available" else None, "next_block_at": next_block,
            "blocked_seconds": blocked, "available_seconds": available,
            "available_days": days(available),
            "availability_percent": percent(available, horizon_seconds),
            "longest_free_days": days(max(stretches)), "reasons": reasons, "_merged": merged}
def model_summary(entries: list[dict[str, Any]], horizon_seconds: int) -> dict[str, Any]:
    available = sum(e["available_seconds"] for e in entries)
    capacity = horizon_seconds * len(entries); now = sum(1 for e in entries if e["available_now"])
    return {"asset_count": len(entries),
            "state_counts": {s: sum(1 for e in entries if e["state"] == s) for s in STATES},
            "available_now_count": now, "available_now_percent": percent(now, len(entries)),
            "overdue_count": sum(1 for e in entries if e["overdue"]),
            "available_asset_days": days(available), "capacity_asset_days": days(capacity),
            "availability_percent": percent(available, capacity),
            "replacement_cents": sum(e["replacement_cents"] for e in entries),
            "available_replacement_cents": sum(e["replacement_cents"] for e in entries
                                               if e["available_now"])}

def model_report(world: World, as_of: datetime, horizon: int, depot: str | None = None,
                 category: str | None = None, limit: int | None = None) -> dict[str, Any]:
    horizon_end, horizon_seconds = as_of + horizon * DAY, horizon * 86_400
    entries, future, retired, lost, excluded_cents = [], 0, 0, 0, 0
    for asset in sorted(world.assets, key=lambda item: item["code"]):
        if (depot is not None and asset["depot"] != depot) or \
                (category is not None and asset["category"] != category):
            continue
        if asset["created"] > as_of:
            future += 1
        elif asset["status"] not in ("available", "maintenance"):
            retired += asset["status"] == "retired"; lost += asset["status"] != "retired"
            excluded_cents += asset["replacement"]
        else:
            entries.append(model_entry(asset, as_of, horizon_end))
    entries.sort(key=lambda e: (not e["available_now"], -e["available_seconds"], e["asset_code"]))
    for rank, entry in enumerate(entries, start=1):
        entry["availability_rank"] = rank
    daily = []
    day_start = datetime.combine(as_of.date(), time.min, tzinfo=UTC)
    while day_start < horizon_end:
        start, end = max(day_start, as_of), min(day_start + DAY, horizon_end)
        span = int((end - start).total_seconds()); available = fully = partial = unavailable = 0
        for entry in entries:
            blocked = sum(int((min(be, end) - max(bs, start)).total_seconds())
                          for bs, be in entry["_merged"] if max(bs, start) < min(be, end))
            available += span - blocked
            fully += blocked == 0; unavailable += blocked >= span and blocked > 0
            partial += 0 < blocked < span
        daily.append({"date": day_start.date().isoformat(), "starts_at": stamp(start),
                      "ends_at": stamp(end), "fleet_count": len(entries),
                      "capacity_asset_days": days(span * len(entries)),
                      "available_asset_days": days(available),
                      "availability_percent": percent(available, span * len(entries)),
                      "fully_available_count": fully, "partially_available_count": partial,
                      "unavailable_count": unavailable})
        day_start += DAY
    tightest = min(daily, default=None, key=lambda d: (
        d["availability_percent"] if d["availability_percent"] is not None else 101.0, d["date"]))
    totals = model_summary(entries, horizon_seconds)
    totals.update({"tightest_date": None if tightest is None else tightest["date"],
                   "tightest_availability_percent":
                       None if tightest is None else tightest["availability_percent"],
                   "excluded_not_in_service": future, "excluded_retired_count": retired,
                   "excluded_lost_count": lost, "excluded_replacement_cents": excluded_cents})
    by_depot = [{"depot_code": code, "active": active,
                 **model_summary([e for e in entries if e["depot_code"] == code], horizon_seconds)}
                for code, active in sorted(world.depots) if depot is None or code == depot]
    by_category = [{"category_code": code,
                    **model_summary([e for e in entries if e["category_code"] == code],
                                    horizon_seconds)}
                   for code in sorted(world.categories) if category is None or code == category]
    public = [{k: v for k, v in e.items() if k != "_merged"} for e in entries]
    return {"as_of": stamp(as_of), "horizon_days": horizon, "horizon_ends_at": stamp(horizon_end),
            "depot_code": depot, "category_code": category,
            "assets": public if limit is None else public[:limit],
            "assets_truncated": limit is not None and len(public) > limit, "daily": daily,
            "by_depot": by_depot, "by_category": by_category, "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    world, rng, seen, before = seed(store), random.Random(20260701), {}, audit_count(store)
    for _ in range(160):
        as_of = at(days=rng.choice([-6, -3, -1, 0, 0, 1, 2, 5, 8, 20]),
                   hours=rng.choice([-12, -1, 0, 0, 1, 12]),
                   seconds=rng.choice([-1, 0, 0, 1, 3600]))
        horizon, limit = rng.choice([1, 2, 7, 14, 90]), rng.choice([None, None, 1, 3, 1000])
        depot, category = rng.choice([None, None, "NORTH", "SOUTH", "EMPTYDEPOT"]), \
            rng.choice([None, None, "POWER", "TOOL", "EMPTYCAT"])
        report = fa.fleet_availability_report(store, as_of=as_of, horizon_days=horizon,
                                              depot_code=depot, category_code=category, limit=limit)
        assert report == model_report(world, as_of, horizon, depot, category, limit)
        for entry in report["assets"]:
            for key, hit in ((entry["state"], True), ("overdue", entry["overdue"]),
                             ("unknown", "no_open_order" in entry["reasons"])):
                seen[key] = seen.get(key, 0) + bool(hit)
        seen["truncated"] = seen.get("truncated", 0) + bool(report["assets_truncated"])
        seen["future"] = seen.get("future", 0) + bool(report["totals"]["excluded_not_in_service"])
    assert audit_count(store) == before  # refusals write nothing  # reads write nothing
    assert all(seen.get(state, 0) >= 10 for state in STATES), seen
    assert seen["overdue"] >= 10 and seen["unknown"] >= 5; assert seen["truncated"] >= 5
    assert seen["future"] >= 10
    spelled = fa.fleet_availability_report(store, as_of="2026-07-01T11:00:00+02:00", horizon_days=7)
    assert spelled == model_report(world, BASE, 7)
    for text in ("2026-07-01T09:00:00z", " 2026-07-01T09:00:00Z "):
        assert fa.fleet_availability_report(store, as_of=text, horizon_days=7) == spelled
    rich = {e["asset_code"]: e for e in spelled["assets"]}
    assert rich["MULTI-1"]["state"] == "in_maintenance"
    assert rich["SHOP-1"]["blocked_until"] is None
    assert rich["MULTI-2"]["state"] == "out_on_hire" and rich["MULTI-2"]["overdue"]
    transit = rich["TRANSIT-1"]
    assert (transit["blocked_until"], transit["available_from"]) == \
        (stamp(at(hours=12)), stamp(at(2)))
    assert rich["SHOP-1"]["reasons"] == ["in_maintenance", "no_open_order", "fully_blocked"]
    assert rich["SHOP-OUT"]["state"] == "out_on_hire"
    assert "no_open_order" in rich["SHOP-OUT"]["reasons"]
    past = rich["PAST-1"]
    assert past["state"] == "in_maintenance" and past["overdue"] and past["available_from"] is None
    assert rich["TPAST-1"]["state"] == "in_transit"
    assert rich["SPAST-1"]["state"] == "available"; early = rich["EARLY-1"]
    assert early["blocked_until"] == early["available_from"] == stamp(at(2))
def test_boundaries_priority_and_rounding(store: Store) -> None:
    world = World(store); world.depot("NORTH"); world.depot("SOUTH"); world.category("POWER")
    a, res, rent, north, power = world.asset, world.reservation, world.rental, "NORTH", "POWER"
    edge = a("EDGE-1", north, power); res([edge], at(-2), BASE); res([edge], at(7), at(8))
    res([a("START-1", north, power)], BASE, at(1)); rent([a("DUE-1", north, power)], at(-2), BASE)
    rent([a("DUE-2", north, power)], at(-2), at(seconds=1)); a("BORN-1", north, power, created=BASE)
    a("UNBORN-1", north, power, created=at(seconds=1)); tie = a("TIE-1", north, power)
    res([tie], at(seconds=432), at(1))  # 432 free seconds is exactly 0.005 day
    report = fa.fleet_availability_report(store, as_of=BASE, horizon_days=7)
    assert report == model_report(world, BASE, 7)
    by_code = {e["asset_code"]: e for e in report["assets"]}
    assert (by_code["EDGE-1"]["state"], by_code["EDGE-1"]["available_days"]) == ("available", 7.0)
    assert by_code["START-1"]["state"] == "reserved"  # starts exactly at as_of
    assert by_code["DUE-1"]["overdue"] is True and by_code["DUE-1"]["blocked_until"] == stamp(BASE)
    assert by_code["DUE-2"]["overdue"] is False; assert "UNBORN-1" not in by_code
    assert by_code["BORN-1"]["state"] == "available"
    assert report["totals"]["excluded_not_in_service"] == 1
    tie_entry = by_code["TIE-1"]  # 432s + 6 days: 6.005 days presents half-up
    assert (tie_entry["available_days"], tie_entry["available_seconds"],
            tie_entry["longest_free_days"]) == (6.01, 518_832, 6.0)
    assert by_code["EDGE-1"]["next_block_at"] is None  # horizon-end block ignored
def test_validation_precedence_and_rows(store: Store) -> None:
    seed(store); before = audit_count(store)
    v_err, n_err = ValidationError, NotFoundError
    # (as_of, horizon, limit, depot, category, error, code): precedence order.
    stacked = [("junk", 0, 0, "NOPE", None, v_err, "bad_time"),
               (BASE, 0, 0, "NOPE", None, v_err, "bad_int"),
               (BASE, 7, 0, "NOPE", None, v_err, "bad_int"),
               (BASE, 7, None, "NOPE", "NOPE", n_err, "depot_not_found"),
               (BASE, 7, None, None, "NOPE", n_err, "category_not_found"),
               (BASE, 7, None, "north", None, n_err, "depot_not_found"),
               (BASE, 7, None, "bad code!", None, v_err, "bad_code"),
               (BASE, 7, None, 7, None, v_err, "blank")]
    for as_of, horizon, limit, depot, category, error, code in stacked:
        with raises_code(error, code) as caught:
            fa.fleet_availability_report(store, as_of=as_of, horizon_days=horizon,
                                         limit=limit, depot_code=depot,
                                         category_code=category)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    for field, values in (("horizon_days", (0, 91, -1, True, 1.5, "7", None, 10**5000)),
                          ("limit", (0, 1001, -1, True, 2.0, "3", 10**5000))):
        for bad in values:
            with raises_code(ValidationError, "bad_int"):
                fa.fleet_availability_report(store, as_of=BASE, **{field: bad})  # type: ignore
    bad_instants: list[Any] = ["2026-07-01T09:00:00.500Z", "2026-07-01", "", "junk",
                               "x" * 5000, 20260701, date(2026, 7, 1), datetime(2026, 7, 1, 9),
                               BASE.replace(microsecond=1),
                               datetime(2026, 7, 1, 9, tzinfo=OffsetlessTz()),
                               datetime(2026, 7, 1, 9, tzinfo=BrokenTz()),
                               datetime(2026, 7, 1, 9, tzinfo=WideTz()),
                               "2026-07-01T09:00:00,500Z"]
    for bad in bad_instants:
        with raises_code(ValidationError, "bad_time") as caught:
            fa.fleet_availability_report(store, as_of=bad)
        assert len(str(caught.value)) < 300
    report_fn = fa.fleet_availability_report
    assert report_fn(store, as_of=BASE, horizon_days=1, limit=1000)["horizon_days"] == 1
    assert report_fn(store, as_of=BASE, horizon_days=90,
                     depot_code=" NORTH ")["depot_code"] == "NORTH"
    for kwargs, code in (({"as_of": "junk", "horizon_days": 0}, "bad_time"),
                         ({"as_of": BASE, "horizon_days": 0}, "bad_int")):
        with raises_code(ValidationError, code):
            fa.asset_availability(store, "bad code!", **kwargs)  # type: ignore[arg-type]
    for code_arg, error, code in (("bad code!", ValidationError, "bad_code"),
                                  ("free-1", NotFoundError, "asset_not_found"),
                                  ("FUTURE-1", ValidationError, "bad_time")):
        with raises_code(error, code):
            fa.asset_availability(store, code_arg, as_of=BASE)
    edge = "9999-12-31T00:00:00Z"  # horizon past the last representable instant
    for call in (lambda: fa.fleet_availability_report(store, as_of=edge, horizon_days=90),
                 lambda: fa.asset_availability(store, "FREE-1", as_of=edge, horizon_days=90)):
        with raises_code(ValidationError, "bad_time"):
            call()
    report = fa.fleet_availability_report(store, as_of=BASE, horizon_days=7)
    drop = {"name", "next_block_at", "blocked_seconds", "available_seconds", "reasons"}
    assert fa.availability_rows(report) == [
        {k: v for k, v in e.items() if k not in drop} for e in report["assets"]]
    assert fa.availability_rows({"assets": []}) == []
    for foreign in ({}, {"assets": {}}, {"assets": [{"asset_code": "X-1"}]},  # foreign shapes
                    {"assets": [{"state": "available"}]}, {"assets": ["X-1"]}, [], "report", None):
        with raises_code(ValidationError, "bad_report"):
            fa.availability_rows(foreign)  # type: ignore[arg-type]
    assert audit_count(store) == before
def test_single_empty_and_default(store: Store) -> None:
    empty = fa.fleet_availability_report(store, as_of=BASE, horizon_days=7)
    bare = object.__new__(World); bare.assets, bare.depots, bare.categories = [], [], []
    assert empty == model_report(bare, BASE, 7)
    assert empty["assets"] == [] and empty["by_depot"] == []
    totals = empty["totals"]
    assert (totals["asset_count"], totals["availability_percent"],
            totals["available_now_percent"]) == (0, None, None)
    assert (totals["tightest_date"],
            totals["tightest_availability_percent"]) == ("2026-07-01", None)
    assert [d["availability_percent"] for d in empty["daily"]] == [None] * 8
    world = seed(store); report = model_report(world, BASE, 7)
    for entry in report["assets"]:
        single = fa.asset_availability(store, f" {entry['asset_code']} ",
                                       as_of=BASE, horizon_days=7)
        assert single == {**entry, "as_of": stamp(BASE), "horizon_days": 7,
                          "horizon_ends_at": stamp(at(7)),
                          "fleet_asset_count": report["totals"]["asset_count"],
                          "fleet_available_now_count": report["totals"]["available_now_count"]}
    for code in ("RET-1", "LOST-1"):
        asset = next(item for item in world.assets if item["code"] == code)
        entry = model_entry(asset, BASE, at(7)); entry.pop("_merged")
        single = fa.asset_availability(store, code, as_of=BASE, horizon_days=7)
        assert single == {**entry, "as_of": stamp(BASE), "horizon_days": 7,
                          "horizon_ends_at": stamp(at(7)), "availability_rank": None,
                          "fleet_asset_count": 0, "fleet_available_now_count": 0}
        assert single["available_days"] == 0.0
    default = fa.fleet_availability_report(store, horizon_days=3)
    moment = datetime.fromisoformat(default["as_of"].replace("Z", "+00:00"))  # reported
    assert moment.microsecond == 0 and default == model_report(world, moment, 3)
def test_current_register_reflection(store: Store) -> None:
    world, report_fn = seed(store), fa.fleet_availability_report
    assert report_fn(store, as_of=BASE, horizon_days=7) == model_report(world, BASE, 7)
    by_asset = {item["code"]: item for item in world.assets}
    booked, res, maint = by_asset["BOOKED-1"], by_asset["RES-1"], by_asset["MAINT-1"]
    booked.update(code="MOVED-1", name="Moved generator", depot="SOUTH", category="POWER",
                  status="maintenance", rate=12345, replacement=777)
    res["blocks"] = [b for b in res["blocks"] if b[2] != "reservation"]
    maint["blocks"] = [b for b in maint["blocks"] if not (b[2] == "maintenance" and b[4])]
    updates = [
        ("UPDATE assets SET code='MOVED-1', name='Moved generator', depot_id=?, category_id=?, "
         "status='maintenance', daily_rate_cents=12345, replacement_cents=777 WHERE id=?",
         (world.depot_ids["SOUTH"], world.category_ids["POWER"], booked["id"])),
        ("UPDATE reservations SET status='cancelled' WHERE status='confirmed' AND id IN "
         "(SELECT reservation_id FROM reservation_lines WHERE asset_id=?)", (res["id"],)),
        ("UPDATE maintenance_orders SET status='done' WHERE asset_id=? AND status='in_progress'",
         (maint["id"],))]
    for sql, params in updates:
        store.connection.execute(sql, params)
    after = fa.fleet_availability_report(store, as_of=BASE, horizon_days=7)
    assert after == model_report(world, BASE, 7)
    by_code = {e["asset_code"]: e for e in after["assets"]}
    assert "BOOKED-1" not in by_code; assert by_code["MOVED-1"]["state"] == "in_maintenance"
    assert "no_open_order" in by_code["MOVED-1"]["reasons"]  # unknown stay
    assert (by_code["RES-1"]["state"],
            by_code["MAINT-1"]["state"]) == ("available", "in_maintenance")
    assert "no_open_order" in by_code["MAINT-1"]["reasons"]
    with raises_code(NotFoundError, "asset_not_found"):
        fa.asset_availability(store, "BOOKED-1", as_of=BASE)
def test_cli_law(store: Store, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world, db = seed(store), str(tmp_path / "kitward.db"); expected = model_report(world, BASE, 14)
    code, document = run_cli_json(db, capsys, "report", "fleet-availability", "--at", stamp(BASE))
    assert code == 0 and document == expected
    code, rows = run_cli_json(db, capsys, "report", "fleet-availability-rows",
                              "--at", stamp(BASE), "--depot", "NORTH", "--limit", "2")
    assert code == 0; assert rows == fa.availability_rows(
        model_report(world, BASE, 14, depot="NORTH", limit=2))
    for flag, value, want_code, want_error in (("--depot", "NOWHERE", 1, "depot_not_found"),
                                               ("--limit", "0", 2, "bad_int")):
        code, document = run_cli_json(db, capsys, "report", "fleet-availability",
                                      "--at", stamp(BASE), flag, value)
        assert code == want_code and document["error"] == want_error
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "fleet-availability", "--at", "not-a-time")
    assert caught.value.code == 2  # argparse refuses garbage instants
