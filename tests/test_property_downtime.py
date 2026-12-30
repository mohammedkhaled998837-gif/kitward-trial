"""Property laws for downtime by cause: maintenance and transfer windows
are clipped to the half-open window and to registration, every second is
attributed to one cause (maintenance first, then earliest start, then
lowest source id), gross/overlap stay visible, scheduled/planned records
are only counted, cancelled count nowhere, and retired/lost or unborn
assets are excluded exactly. A rich seeded fleet is checked whole-report
against a first-principles model across random windows and filters."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

import conftest
from conftest import audit_count, insert_category, insert_depot, raises_code, run_cli_json
from kitward import asset_downtime
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
BASE = datetime(2026, 1, 1, tzinfo=UTC); CAUSES = ("maintenance", "transfer")  # noqa: E702

def moment(text: str) -> datetime: return datetime.fromisoformat(text.replace("Z", "+00:00"))
def stamp(when: datetime) -> str: return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def percent(part: int, total: int) -> float | None:  # exact half-up, 2dp
    return None if total <= 0 else ((2 * part * 10000 + total) // (2 * total)) / 100

class World:
    """Assets and downtime events mirrored in memory for the exact model."""
    def __init__(self, store: Store) -> None:
        self.store = store; self.run = store.connection.execute  # noqa: E702
        self.assets: list[dict[str, Any]] = []; self.events: list[dict[str, Any]] = []  # noqa: E702
        self.depots = {code: insert_depot(store, code, active=0 if code == "EAST" else 1)
                       for code in ("NORTH", "SOUTH", "EAST")}
        self.categories = {code: insert_category(store, code) for code in ("POWER", "TOOL", "LIFT")}
    def asset(self, code: str, depot: str = "NORTH", category: str = "POWER", *,
              status: str = "available", created: str = "2025-01-01T00:00:00Z") -> dict[str, Any]:
        entry = {"code": code, "depot": depot, "category": category, "status": status,
                 "created": moment(created)}
        entry["id"] = int(self.run(
            "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
            "deposit_cents, replacement_cents, status, created_at) "
            "VALUES (?, ?, ?, ?, 10000, 50000, 900000, ?, ?)",
            (code, f"Asset {code}", self.categories[category], self.depots[depot], status,
             created)).lastrowid or 0)
        self.assets.append(entry); return entry  # noqa: E702
    def by_code(self, c: str) -> dict[str, Any]: return next(a for a in self.assets if a["code"]==c)
    def order(self, code: str, starts: str, ends: str, kind: str = "repair",
              status: str = "done") -> dict[str, Any]:
        entry = {"asset_id": self.by_code(code)["id"], "cause": "maintenance", "kind": kind,
                 "status": status, "starts": moment(starts), "ends": moment(ends)}
        entry["id"] = int(self.run(
            "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (entry["asset_id"], kind, starts, ends, status, starts)).lastrowid or 0)
        self.events.append(entry); return entry  # noqa: E702
    def transfer(self, code: str, starts: str, ends: str,
                 status: str = "received") -> dict[str, Any]:
        entry = {"asset_id": self.by_code(code)["id"], "cause": "transfer", "kind": None,
                 "status": status, "starts": moment(starts), "ends": moment(ends)}
        entry["id"] = int(self.run(
            "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, "
            "ends_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (entry["asset_id"], self.depots["NORTH"], self.depots["SOUTH"], starts, ends,
             status, starts)).lastrowid or 0)
        self.events.append(entry); return entry  # noqa: E702

def merged(intervals: list[tuple[datetime, datetime]]) -> int:
    spans: list[tuple[datetime, datetime]] = []
    for starts, ends in sorted(intervals):
        overlap = bool(spans and starts <= spans[-1][1])
        spans[-1:] = ([(spans[-1][0], max(spans[-1][1], ends))] if overlap
                      else [*spans[-1:], (starts, ends)])
    return sum(int((ends - starts).total_seconds()) for starts, ends in spans)

def entry_model(world: World, asset: dict[str, Any], start: datetime,
                end: datetime) -> dict[str, Any]:
    effective = max(start, asset["created"]); window = int((end - effective).total_seconds())  # noqa: E702
    own = [e for e in world.events if e["asset_id"] == asset["id"]
           and e["status"] != "cancelled" and e["starts"] < end and e["ends"] > start]
    planned = {"scheduled_maintenance_orders": sum(1 for e in own if e["status"] == "scheduled"),
        "planned_transfers": sum(1 for e in own if e["status"] == "planned")}
    events = [{**e, "starts": starts, "ends": ends} for e in own
              if e["status"] not in ("scheduled", "planned")
              for starts, ends in [(max(e["starts"], effective), min(e["ends"], end))]
              if ends > starts]
    points = sorted({e["starts"] for e in events} | {e["ends"] for e in events})
    by_cause = {cause: 0 for cause in CAUSES}; by_kind: dict[str, int] = {}; downtime = 0  # noqa: E702
    for seg_start, seg_end in pairwise(points):
        covering = [e for e in events if e["starts"] <= seg_start and seg_end <= e["ends"]]
        if covering:
            winner = min(covering, key=lambda e: (CAUSES.index(e["cause"]), e["starts"], e["id"]))
            seconds = int((seg_end - seg_start).total_seconds()); downtime += seconds  # noqa: E702
            by_cause[winner["cause"]] += seconds
            if winner["cause"] == "maintenance":
                key = str(winner["kind"]).strip().casefold()
                by_kind[key] = by_kind.get(key, 0) + seconds
    causes = []
    for cause in CAUSES:
        own = [e for e in events if e["cause"] == cause]
        causes.append({"cause": cause, "event_count": len(own),
            "gross_seconds": merged([(e["starts"], e["ends"]) for e in own]),
            "attributed_seconds": by_cause[cause],
            "share_of_downtime_percent": percent(by_cause[cause], downtime),
            "percent_of_window": percent(by_cause[cause], window),
            "longest_event_seconds": max(
                (int((e["ends"] - e["starts"]).total_seconds()) for e in own), default=0)})
    kinds: dict[str, dict[str, Any]] = {}; spans: dict[str, list[Any]] = {}  # noqa: E702
    maintenance = sorted((e for e in events if e["cause"] == "maintenance"),
                         key=lambda e: (e["starts"], e["id"]))
    for event in maintenance:
        key = str(event["kind"]).strip().casefold()
        row = kinds.setdefault(key, {"kind": str(event["kind"]).strip(), "event_count": 0,
                                     "attributed_seconds": by_kind.get(key, 0)})
        row["event_count"] += 1; spans.setdefault(key, []).append((event["starts"], event["ends"]))  # noqa: E702
    for key, row in kinds.items():
        row["gross_seconds"] = merged(spans[key])
        row["share_of_downtime_percent"] = percent(row["attributed_seconds"], downtime)
    return {"asset_code": asset["code"], "depot_code": asset["depot"],
        "category_code": asset["category"], "status": asset["status"],
        "registered_at": stamp(asset["created"]), "partial_window": effective > start,
        "window_seconds": window, "downtime_seconds": downtime,
        "uptime_seconds": window - downtime, "downtime_percent": percent(downtime, window),
        "availability_percent": percent(window - downtime, window),
        "event_count": len(events), "causes": causes,
        "overlap_seconds": sum(c["gross_seconds"] for c in causes) - downtime,
        "maintenance_kinds": sorted(kinds.values(),
            key=lambda row: (-row["attributed_seconds"], row["kind"])), **planned}

def model(world: World, start: datetime, end: datetime, *, asset_code: str | None = None,
          depot_code: str | None = None, category_code: str | None = None,
          include_excluded: bool = False) -> dict[str, Any]:
    entries, excluded, not_in_service = [], 0, 0
    for asset in world.assets:
        scoped = ((asset_code is None or asset["code"] == asset_code)
                  and (depot_code is None or asset["depot"] == depot_code)
                  and (category_code is None or asset["category"] == category_code))
        unborn = scoped and asset["created"] >= end
        dead = (scoped and not unborn and not include_excluded
                and asset["status"] in ("retired", "lost"))
        not_in_service += unborn; excluded += dead  # noqa: E702
        if scoped and not unborn and not dead:
            entries.append(entry_model(world, asset, start, end))
    entries.sort(key=lambda e: (-e["downtime_seconds"], e["asset_code"]))
    fleet = sum(e["window_seconds"] for e in entries)
    downtime = sum(e["downtime_seconds"] for e in entries)
    causes = []
    for cause in CAUSES:
        rows = [next(c for c in e["causes"] if c["cause"] == cause) for e in entries]
        attributed = sum(r["attributed_seconds"] for r in rows)
        causes.append({"cause": cause, "event_count": sum(r["event_count"] for r in rows),
            "gross_seconds": sum(r["gross_seconds"] for r in rows),
            "attributed_seconds": attributed,
            "share_of_downtime_percent": percent(attributed, downtime),
            "percent_of_fleet_time": percent(attributed, fleet)})
    kind_totals: dict[str, dict[str, Any]] = {}
    for entry in entries:
        for kind in entry["maintenance_kinds"]:
            key = kind["kind"].strip().casefold()
            row = kind_totals.setdefault(key, {"kind": kind["kind"], "event_count": 0,
                                               "gross_seconds": 0, "attributed_seconds": 0})
            row.update({f: row[f] + kind[f] for f in
                        ("event_count", "gross_seconds", "attributed_seconds")})
    kinds = sorted(kind_totals.values(), key=lambda r: (-r["attributed_seconds"], r["kind"]))
    kinds = [{**row, "share_of_downtime_percent": percent(row["attributed_seconds"], downtime)}
             for row in kinds]
    return {"starts_at": stamp(start), "ends_at": stamp(end),
        "window_seconds": int((end - start).total_seconds()), "assets": entries,
        "totals": {"asset_count": len(entries), "excluded_assets": excluded,
            "excluded_not_in_service": not_in_service, "fleet_seconds": fleet,
            "downtime_seconds": downtime, "uptime_seconds": fleet - downtime,
            "downtime_percent": percent(downtime, fleet),
            "availability_percent": percent(fleet - downtime, fleet),
            "assets_with_downtime": sum(1 for e in entries if e["downtime_seconds"] > 0),
            "event_count": sum(e["event_count"] for e in entries),
            "overlap_seconds": sum(e["overlap_seconds"] for e in entries),
            "scheduled_maintenance_orders": sum(e["scheduled_maintenance_orders"] for e in entries),
            "planned_transfers": sum(e["planned_transfers"] for e in entries),
            "causes": causes, "maintenance_kinds": kinds}}

def rows_model(report: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for entry in report["assets"]:
        attributed = {c["cause"]: c["attributed_seconds"] for c in entry["causes"]}
        rows.append({field: entry[field] for field in (
            "asset_code", "depot_code", "category_code", "status", "window_seconds",
            "downtime_seconds", "uptime_seconds", "downtime_percent", "availability_percent",
            "event_count", "overlap_seconds")} | {
            "maintenance_seconds": attributed.get("maintenance", 0),
            "transfer_seconds": attributed.get("transfer", 0)})
    return rows

def build_world(store: Store) -> World:
    world = World(store); add = world.asset  # noqa: E702
    add("GEN-1"); add("SAW-1", status="retired")  # noqa: E702
    add("GEN-2", "SOUTH", "TOOL", status="maintenance", created="2026-02-15T00:00:00Z")
    add("DRILL-1", "EAST", "TOOL", status="lost"); add("gen-1", "EAST")  # noqa: E702
    add("EMPTY-1", "SOUTH", created="2027-01-01T00:00:00Z")
    add("A-2", category="TOOL", created="2026-03-10T00:00:00Z")
    order, move = world.order, world.transfer
    def day(month: int, date: int) -> str: return f"2026-{month:02d}-{date:02d}T00:00:00Z"
    order("GEN-1", "2025-12-20T00:00:00Z", day(1, 5), "Preventive")
    order("GEN-1", day(1, 10), day(1, 20), "Hydraulic leak")
    order("GEN-1", day(1, 15), day(1, 25), "hydraulic LEAK", "in_progress")
    order("GEN-1", day(1, 22), day(1, 23), "Repair")
    order("GEN-1", day(1, 12), day(1, 13), "service", "scheduled")
    order("GEN-1", day(1, 12), day(1, 20), "repair", "cancelled")
    move("GEN-1", day(1, 18), day(1, 28)); move("GEN-1", day(1, 12), day(1, 13), "planned")  # noqa: E702
    move("GEN-1", day(1, 12), day(1, 20), "cancelled")
    order("GEN-2", day(2, 1), day(3, 15), "Service")
    move("GEN-2", day(2, 20), day(2, 22), "in_transit")
    order("GEN-2", day(2, 1), day(2, 10), "service", "scheduled")
    move("GEN-2", day(3, 1), day(3, 2), "planned"); order("SAW-1", day(1, 5), day(1, 15))  # noqa: E702
    move("DRILL-1", day(1, 5), day(1, 20)); order("EMPTY-1", day(1, 5), day(1, 6))  # noqa: E702
    order("gen-1", day(1, 3), day(1, 4), " repair ")
    move("gen-1", "2026-01-03T12:00:00Z", day(1, 5))
    order("A-2", day(3, 1), day(3, 20), "Inspection")
    order("A-2", day(3, 5), day(3, 6), "service", "scheduled"); return world  # noqa: E702

def test_seeded_sweep_exact_model(store: Store) -> None:
    world = build_world(store); rng = random.Random(20261227); before = audit_count(store)  # noqa: E702
    filters: list[dict[str, str]] = [{}, {"depot_code": "NORTH"}, {"depot_code": "SOUTH"},
        {"depot_code": "EAST"}, {"category_code": "POWER"}, {"category_code": "TOOL"},
        {"category_code": "LIFT"}, {"asset_code": "GEN-1"}, {"asset_code": "gen-1"},
        {"asset_code": "SAW-1"}, {"asset_code": "EMPTY-1"},
        {"depot_code": "SOUTH", "category_code": "TOOL"}]
    cases = [(BASE + timedelta(days=50), BASE + timedelta(days=51), {}),
             (BASE - timedelta(days=10), BASE + timedelta(days=10), {}),
             (BASE + timedelta(days=60), BASE + timedelta(days=80), {}),
             (BASE, BASE + timedelta(days=31), {"depot_code": "EAST"})]
    for _ in range(160):
        start = BASE + timedelta(seconds=rng.randrange(-20 * 86400, 80 * 86400))
        end = start + timedelta(seconds=rng.choice(
            [1, 59, 3600, 86400, 7 * 86400, 31 * 86400, rng.randrange(1, 90 * 86400)]))
        cases.append((start, end, rng.choice(filters)))
    counters = {name: 0 for name in ("overlap", "partial", "excluded", "unborn", "planned",
                                     "zero", "full", "kinds", "clipped")}
    for index, (start, end, scope) in enumerate(cases):
        expected = model(world, start, end, **scope)
        assert asset_downtime.downtime_report(store, start, end, **scope) == expected
        assert asset_downtime.downtime_report(store, stamp(start), stamp(end), **scope) == expected
        tot = expected["totals"]; assets = expected["assets"]  # noqa: E702
        counters["overlap"] += tot["overlap_seconds"] > 0
        counters["partial"] += any(e["partial_window"] for e in assets)
        counters["excluded"] += tot["excluded_assets"] > 0
        counters["unborn"] += tot["excluded_not_in_service"] > 0
        counters["planned"] += tot["scheduled_maintenance_orders"] + tot["planned_transfers"] > 0
        counters["zero"] += any(e["downtime_seconds"] == 0 for e in assets)
        counters["full"] += any(e["window_seconds"] > 0
                                 and e["downtime_seconds"] == e["window_seconds"] for e in assets)
        counters["kinds"] += len(tot["maintenance_kinds"]) >= 2
        counters["clipped"] += any(
            e["status"] not in ("cancelled", "scheduled", "planned")
            and e["starts"] < end and e["ends"] > start
            and (e["starts"] < start or e["ends"] > end) for e in world.events)
        if index % 16 == 0:
            assert asset_downtime.downtime_rows(expected) == rows_model(expected)
            asset = rng.choice(world.assets)
            single = model(world, start, end, asset_code=asset["code"], include_excluded=True)
            if single["assets"]:
                assert asset_downtime.asset_downtime(store, f" {asset['code']} ", start, end) == {
                    "starts_at": stamp(start), "ends_at": stamp(end), **single["assets"][0]}
            else:
                with raises_code(ValidationError, "bad_time"):
                    asset_downtime.asset_downtime(store, asset["code"], start, end)
    assert all(count >= 3 for count in counters.values()) and audit_count(store) == before

def test_boundaries_attribution_and_rounding(store: Store) -> None:
    world = World(store); start, end = BASE, BASE + timedelta(seconds=800)  # noqa: E702
    def at(seconds: int) -> str: return stamp(BASE + timedelta(seconds=seconds))
    for code in ("TIE-A", "AAA-1", "FULL-1", "KIND-1", "KIND-2", "TOUCH-1", "BLANK-1", "START-1"):
        world.asset(code)
    world.asset("EDGE-1", created=at(400)); world.asset("FUT-1", created=at(800))  # noqa: E702
    world.asset("RETFUT-1", status="retired", created=at(800))
    world.asset("LAST-1", created=at(799)); order, move = world.order, world.transfer  # noqa: E702
    order("TIE-A", at(0), at(1)); order("AAA-1", at(0), at(1))  # noqa: E702
    order("FULL-1", at(-10), at(810)); move("FULL-1", at(0), at(800))  # noqa: E702
    order("EDGE-1", at(0), at(500))
    order("EDGE-1", at(0), at(100), "service", "scheduled")  # before registration: counted
    order("EDGE-1", at(-100), at(0), "service", "scheduled")  # touches start: not counted
    move("EDGE-1", at(800), at(900), "planned")  # touches end: not counted
    move("EDGE-1", at(799), at(900), "planned")
    order("KIND-1", at(0), at(100), "Beta"); order("KIND-1", at(0), at(100), "Alpha")  # noqa: E702
    order("KIND-1", at(100), at(150), "Alpha"); move("KIND-1", at(50), at(200))  # noqa: E702
    order("KIND-2", at(10), at(110), "Beta"); order("KIND-2", at(0), at(100), "Alpha")  # noqa: E702
    order("TOUCH-1", at(0), at(100)); move("TOUCH-1", at(100), at(200))  # noqa: E702
    order("BLANK-1", at(0), at(10), "   "); order("BLANK-1", at(10), at(20), "")  # noqa: E702
    order("LAST-1", at(790), at(810))
    report = asset_downtime.downtime_report(store, start, end)
    assert report == model(world, start, end)
    by_code = {e["asset_code"]: e for e in report["assets"]}; tie = by_code["TIE-A"]  # noqa: E702
    assert [tie["downtime_percent"], tie["availability_percent"]] == [0.13, 99.88]  # half-up
    codes = [e["asset_code"] for e in report["assets"]]
    assert codes.index("AAA-1") < codes.index("TIE-A")  # downtime tie: code order
    full, edge = by_code["FULL-1"], by_code["EDGE-1"]
    fields = ("downtime_seconds", "availability_percent", "overlap_seconds")
    assert [full[f] for f in fields] == [800, 0.0, 800]
    fields = ("partial_window", "window_seconds", "downtime_seconds")
    assert [edge[f] for f in fields] == [True, 400, 100]
    assert (edge["scheduled_maintenance_orders"], edge["planned_transfers"]) == (1, 1)
    kind1 = {k["kind"]: k["attributed_seconds"] for k in by_code["KIND-1"]["maintenance_kinds"]}
    assert kind1 == {"Beta": 100, "Alpha": 50}  # same start: lowest source id wins
    kind2 = {k["kind"]: k["attributed_seconds"] for k in by_code["KIND-2"]["maintenance_kinds"]}
    assert kind2 == {"Alpha": 100, "Beta": 10}  # earliest start wins over insertion order
    assert by_code["TOUCH-1"]["overlap_seconds"] == 0
    blank = by_code["BLANK-1"]["maintenance_kinds"][0]
    assert [blank["kind"], blank["event_count"]] == ["", 2]
    assert by_code["START-1"]["partial_window"] is False  # registered exactly at start
    assert by_code["LAST-1"]["window_seconds"] == by_code["LAST-1"]["downtime_seconds"] == 1
    totals = report["totals"]  # retired unborn counts as not-in-service first
    assert [totals["excluded_not_in_service"], totals["excluded_assets"]] == [2, 0]
    # Adjacent windows partition downtime with no gap and no double count.
    middle, t400 = BASE + timedelta(seconds=600), BASE + timedelta(seconds=400)
    fleet = asset_downtime.downtime_report
    left = fleet(store, t400, middle); right = fleet(store, middle, end)  # noqa: E702
    whole = fleet(store, t400, end)
    assert left == model(world, t400, middle); assert right == model(world, middle, end)  # noqa: E702
    assert whole == model(world, t400, end)
    down = [r["totals"]["downtime_seconds"] for r in (left, right, whole)]
    assert down[0] + down[1] == down[2]

def test_validation_precedence_and_spellings(store: Store) -> None:
    world = build_world(store); start, end = BASE, BASE + timedelta(days=31)  # noqa: E702
    fleet, valid, gone = asset_downtime.downtime_report, ValidationError, NotFoundError
    expected = model(world, start, end)
    for starts, ends in [(start, end), (stamp(start), stamp(end)),
            (" 2026-01-01T02:00:00+02:00 ", "2026-01-31T19:00:00-05:00"),
            ("2026-01-01T00:00:00z", "2026-02-01T00:00:00z"),
            (datetime(2026, 1, 1, 2, tzinfo=timezone(timedelta(hours=2))), end)]:
        assert fleet(store, starts, ends) == expected
    assert fleet(store, start, end, depot_code=" NORTH ") == model(
        world, start, end, depot_code="NORTH")
    for seconds in (1, 36500 * 86400):  # one-second and century-scale windows stay exact
        finish = start + timedelta(seconds=seconds)
        assert fleet(store, start, finish) == model(world, start, finish)
    bad: list[tuple[Any, Any, dict[str, Any], type[Exception], str]] = [
        (end, start, {}, valid, "bad_window"), (start, start, {}, valid, "bad_window"),
        ("2026-01-01T00:00:00.500Z", stamp(end), {}, valid, "bad_time"),
        (stamp(start), "2026-02-01T00:00:00.500Z", {}, valid, "bad_time"),
        (datetime(2026, 1, 1), end, {}, valid, "bad_time"),
        (start.replace(microsecond=1), end, {}, valid, "bad_time"),
        ("2026-01-01", stamp(end), {}, valid, "bad_time"),
        ("", stamp(end), {}, valid, "bad_time"), ("not-a-time", stamp(end), {}, valid, "bad_time"),
        (None, end, {}, valid, "bad_time"), (20260101, end, {}, valid, "bad_time"),
        (datetime(2026, 1, 1, tzinfo=conftest.OffsetlessTz()), end, {}, valid, "bad_time"),
        (datetime(2026, 1, 1, tzinfo=conftest.BrokenTz()), end, {}, valid, "bad_time"),
        (datetime(2026, 1, 1, tzinfo=conftest.WideTz()), end, {}, valid, "bad_time"),
        ("x" * 5000, end, {}, valid, "bad_time"), (start, "x" * 5000, {}, valid, "bad_time"),
        (start, b"2026-02-01", {}, valid, "bad_time"),
        ("garbage", "also-garbage", {}, valid, "bad_time"),  # start judged first
        (end, "garbage", {}, valid, "bad_time"),
        (end, start, {"depot_code": "EAST-9"}, valid, "bad_window"),  # window before filters
        (start, end, {"asset_code": "NOPE-1", "depot_code": "EAST-9"}, gone, "asset_not_found"),
        (start, end, {"depot_code": "EAST-9", "category_code": "LIFT-9"}, gone, "depot_not_found"),
        (start, end, {"category_code": "LIFT-9"}, gone, "category_not_found"),
        (start, end, {"asset_code": "NOPE-1", "category_code": "bad code!"}, valid, "bad_code"),
        (start, end, {"asset_code": ""}, valid, "blank"),
        (start, end, {"depot_code": 123}, valid, "blank"),
        (start, end, {"category_code": "x" * 65}, valid, "too_long"),
        (start, end, {"asset_code": "gen-9"}, gone, "asset_not_found")]  # case-sensitive
    before = audit_count(store)
    for starts, ends, scope, error, code in bad:
        with raises_code(error, code) as caught:
            fleet(store, starts, ends, **scope)
        assert len(str(caught.value)) < 300
    # Single view: code shape before window, window before existence.
    for code_value, starts, ends, error, code in [
            ("bad code!", end, start, valid, "bad_code"),
            ("", end, start, valid, "blank"), (None, start, end, valid, "blank"),
            ("x" * 65, start, end, valid, "too_long"),
            ("x" * 64, start, end, gone, "asset_not_found"),
            ("NOPE-1", end, start, valid, "bad_window"),
            ("NOPE-1", "garbage", end, valid, "bad_time"),
            ("EMPTY-1", start, end, valid, "bad_time")]:  # unborn in window
        with raises_code(error, code) as caught:
            asset_downtime.asset_downtime(store, code_value, starts, ends)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    assert audit_count(store) == before

def test_rows_foreign_and_current_register(store: Store) -> None:
    world = build_world(store); start, end = BASE, BASE + timedelta(days=31)  # noqa: E702
    report = asset_downtime.downtime_report(store, start, end)
    rows = asset_downtime.downtime_rows(report)
    assert rows == rows_model(model(world, start, end))
    assert list(rows[0]) == ["asset_code", "depot_code", "category_code", "status",
        "window_seconds", "downtime_seconds", "uptime_seconds", "downtime_percent",
        "availability_percent", "event_count", "overlap_seconds", "maintenance_seconds",
        "transfer_seconds"]
    for foreign in ({}, {"assets": "nope"}, {"assets": [[]]}, {"assets": [{}]}, None, []):
        with raises_code(ValidationError, "bad_report"):
            asset_downtime.downtime_rows(foreign)  # type: ignore[arg-type]
    # Recode, move and retire: history follows the asset id, fleet drops it,
    # the single view still answers with the current register shown.
    gen = world.by_code("GEN-1")
    world.run("UPDATE assets SET code = 'GEN-9', depot_id = ?, category_id = ?, "
              "status = 'retired' WHERE id = ?",
              (world.depots["SOUTH"], world.categories["TOOL"], gen["id"]))
    gen.update(code="GEN-9", depot="SOUTH", category="TOOL", status="retired")
    assert asset_downtime.downtime_report(store, start, end) == model(world, start, end)
    single = model(world, start, end, asset_code="GEN-9", include_excluded=True)["assets"][0]
    assert asset_downtime.asset_downtime(store, "GEN-9", start, end) == {
        "starts_at": stamp(start), "ends_at": stamp(end), **single}
    with raises_code(NotFoundError, "asset_not_found"):
        asset_downtime.asset_downtime(store, "GEN-1", start, end)
    # Depot and category renames flow into every entry at once.
    world.run("UPDATE depots SET code = 'SOUTH-9' WHERE id = ?", (world.depots["SOUTH"],))
    world.depots["SOUTH-9"] = world.depots.pop("SOUTH")
    for asset in world.assets:
        if asset["depot"] == "SOUTH":
            asset["depot"] = "SOUTH-9"
    assert asset_downtime.downtime_report(store, start, end, depot_code="SOUTH-9") == model(
        world, start, end, depot_code="SOUTH-9")
    # Status and kind edits reprice the same window immediately.
    scheduled = next(e for e in world.events if e["status"] == "scheduled"
                     and e["asset_id"] == world.by_code("A-2")["id"])
    world.run("UPDATE maintenance_orders SET status = 'done', kind = 'INSPECTION' WHERE id = ?",
              (scheduled["id"],))
    scheduled.update(status="done", kind="INSPECTION")
    planned = next(e for e in world.events if e["status"] == "planned")
    world.run("UPDATE transfers SET status = 'received' WHERE id = ?", (planned["id"],))
    planned["status"] = "received"; march = (BASE + timedelta(days=59), BASE + timedelta(days=90))  # noqa: E702
    assert asset_downtime.downtime_report(store, *march) == model(world, *march)
    # Registration and status edits move assets in and out of the fleet.
    empty, saw = world.by_code("EMPTY-1"), world.by_code("SAW-1")
    world.run("UPDATE assets SET created_at = '2025-01-01T00:00:00Z' WHERE id = ?", (empty["id"],))
    empty["created"] = moment("2025-01-01T00:00:00Z")
    world.run("UPDATE assets SET status = 'available' WHERE id = ?", (saw["id"],))
    saw["status"] = "available"
    assert asset_downtime.downtime_report(store, start, end) == model(world, start, end)

def test_empty_excluded_and_filter_exact(store: Store) -> None:
    report = asset_downtime.downtime_report(store, BASE, BASE + timedelta(days=10))
    assert report["assets"] == [] and report["window_seconds"] == 864000
    assert report["totals"] == {"asset_count": 0, "excluded_assets": 0,
        "excluded_not_in_service": 0, "fleet_seconds": 0, "downtime_seconds": 0,
        "uptime_seconds": 0, "downtime_percent": None, "availability_percent": None,
        "assets_with_downtime": 0, "event_count": 0, "overlap_seconds": 0,
        "scheduled_maintenance_orders": 0, "planned_transfers": 0,
        "causes": [{"cause": cause, "event_count": 0, "gross_seconds": 0,
                    "attributed_seconds": 0, "share_of_downtime_percent": None,
                    "percent_of_fleet_time": None} for cause in CAUSES],
        "maintenance_kinds": []}
    world = World(store)
    world.asset("DEAD-1", status="retired"); world.asset("GONE-1", "EAST", "TOOL", status="lost")  # noqa: E702
    world.asset("FUT-1", created="2027-01-01T00:00:00Z")
    world.order("DEAD-1", "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z")
    world.order("DEAD-1", "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z", "service", "scheduled")
    start, end = BASE, BASE + timedelta(days=31)
    report = asset_downtime.downtime_report(store, start, end)
    assert report == model(world, start, end); tot = report["totals"]  # noqa: E702
    assert [tot["excluded_assets"], tot["excluded_not_in_service"]] == [2, 1]
    assert tot["scheduled_maintenance_orders"] == 0  # excluded asset: not summed
    # An existing but empty category answers an exact empty fleet, and an
    # inactive depot still lists its working assets.
    assert asset_downtime.downtime_report(store, start, end, category_code="LIFT") == model(
        world, start, end, category_code="LIFT")
    world.asset("EAST-1", "EAST")
    world.order("EAST-1", "2026-01-02T00:00:00Z", "2026-01-04T00:00:00Z")
    east = asset_downtime.downtime_report(store, start, end, depot_code="EAST")
    assert east == model(world, start, end, depot_code="EAST")
    assert [e["asset_code"] for e in east["assets"]] == ["EAST-1"]

def test_cli_law(store: Store, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world = build_world(store); db = str(tmp_path / "kitward.db")  # noqa: E702
    start, end = BASE, BASE + timedelta(days=31); expected = model(world, start, end)  # noqa: E702
    code, doc = run_cli_json(db, capsys, "report", "downtime",
                             "--from", stamp(start), "--to", stamp(end))
    assert code == 0 and doc == expected  # downtime present still answers 0
    code, doc = run_cli_json(db, capsys, "report", "downtime-rows",
                             "--from", "2026-01-01T02:00:00+02:00", "--to", stamp(end))
    assert code == 0 and doc == rows_model(expected)
    for args, scope in [(("--asset", "GEN-1"), {"asset_code": "GEN-1"}),
                        (("--depot", "SOUTH"), {"depot_code": "SOUTH"}),
                        (("--category", "TOOL"), {"category_code": "TOOL"}),
                        (("--depot", "SOUTH", "--category", "TOOL"),
                         {"depot_code": "SOUTH", "category_code": "TOOL"})]:
        code, doc = run_cli_json(db, capsys, "report", "downtime", "--from", stamp(start),
                                 "--to", stamp(end), *args)
        assert code == 0 and doc == model(world, start, end, **scope)
    for args, error in [(("--asset", "NOPE-1"), "asset_not_found"),
                        (("--depot", "EAST-9"), "depot_not_found"),
                        (("--category", "LIFT-9"), "category_not_found")]:
        code, doc = run_cli_json(db, capsys, "report", "downtime", "--from", stamp(start),
                                 "--to", stamp(end), *args)
        assert code == 1 and doc["error"] == error, doc
    code, doc = run_cli_json(db, capsys, "report", "downtime",
                             "--from", stamp(end), "--to", stamp(start))
    assert code == 2 and doc["error"] == "bad_window", doc
    for starts in ("2026-01-01T00:00:00", "garbage"):
        with pytest.raises(SystemExit) as caught:
            run_cli_json(db, capsys, "report", "downtime", "--from", starts, "--to", stamp(end))
        assert caught.value.code == 2
