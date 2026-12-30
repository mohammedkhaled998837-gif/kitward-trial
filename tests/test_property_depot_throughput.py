"""Property depot throughput: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (OffsetlessTz, audit_count, cli_ok, insert_asset, insert_category, insert_customer, insert_depot, raises_code, run_cli_json, seed_cli)
from kitward import depot_throughput as thr
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(m, d, h=9, y=2026): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def present(fr):  # exact fraction presented half away from zero at 2dp
    if fr is None: return None
    s = fr * 100; whole = (2 * abs(s.numerator) + s.denominator) // (2 * s.denominator); return (-whole if s < 0 else whole) / 100
def pct(part, whole): return present(Fraction(part * 100, whole)) if whole > 0 else None
DEPOTS = [("NORTH", 1), ("SOUTH", 1), ("EAST", 0), ("WEST", 1), ("YARD", 1)]
ASSETS = [("GEN-1", 0, "available"), ("GEN-2", 0, "available"), ("DRILL-1", 1, "available"), ("SAW-1", 1, "retired"), ("PUMP-1", 2, "maintenance"), ("MIX-1", 4, "lost")]
RENT = [((0,), D(2, 2), D(2, 4), D(2, 5)), ((2,), D(2, 2), D(2, 3), D(2, 3)), ((1, 2), D(2, 3), D(2, 5), None), ((), D(2, 2), D(2, 3), D(2, 4)),  # lines, out, due, returned
    ((4,), D(1, 30), D(2, 3), D(2, 2)), ((3,), D(2, 6), D(2, 8), None), ((0, 1, 2), D(3, 1), D(3, 4), D(3, 6)), ((1,), D(2, 10), D(2, 12), D(2, 12)),
    ((5,), D(2, 2), D(2, 3), D(2, 3)), ((2, 3), D(2, 15), D(2, 17), D(2, 16)), ((4, 0), D(2, 20), D(2, 22), D(2, 25)), ((3,), D(12, 30, y=2025), D(1, 2), D(1, 2)),
    ((0,), D(5, 10), D(5, 11), None), ((2,), D(2, 8), D(2, 9), D(2, 7)), ((0, 3), D(2, 18), D(2, 19), None), ((1,), D(2, 12), D(2, 12, 12), D(2, 12, 12))]
JOBS = [(0, "delivery", "done", D(2, 2)), (0, "collection", "done", D(2, 5)), (2, "delivery", "done", D(2, 3)), (2, "collection", "failed", None),  # rental, kind, status, completed
    (3, "delivery", "done", D(2, 2)), (6, "collection", "done", D(3, 6)), (7, "delivery", "done", D(2, 10)), (10, "delivery", "done", D(2, 20)),
    (12, "collection", "en_route", None), (1, "delivery", "done", D(1, 15)), (4, "collection", "done", D(2, 2)), (8, "delivery", "cancelled", D(2, 2)),
    (9, "collection", "done", D(2, 16)), (0, "delivery", "done", None), (14, "collection", "done", D(2, 19))]
MAINT = [(0, D(2, 3), "done", D(2, 1)), (2, D(2, 3), "done", D(2, 1)), (4, D(1, 15), "done", D(1, 14)), (1, D(2, 3), "scheduled", D(2, 1)),  # asset, starts, status, created
    (3, D(3, 2), "done", D(3, 1)), (0, D(2, 4), "cancelled", D(2, 1)), (5, D(2, 2), "done", D(2, 1)), (1, D(2, 20), "done", D(2, 19)),
    (2, D(4, 1), "scheduled", D(3, 1)), (3, D(2, 9), "in_progress", D(2, 8)), (4, D(2, 25), "scheduled", D(2, 26))]
INSP = [(0, "pass", D(2, 5)), (2, "fail", D(2, 3)), (4, "pass", D(2, 2)), (3, "pass", D(1, 1)), (5, "fail", D(2, 2)), (1, "pass", D(2, 10)), (1, "fail", D(2, 11)), (2, "pass", D(3, 6))]
TRANS = [(1, 0, D(2, 3), "received"), (0, 1, D(2, 9), "in_transit"), (1, 0, D(3, 1), "received"), (2, 3, D(2, 2), "received"),  # from, to, starts, status
    (3, 4, D(2, 4), "received"), (4, 2, D(2, 5), "planned"), (0, 2, D(4, 1), "received")]
COUNT = ("checkouts", "checkout_lines", "returns", "return_lines", "late_returns", "on_time_returns", "deliveries_done", "collections_done",
    "maintenance_done", "inspections", "inspections_pass", "inspections_fail", "transfers_in", "transfers_out")
MOVE = ("checkout_lines", "return_lines", "deliveries_done", "collections_done", "maintenance_done", "inspections", "transfers_in", "transfers_out")
BACK = ("rentals_out_at_end", "out_lines_at_end", "overdue_out_at_end", "maintenance_open_at_end")
def seed(store):
    depots = [insert_depot(store, c, name=f"{c.title()} depot", active=a) for c, a in DEPOTS]
    category = insert_category(store, "POWER"); customer = insert_customer(store, "CUST-1")
    assets = [insert_asset(store, c, depots[d], category, status=s) for c, d, s in ASSETS]; rentals = []
    with store.transaction():
        ex = store.connection.execute
        for lines, out, due, returned in RENT:
            rid = int(ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
                (customer, stamp(out), stamp(max(due, out + timedelta(hours=1))), stamp(out))).lastrowid)
            for line in lines: ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (rid, assets[line]))
            rentals.append(int(ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
                (rid, stamp(out), stamp(due), stamp(returned) if returned else None, "returned" if returned else "out", stamp(out))).lastrowid))
        for rental, kind, status, done in JOBS:
            ex("INSERT INTO deliveries(rental_id, kind, address, scheduled_at, status, fee_cents, created_at, completed_at) VALUES (?, ?, 'Site', ?, ?, 0, ?, ?)",
                (rentals[rental], kind, stamp(done or D(2, 2)), status, stamp(D(2, 1)), stamp(done) if done else None))
        for asset, starts, status, created in MAINT:
            ex("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, 0, ?)",
                (assets[asset], stamp(starts), stamp(starts + timedelta(days=1)), status, stamp(created)))
        for asset, result, at in INSP:
            ex("INSERT INTO inspections(asset_id, result, damage_cents, created_at) VALUES (?, ?, 0, ?)", (assets[asset], result, stamp(at)))
        for source, target, starts, status in TRANS:
            ex("INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, ends_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (assets[0], depots[source], depots[target], stamp(starts), stamp(starts + timedelta(days=1)), status, stamp(starts)))
    return store
def duration_fig(seconds):
    if not seconds: return {"returned_rentals_measured": 0, "average_hire_days": None, "median_hire_days": None, "shortest_hire_days": None, "longest_hire_days": None}
    ordered = sorted(seconds); middle = len(ordered) // 2
    median = Fraction(ordered[middle]) if len(ordered) % 2 else Fraction(ordered[middle - 1] + ordered[middle], 2)
    return {"returned_rentals_measured": len(seconds), "average_hire_days": present(Fraction(sum(seconds), len(seconds) * 86400)),
        "median_hire_days": present(median / 86400), "shortest_hire_days": present(Fraction(ordered[0], 86400)), "longest_hire_days": present(Fraction(ordered[-1], 86400))}
def make_row(code, name, active, assets, rentable, unrentable, counts, durations, backlog, window, fleet_move, fleet_assets, fleet_late):
    movements = sum(counts[k] for k in MOVE)
    index = Fraction(movements, assets) / Fraction(fleet_move, fleet_assets) * 100 if assets and fleet_move and fleet_assets else None
    late = Fraction(counts["late_returns"] * 100, counts["returns"]) if counts["returns"] else None
    net = counts["return_lines"] + counts["transfers_in"] - counts["checkout_lines"] - counts["transfers_out"]
    flags = ((not active, "inactive"), (assets == 0, "no_assets"), (movements == 0, "no_movements"), (counts["checkouts"] > 0 and counts["returns"] == 0, "no_returns"),
        (net > 0, "net_inflow"), (net < 0, "net_outflow"), (index is not None and index >= 110, "throughput_above_fleet"), (index is not None and index < 90, "throughput_below_fleet"),
        (late is not None and fleet_late is not None and late > fleet_late, "late_returns_above_fleet"),
        (backlog["overdue_out_at_end"] + backlog["maintenance_open_at_end"] > 0, "backlog_present"), (unrentable > 0, "unrentable_assets"))
    return {"depot_code": code, "name": name, "active": active, "rank": None,
        "band": "unrated" if index is None else "busy" if index >= 110 else "steady" if index >= 90 else "quiet" if index >= 70 else "idle",
        "throughput_index": present(index), "asset_count": assets, "rentable_asset_count": rentable, "unrentable_asset_count": unrentable,
        **counts, "counter_movements": movements, "movement_share_percent": pct(movements, fleet_move),
        "movements_per_day": present(Fraction(movements * 86400, window)), "checkouts_per_day": present(Fraction(counts["checkouts"] * 86400, window)),
        "returns_per_day": present(Fraction(counts["returns"] * 86400, window)), "movements_per_asset": present(Fraction(movements, assets)) if assets else None,
        "movements_per_rentable_asset": present(Fraction(movements, rentable)) if rentable else None,
        "returns_per_checkout_percent": pct(counts["returns"], counts["checkouts"]), "late_return_rate_percent": pct(counts["late_returns"], counts["returns"]),
        "inspection_pass_rate_percent": pct(counts["inspections_pass"], counts["inspections"]), "net_asset_flow": net, **duration_fig(durations), **backlog,
        "backlog_items": backlog["overdue_out_at_end"] + backlog["maintenance_open_at_end"], "reasons": [name for flagged, name in flags if flagged]}
def model(start, end, depot=None, limit=None):
    window = int((end - start).total_seconds())
    counts = [dict.fromkeys(COUNT, 0) for _ in DEPOTS]; backlog = [dict.fromkeys(BACK, 0) for _ in DEPOTS]
    durations: list[list[int]] = [[] for _ in DEPOTS]; distinct_durations = []
    distinct = dict.fromkeys(("distinct_checkouts", "distinct_returns", "distinct_late_returns", "distinct_deliveries_done", "distinct_collections_done"), 0)
    for lines, out, due, returned in RENT:
        touched = {ASSETS[line][1] for line in lines}
        per_depot = {d: sum(1 for line in lines if ASSETS[line][1] == d) for d in touched}
        if start <= out < end:
            distinct["distinct_checkouts"] += 1
            for d in touched: counts[d]["checkouts"] += 1; counts[d]["checkout_lines"] += per_depot[d]
        if returned is not None and start <= returned < end:
            distinct["distinct_returns"] += 1; distinct["distinct_late_returns"] += returned > due
            if lines: distinct_durations.append(int((returned - out).total_seconds()))
            for d in touched:
                counts[d]["returns"] += 1; counts[d]["return_lines"] += per_depot[d]
                counts[d]["late_returns" if returned > due else "on_time_returns"] += 1
                durations[d].append(int((returned - out).total_seconds()))
        if out < end and (returned is None or returned >= end):
            for d in touched:
                backlog[d]["rentals_out_at_end"] += 1; backlog[d]["out_lines_at_end"] += per_depot[d]
                backlog[d]["overdue_out_at_end"] += due < end
    for rental, kind, status, done in JOBS:
        if status != "done" or done is None or not start <= done < end: continue
        distinct["distinct_deliveries_done" if kind == "delivery" else "distinct_collections_done"] += 1
        for d in {ASSETS[line][1] for line in RENT[rental][0]}:
            counts[d]["deliveries_done" if kind == "delivery" else "collections_done"] += 1
    for asset, starts, status, created in MAINT:
        d = ASSETS[asset][1]
        if status == "done" and start <= starts < end: counts[d]["maintenance_done"] += 1
        if status in ("scheduled", "in_progress") and created < end and starts < end:
            backlog[d]["maintenance_open_at_end"] += 1
    for asset, result, at in INSP:
        if start <= at < end:
            d = ASSETS[asset][1]; counts[d]["inspections"] += 1; counts[d][f"inspections_{result}"] += 1
    for source, target, starts, status in TRANS:
        if status == "received" and start <= starts < end:
            counts[source]["transfers_out"] += 1; counts[target]["transfers_in"] += 1
    fleet = {k: sum(c[k] for c in counts) for k in COUNT}; fleet_move = sum(fleet[k] for k in MOVE)
    sizes = [(sum(1 for a in ASSETS if a[1] == i), sum(1 for a in ASSETS if a[1] == i and a[2] in ("available", "maintenance")),
        sum(1 for a in ASSETS if a[1] == i and a[2] in ("retired", "lost"))) for i in range(len(DEPOTS))]
    fleet_assets = sum(s[0] for s in sizes); fleet_late = Fraction(fleet["late_returns"] * 100, fleet["returns"]) if fleet["returns"] else None
    rows = [make_row(code, f"{code.title()} depot", bool(active), *sizes[i], counts[i], durations[i], backlog[i], window, fleet_move, fleet_assets, fleet_late)
        for i, (code, active) in enumerate(DEPOTS)]
    rated = sorted((r for r in rows if r["asset_count"]), key=lambda r: (-r["counter_movements"],
        -(Fraction(r["counter_movements"], r["rentable_asset_count"]) if r["rentable_asset_count"] else Fraction(-1)), r["depot_code"]))
    for position, row in enumerate(rated, 1): row["rank"] = position
    unrated = sorted((r for r in rows if not r["asset_count"]), key=lambda r: r["depot_code"]); ranked = rated + unrated
    if depot is not None: ranked = [r for r in ranked if r["depot_code"] == depot]
    if limit is not None: ranked = ranked[:limit]
    totals = make_row("totals", "Totals", True, fleet_assets, sum(s[1] for s in sizes), sum(s[2] for s in sizes), fleet, distinct_durations,
        {k: sum(b[k] for b in backlog) for k in BACK}, window, fleet_move, fleet_assets, fleet_late)
    for key in ("depot_code", "name", "active", "rank", "band", "throughput_index", "movement_share_percent", "reasons"): totals.pop(key)
    totals.update(distinct)
    return {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": window,
        "window_days": present(Fraction(window, 86400)), "depots": ranked, "depot_count": len(DEPOTS),
        "rated_count": len(rated), "unrated_count": len(unrated), "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20260202)
    fixed = [(D(1, 10), D(1, 12)), (D(2, 2), D(2, 3)), (D(2, 2), D(3, 10)), (D(4, 1), D(4, 3)),
        (D(12, 30, y=2025), D(1, 5)), (D(2, 2), D(2, 2) + timedelta(seconds=800)), (D(2, 12), D(2, 13)), (D(6, 1), D(6, 8))]
    cases = [(s, e, depot, limit) for (s, e), depot, limit in zip(fixed,
        (None, "SOUTH", None, "WEST", None, None, "NORTH", None), (None, None, 2, None, 1000, None, None, 1), strict=True)]
    for _ in range(160):
        start = D(12, 28, y=2025) + timedelta(days=rng.randrange(160), hours=rng.choice((0, 1, 7, 23)))
        cases.append((start, start + timedelta(days=rng.randrange(1, 70), hours=rng.choice((0, 3, 11))),
            rng.choice((None, None, "NORTH", "EAST", "WEST", "YARD")), rng.choice((None, 1, 2, 3, 1000))))
    bands: set[str] = set(); reasons: set[str] = set()
    cnt = dict.fromkeys(("truncated", "filtered", "backlog", "no_fleet_movements", "attributed_above_distinct", "negative_duration"), 0)
    for start, end, depot, limit in cases:
        expected = model(start, end, depot, limit)
        assert thr.throughput_report(store, start, end, depot_code=depot, limit=limit) == expected
        bands.update(r["band"] for r in expected["depots"]); reasons.update(x for r in expected["depots"] for x in r["reasons"])
        cnt["truncated"] += limit is not None and depot is None and limit < len(DEPOTS)
        cnt["filtered"] += depot is not None; cnt["backlog"] += expected["totals"]["backlog_items"] > 0
        cnt["no_fleet_movements"] += expected["totals"]["counter_movements"] == 0
        cnt["attributed_above_distinct"] += expected["totals"]["checkouts"] > expected["totals"]["distinct_checkouts"]
        cnt["negative_duration"] += (expected["totals"]["shortest_hire_days"] or 0) < 0
    assert audit_count(store) == before
    assert {"busy", "steady", "quiet", "idle", "unrated"} <= bands, bands
    assert {"inactive", "no_assets", "no_movements", "net_inflow", "net_outflow", "backlog_present",
        "unrentable_assets", "throughput_above_fleet", "throughput_below_fleet"} <= reasons, reasons
    assert all(value >= 3 for value in cnt.values()), cnt
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = thr.throughput_report(store, D(2, 2), D(2, 9))
    assert empty["depots"] == [] and empty["depot_count"] == 0 and empty["rated_count"] == 0
    assert empty["totals"]["counter_movements"] == 0 and empty["totals"]["movements_per_asset"] is None
    assert empty["totals"]["average_hire_days"] is None and empty["totals"]["distinct_checkouts"] == 0
    seed(store); start, end = D(2, 2), D(3, 10); expected = model(start, end)
    for starts, ends in (("2026-02-02T11:00:00+02:00", stamp(end)), (stamp(start).lower(), stamp(end)),
            (f"  {stamp(start)}  ", stamp(end)), (start.astimezone(timezone(timedelta(hours=-5))), end)):
        assert thr.throughput_report(store, starts, ends) == expected
    assert thr.throughput_report(store, start, start + timedelta(days=3660)) == model(start, start + timedelta(days=3660))
    with raises_code(ValidationError, "bad_window"):
        thr.throughput_report(store, start, start + timedelta(days=3660, seconds=1))
    rows = thr.throughput_rows(expected)
    assert rows == [{**r, "reasons": ";".join(r["reasons"])} for r in expected["depots"]]
    assert rows[0] is not expected["depots"][0]
    for foreign in ({}, {"depots": "x"}, {"depots": [42]}, {"depots": [{"depot_code": "NORTH"}]}):
        with raises_code(ValidationError, "bad_report"): thr.throughput_rows(foreign)  # type: ignore[arg-type]
    for entry in expected["depots"]:
        assert thr.depot_throughput(store, f"  {entry['depot_code']}  ", start, end) == {
            "starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": expected["window_seconds"],
            "window_days": expected["window_days"], "totals": expected["totals"], "depot": entry}
    # Precedence: limit, then instants, then window, then depot shape/existence.
    with raises_code(ValidationError, "bad_int"): thr.throughput_report(store, end, start, depot_code="bad code!", limit=0)
    with raises_code(ValidationError, "bad_time"): thr.throughput_report(store, "junk", end, depot_code="bad code!")
    with raises_code(ValidationError, "bad_window"): thr.throughput_report(store, end, start, depot_code="NOWHERE")
    for bad_limit in (0, -1, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"): thr.throughput_report(store, start, end, limit=bad_limit)  # type: ignore[arg-type]
    for args, error, code in ((("bad code!", end, start), ValidationError, "bad_code"),
            (("NOWHERE", end, start), ValidationError, "bad_window"), (("north", start, end), NotFoundError, "depot_not_found")):
        with raises_code(error, code): thr.depot_throughput(store, *args)
    for args in ((end, start), (start, start)):
        with raises_code(ValidationError, "bad_window"): thr.throughput_report(store, *args)
    bad_instants = ("2026-02-02T09:00:00.500Z", "2026-02-02T09:00:00", "2026-02-02", "", "x" * 5000, 7,
        b"2026-02-02T09:00:00Z", start.replace(microsecond=1), start.replace(tzinfo=None),
        start.replace(tzinfo=OffsetlessTz()))
    for bad in bad_instants:
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught: thr.throughput_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    cli_ok(db, capsys, "depot", "add", "--code", "EAST", "--name", "East depot")
    cli_ok(db, capsys, "asset", "add", "--code", "GEN-1", "--name", "Generator", "--category", "TOOLS",
        "--depot", "EAST", "--daily-rate", "100.00", "--deposit", "500.00", "--replacement", "9000.00")
    opened = Store.open(db)
    with opened.transaction():
        ex = opened.connection.execute
        rid = int(ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (1, ?, ?, 'confirmed', 0, 0, ?)",
            (stamp(D(2, 2)), stamp(D(2, 4)), stamp(D(2, 2)))).lastrowid)
        for asset in (1, 2): ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (rid, asset))
        rental = int(ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
            (rid, stamp(D(2, 2)), stamp(D(2, 4)), stamp(D(2, 5)), stamp(D(2, 2)))).lastrowid)
        ex("INSERT INTO deliveries(rental_id, kind, address, scheduled_at, status, fee_cents, created_at, completed_at) VALUES (?, 'delivery', 'Site', ?, 'done', 0, ?, ?)",
            (rental, stamp(D(2, 2)), stamp(D(2, 2)), stamp(D(2, 2))))
        ex("INSERT INTO inspections(asset_id, result, damage_cents, created_at) VALUES (2, 'fail', 0, ?)", (stamp(D(2, 5)),))
        ex("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, cost_cents, created_at) VALUES (1, 'service', ?, ?, 'done', 0, ?)",
            (stamp(D(2, 3)), stamp(D(2, 4)), stamp(D(2, 2))))
        ex("INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, ends_at, status, created_at) VALUES (1, 2, 1, ?, ?, 'received', ?)",
            (stamp(D(2, 3)), stamp(D(2, 4)), stamp(D(2, 3))))
    expected = thr.throughput_report(opened, D(2, 2), D(2, 9)); opened.close()
    args = ("report", "depot-throughput", "--from", stamp(D(2, 2)), "--to", stamp(D(2, 9)))
    code, payload = run_cli_json(db, capsys, *args); assert (code, payload) == (0, expected)
    code, payload = run_cli_json(db, capsys, "report", "depot-throughput-rows", "--from",
        "2026-02-02T11:00:00+02:00", "--to", stamp(D(2, 9)), "--depot", "EAST", "--limit", "1")
    assert code == 0 and payload == thr.throughput_rows({**expected,
        "depots": [r for r in expected["depots"] if r["depot_code"] == "EAST"]})
    code, payload = run_cli_json(db, capsys, *args, "--depot", "NOWHERE")
    assert code == 1 and payload["error"] == "depot_not_found"
    code, payload = run_cli_json(db, capsys, *args, "--limit", "0")
    assert code == 2 and payload["error"] == "bad_int"
    code, payload = run_cli_json(db, capsys, "report", "depot-throughput", "--from", stamp(D(2, 9)), "--to", stamp(D(2, 2)))
    assert code == 2 and payload["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "depot-throughput", "--from", "junk", "--to", stamp(D(2, 9)))
    assert caught.value.code == 2
