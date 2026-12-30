"""Property depot efficiency: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (assert_depot_cli_law, depot_small_store, BrokenTz, OffsetlessTz, WideTz, audit_count, raises_code, fraction_2dp_or_none as present, stamp,
    md_h as D,
    unchanged, ratio_2dp as ratio, percent_2dp as percent, per_day_2dp as per_day, seed_depot_survey_world,
)
from kitward import depot_efficiency as eff
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
DEPOTS = [("NORTH", 1), ("SOUTH", 1), ("EAST", 0), ("WEST", 1), ("YARD", 1)]
ASSETS = [("GEN-1", 0, "available", 900000), ("GEN-2", 0, "available", 0), ("DRILL-1", 1, "available", 120000), ("SAW-1", 1, "retired", 80000), ("PUMP-1", 2, "maintenance", 50000), ("MIX-1", 4, "lost", 30000)]  # code, depot, status, replacement
# lines, starts, ends, status, due, returned, charges (cents, created), survey (score, at)
RES = [((0,), D(2, 2), D(2, 4), "confirmed", D(2, 4), D(2, 5), ((20001, D(2, 2)), (10000, D(2, 5))), (5, D(2, 6))),
    ((2,), D(2, 2), D(2, 3), "fulfilled", D(2, 3), D(2, 3), ((4000, D(2, 2)),), (2, D(2, 4))),
    ((1, 2), D(2, 3), D(2, 5), "confirmed", D(2, 5), None, ((38001, D(2, 3)), (-501, D(2, 4)), (-1001, D(2, 4))), None),
    ((), D(2, 2), D(2, 3), "confirmed", D(2, 3), D(2, 3), ((333, D(2, 3)),), (1, D(2, 4))),
    ((4,), D(1, 30), D(2, 3), "confirmed", D(2, 3), D(2, 2), ((9000, D(1, 31)),), (4, D(2, 3))),
    ((3,), D(2, 6), D(2, 8), "draft", D(2, 8), None, ((7000, D(2, 6)),), None),
    ((0, 1, 2), D(3, 1), D(3, 4), "cancelled", D(3, 4), D(3, 6), ((30002, D(3, 1)), (-2, D(3, 2))), (3, D(3, 7))),
    ((1,), D(2, 10), D(2, 12), "expired", D(2, 12), None, ((-5000, D(2, 10)),), None),
    ((1,), D(4, 1), D(4, 2), "confirmed", D(4, 2), D(4, 2), ((10**12, D(4, 1)),), (5, D(4, 3))),
    ((2, 3), D(2, 15), D(2, 17), "confirmed", D(2, 17), D(2, 17), ((8001, D(2, 15)), (1001, D(2, 15)), (-1001, D(2, 16))), None),
    ((4, 0), D(2, 20), D(2, 22), "confirmed", D(2, 22), D(2, 25), ((11001, D(2, 20)),), (2, D(2, 26))),
    ((3,), D(12, 30, y=2025), D(1, 2), "fulfilled", D(1, 2), D(1, 2), ((6000, D(12, 31, y=2025)),), (4, D(1, 3))),
    ((0,), D(5, 10), D(5, 11), "confirmed", D(5, 11), None, ((5000, D(5, 10)),), None),
    ((5,), D(2, 2), D(2, 3), "cancelled", D(2, 3), D(2, 3), ((0, D(2, 2)),), None),
    ((0,), D(2, 2), D(2, 4), "confirmed", D(2, 4), D(2, 4), ((1000, D(2, 2)),), None)]  # overlap: NORTH over 100%
MAINT = [(0, D(2, 3), "done", 7500), (2, D(2, 3), "done", 2000), (4, D(1, 15), "done", 3000), (1, D(2, 3), "scheduled", 9999), (3, D(3, 2), "done", 4500), (0, D(2, 4), "cancelled", 1111), (2, D(4, 1), "done", 10**9), (1, D(2, 20), "done", 60000), (5, D(2, 2), "done", 0)]
TRANSFERS = [(3, 1, 0, D(2, 4), "received"), (0, 0, 1, D(2, 5), "in_transit"), (4, 2, 0, D(3, 1), "received"), (5, 4, 1, D(2, 2), "received"), (2, 1, 4, D(4, 1), "cancelled"), (1, 0, 4, D(2, 20), "planned")]  # asset, from, to, starts, status
DELIVERIES = [(0, "done", D(2, 3)), (2, "done", D(2, 4)), (2, "failed", D(2, 4)), (9, "done", D(2, 16)), (3, "done", D(2, 2)), (10, "scheduled", None), (8, "done", D(4, 1)), (6, "done", D(3, 2))]  # reservation, status, completed
WORK = ("checkouts", "returns", "maintenance_orders_done", "transfers_in", "transfers_out", "deliveries_done")
def seed(store):
    return seed_depot_survey_world(store, DEPOTS, ASSETS, RES, MAINT, transfers=TRANSFERS, deliveries=DELIVERIES)
def raw_rows(start, end):
    window = int((end - start).total_seconds()); rows = []
    for index, (code, active) in enumerate(DEPOTS):
        homed = [a for a in ASSETS if a[1] == index]
        rows.append({"depot_code": code, "name": f"{code.title()} depot", "active": bool(active), "asset_count": len(homed),
            "rentable": sum(1 for a in homed if a[2] in ("available", "maintenance")),
            "unrentable": sum(1 for a in homed if a[2] in ("retired", "lost")),
            "replacement_cents": sum(a[3] for a in homed), "booked_seconds": 0, "capacity_seconds": len(homed) * window,
            "revenue_cents": 0, "maintenance_cost_cents": 0, "due_lines": 0, "overdue_lines": 0, "surveys": [],
            **dict.fromkeys(WORK, 0)})
    unattributed = 0
    for lines, starts, ends, status, due, returned, charges, survey in RES:
        if status in ("confirmed", "fulfilled"):
            overlap = max(0, int((min(end, ends) - max(start, starts)).total_seconds()))
            for line in lines: rows[ASSETS[line][1]]["booked_seconds"] += overlap
        for amount, created in charges:
            if not start <= created < end: continue
            if not lines: unattributed += amount; continue
            share = abs(amount) // len(lines) * (1 if amount >= 0 else -1)
            first = min(lines, key=lambda i: (DEPOTS[ASSETS[i][1]][0], ASSETS[i][0]))
            for line in lines: rows[ASSETS[line][1]]["revenue_cents"] += share
            rows[ASSETS[first][1]]["revenue_cents"] += amount - share * len(lines)
        if start <= due < end:
            overdue = (returned is not None and returned > due) or (returned is None and due < end)
            for line in lines: rows[ASSETS[line][1]]["due_lines"] += 1; rows[ASSETS[line][1]]["overdue_lines"] += int(overdue)
        if survey and start <= survey[1] < end:
            for depot in {ASSETS[line][1] for line in lines}: rows[depot]["surveys"].append(survey[0])
        touched = {ASSETS[line][1] for line in lines}
        if start <= starts < end:
            for depot in touched: rows[depot]["checkouts"] += 1
        if returned is not None and start <= returned < end:
            for depot in touched: rows[depot]["returns"] += 1
    for asset, starts, status, cost in MAINT:
        if status == "done" and start <= starts < end:
            rows[ASSETS[asset][1]]["maintenance_cost_cents"] += cost; rows[ASSETS[asset][1]]["maintenance_orders_done"] += 1
    for _asset, frm, to, starts, status in TRANSFERS:
        if status == "received" and start <= starts < end: rows[frm]["transfers_out"] += 1; rows[to]["transfers_in"] += 1
    for res, status, completed in DELIVERIES:
        if status == "done" and completed is not None and start <= completed < end:
            for depot in {ASSETS[line][1] for line in RES[res][0]}: rows[depot]["deliveries_done"] += 1
    for row in rows: row["profit_cents"] = row["revenue_cents"] - row["maintenance_cost_cents"]
    return rows, unattributed
def metrics(count, booked, capacity, revenue, maintenance, profit, replacement):
    idle = capacity - booked
    return {"booked_seconds": booked, "capacity_seconds": capacity, "idle_seconds": idle, "booked_days": present(Fraction(booked, 86400)), "capacity_days": present(Fraction(capacity, 86400)), "idle_days": present(Fraction(idle, 86400)), "utilization_percent": percent(booked, capacity), "idle_percent": percent(idle, capacity), "revenue_cents": revenue, "maintenance_cost_cents": maintenance, "profit_cents": profit, "revenue_per_asset_cents": ratio(revenue, count), "profit_per_asset_cents": ratio(profit, count), "revenue_per_capacity_day_cents": per_day(revenue, capacity), "profit_per_capacity_day_cents": per_day(profit, capacity), "revenue_per_booked_day_cents": per_day(revenue, booked), "profit_per_booked_day_cents": per_day(profit, booked), "maintenance_per_booked_day_cents": per_day(maintenance, booked), "capital_turnover_percent": percent(revenue, replacement), "profit_on_capital_percent": percent(profit, replacement), "maintenance_cost_ratio_percent": percent(maintenance, revenue)}
def model(start, end, limit=None):
    rows, unattributed = raw_rows(start, end); window = int((end - start).total_seconds())
    fleet = {k: sum(r[k] for r in rows) for k in ("asset_count", "booked_seconds", "capacity_seconds", "revenue_cents",
        "maintenance_cost_cents", "profit_cents", "due_lines", "overdue_lines", "replacement_cents")}
    fleet_rate = Fraction(fleet["revenue_cents"], fleet["capacity_seconds"]) if fleet["revenue_cents"] > 0 and fleet["capacity_seconds"] > 0 else None
    fleet_maint = Fraction(fleet["maintenance_cost_cents"] * 100, fleet["revenue_cents"]) if fleet["revenue_cents"] > 0 else None
    fleet_over = Fraction(fleet["overdue_lines"] * 100, fleet["due_lines"]) if fleet["due_lines"] > 0 else None
    entries = []
    for row in rows:
        index = Fraction(row["revenue_cents"], row["capacity_seconds"]) / fleet_rate * 100 if fleet_rate is not None and row["capacity_seconds"] > 0 else None
        maint_ratio = Fraction(row["maintenance_cost_cents"] * 100, row["revenue_cents"]) if row["revenue_cents"] > 0 else None
        over_rate = Fraction(row["overdue_lines"] * 100, row["due_lines"]) if row["due_lines"] > 0 else None
        band = "unrated" if not row["asset_count"] or index is None else "leading" if index >= 110 else "efficient" if index >= 90 else "below_fleet" if index >= 70 else "lagging"
        idle = row["capacity_seconds"] - row["booked_seconds"]
        flags = ((not row["active"], "inactive"), (row["asset_count"] == 0, "no_assets"), (row["capacity_seconds"] > 0 and row["booked_seconds"] == 0, "no_bookings"), (row["capacity_seconds"] > 0 and idle * 2 > row["capacity_seconds"], "idle_majority"), (row["unrentable"] > 0, "unrentable_assets"), (row["profit_cents"] < 0, "loss_making"), (index is not None and index >= 110, "revenue_efficiency_above_fleet"), (index is not None and index < 90, "revenue_efficiency_below_fleet"), (maint_ratio is not None and fleet_maint is not None and maint_ratio > fleet_maint, "maintenance_heavy"), (over_rate is not None and fleet_over is not None and over_rate > fleet_over, "overdue_above_fleet"))
        entry = {"depot_code": row["depot_code"], "name": row["name"], "active": row["active"], "rank": None, "band": band, "efficiency_index": present(index), "asset_count": row["asset_count"], "rentable_asset_count": row["rentable"], "unrentable_asset_count": row["unrentable"], "replacement_cents": row["replacement_cents"]}
        entry.update(metrics(row["asset_count"], row["booked_seconds"], row["capacity_seconds"], row["revenue_cents"], row["maintenance_cost_cents"], row["profit_cents"], row["replacement_cents"]))
        for name, part, key in (("asset_share_percent", row["asset_count"], "asset_count"), ("booked_share_percent", row["booked_seconds"], "booked_seconds"), ("capital_share_percent", row["replacement_cents"], "replacement_cents"), ("revenue_share_percent", row["revenue_cents"], "revenue_cents"), ("profit_share_percent", row["profit_cents"], "profit_cents")): entry[name] = percent(part, fleet[key])
        scores = row["surveys"]
        entry.update({"due_lines": row["due_lines"], "overdue_lines": row["overdue_lines"], "overdue_rate_percent": percent(row["overdue_lines"], row["due_lines"]), "survey_count": len(scores), "survey_average_score": present(Fraction(sum(scores), len(scores))) if scores else None, "survey_low_score_count": sum(1 for s in scores if s <= 2), "reasons": [name for flagged, name in flags if flagged]})
        entry.update({key: row[key] for key in WORK}); entries.append(entry)
    rated = sorted((e for e in entries if e["asset_count"] > 0),
        key=lambda e: (-Fraction(e["revenue_cents"], e["capacity_seconds"]), -Fraction(e["profit_cents"], e["asset_count"]), e["depot_code"]))
    for position, entry in enumerate(rated, 1): entry["rank"] = position
    unrated = sorted((e for e in entries if e["asset_count"] == 0), key=lambda e: e["depot_code"])
    ranked = rated + unrated
    totals = {"asset_count": fleet["asset_count"], "rentable_asset_count": sum(r["rentable"] for r in rows), "unrentable_asset_count": sum(r["unrentable"] for r in rows), "replacement_cents": fleet["replacement_cents"], "window_days": present(Fraction(window, 86400)), "due_lines": fleet["due_lines"], "overdue_lines": fleet["overdue_lines"], "overdue_rate_percent": percent(fleet["overdue_lines"], fleet["due_lines"])}
    totals.update(metrics(fleet["asset_count"], fleet["booked_seconds"], fleet["capacity_seconds"], fleet["revenue_cents"], fleet["maintenance_cost_cents"], fleet["profit_cents"], fleet["replacement_cents"]))
    totals.update({key: sum(r[key] for r in rows) for key in WORK})
    money = {"revenue_cents": unattributed, "maintenance_cost_cents": 0, "profit_cents": unattributed}
    return {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": window, "depots": ranked[:limit] if limit is not None else ranked, "depot_count": len(entries), "rated_count": len(rated), "unrated_count": len(unrated), "totals": totals, "unattributed": money, "reconciled_totals": {k: totals[k] + money[k] for k in money}}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store)
    with unchanged(store, audit_count):
        rng = random.Random(20260202)
        fixed = [(D(1, 10), D(1, 12)), (D(2, 10), D(2, 11)), (D(2, 2), D(3, 10)), (D(4, 1), D(4, 3)), (D(12, 30, y=2025), D(1, 5)), (D(2, 2), D(2, 2) + timedelta(seconds=1)), (D(2, 2), D(2, 3)), (D(1, 30), D(2, 1)), (D(1, 12), D(1, 14)), (D(6, 1), D(6, 3)), (D(2, 2), D(2, 4)), (D(2, 3), D(2, 4)), (D(2, 2), D(2, 3, 10))]
        cases = [(s, e, limit) for (s, e), limit in zip(fixed, (None, 1, 2, 4, 1000, None, 3, None, 2, None, None, 5, None), strict=True)]
        for _ in range(160):
            start = D(12, 28, y=2025) + timedelta(days=rng.randrange(160), hours=rng.choice((0, 1, 7, 23)))
            cases.append((start, start + timedelta(days=rng.randrange(1, 70), hours=rng.choice((0, 3, 11))), rng.choice((None, 1, 2, 3, 4, 5, 1000))))
        bands: set[str] = set(); reasons: set[str] = set()
        cnt = dict.fromkeys(("truncated", "unrated", "unattributed", "negative_fleet", "zero_booked", "throughput", "over100"), 0)
        for start, end, limit in cases:
            expected = model(start, end, limit); assert eff.efficiency_report(store, start, end, limit=limit) == expected
            bands.update(e["band"] for e in expected["depots"]); reasons.update(r for e in expected["depots"] for r in e["reasons"])
            cnt["truncated"] += limit is not None and len(expected["depots"]) < expected["depot_count"]
            cnt["unrated"] += expected["unrated_count"] > 0; cnt["unattributed"] += expected["unattributed"]["revenue_cents"] != 0
            cnt["negative_fleet"] += expected["totals"]["profit_cents"] < 0; cnt["zero_booked"] += expected["totals"]["booked_seconds"] == 0
            cnt["throughput"] += sum(expected["totals"][k] for k in WORK) > 0
            cnt["over100"] += any((e["utilization_percent"] or 0) > 100 for e in expected["depots"])
    assert {"leading", "efficient", "below_fleet", "lagging", "unrated"} <= bands, bands
    assert {"inactive", "no_assets", "no_bookings", "idle_majority", "unrentable_assets", "loss_making",
        "maintenance_heavy", "overdue_above_fleet"} <= reasons, reasons
    assert all(value >= 3 for value in cnt.values()), cnt
small_store = depot_small_store
def test_boundaries_validation_rows_single(store: Store, tmp_path: Any) -> None:
    empty = eff.efficiency_report(store, D(2, 2), D(2, 9))
    assert empty["depots"] == [] and empty["depot_count"] == 0 and empty["totals"]["utilization_percent"] is None
    assert empty["totals"]["revenue_per_capacity_day_cents"] is None and empty["reconciled_totals"]["profit_cents"] == 0
    seed(store); start, end = D(2, 2), D(3, 10); expected = model(start, end)
    for starts, ends in (("2026-02-02T11:00:00+02:00", stamp(end)), (stamp(start).lower(), stamp(end)), (f"  {stamp(start)}  ", stamp(end)), (start.astimezone(timezone(timedelta(hours=-5))), end)):
        assert eff.efficiency_report(store, starts, ends) == expected
    assert eff.efficiency_report(store, start, start + timedelta(days=3660)) == model(start, start + timedelta(days=3660))
    rows = eff.efficiency_rows(expected)
    assert rows == [{**e, "reasons": ";".join(e["reasons"])} for e in expected["depots"]]
    for foreign in ({}, {"depots": "x"}, {"depots": [{"depot_code": "NORTH"}]}):
        with raises_code(ValidationError, "bad_report"): eff.efficiency_rows(foreign)  # type: ignore[arg-type]
    for entry in expected["depots"]:
        assert eff.depot_efficiency(store, f"  {entry['depot_code']}  ", start, end) == {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": expected["window_seconds"], "depot": entry, "totals": expected["totals"]}
    # Precedence: limit before window; code shape, then window, then existence.
    with raises_code(ValidationError, "bad_int"): eff.efficiency_report(store, end, start, limit=0)
    for bad_limit in (0, -1, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"): eff.efficiency_report(store, start, end, limit=bad_limit)  # type: ignore[arg-type]
    for args, error, code in ((("bad code!", end, start), ValidationError, "bad_code"), (("WESTX", end, start), ValidationError, "bad_window"), (("unattributed", start, end), NotFoundError, "depot_not_found"), (("north", start, end), NotFoundError, "depot_not_found")):
        with raises_code(error, code): eff.depot_efficiency(store, *args)
    for args in ((end, start), (start, start)):
        with raises_code(ValidationError, "bad_window"): eff.efficiency_report(store, *args)
    bad_instants = ("2026-02-02T09:00:00.500Z", "2026-02-02T09:00:00", "2026-02-02", "", "x" * 5000, 7, b"2026-02-02T09:00:00Z",
        start.replace(microsecond=1), start.replace(tzinfo=None), start.replace(tzinfo=OffsetlessTz()), start.replace(tzinfo=BrokenTz()), start.replace(tzinfo=WideTz()))
    for bad in bad_instants:
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time", short=True): eff.efficiency_report(store, *args)  # type: ignore[arg-type]
    # Equal capacity: indices land exactly on the 110/90/70 band edges.
    bands = small_store(tmp_path / "bands.db", (("AAA", 1100, 0), ("BBB", 900, 0), ("CCC", 700, 0), ("DDD", 1300, 0)))
    got = {e["depot_code"]: (e["efficiency_index"], e["band"]) for e in eff.efficiency_report(bands, D(2, 2), D(2, 12))["depots"]}
    assert got == {"AAA": (110.0, "leading"), "BBB": (90.0, "efficient"), "CCC": (70.0, "below_fleet"), "DDD": (130.0, "leading")}; bands.close()
    tie = small_store(tmp_path / "tie.db", (("AAA", 1000, 500), ("ZZZ", 1000, 0), ("MMM", 1000, 0), ("EMPTY", None, 0)))
    ranked = eff.efficiency_report(tie, D(2, 2), D(2, 12))["depots"]
    assert [(e["depot_code"], e["rank"]) for e in ranked] == [("MMM", 1), ("ZZZ", 2), ("AAA", 3), ("EMPTY", None)]; tie.close()
    broke = small_store(tmp_path / "broke.db", (("AAA", 0, 1000),))
    row = eff.efficiency_report(broke, D(2, 2), D(2, 12))["depots"][0]
    assert (row["rank"], row["band"], row["efficiency_index"]) == (1, "unrated", None)
    assert row["maintenance_cost_ratio_percent"] is None and "loss_making" in row["reasons"]; broke.close()
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    assert_depot_cli_law(tmp_path, capsys, eff.efficiency_report, eff.efficiency_rows, "depot-efficiency")
