"""Property depot benchmark: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, cli_ok, insert_asset, insert_category,
    insert_customer, insert_depot, raises_code, run_cli_json, seed_cli)
from kitward import customer_surveys, depot_benchmark as bench
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(m, d, h=9, y=2026): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def present(fr):  # exact fraction presented half away from zero at 2dp
    if fr is None: return None
    s = fr * 100; whole = (2 * abs(s.numerator) + s.denominator) // (2 * s.denominator)
    return (-whole if s < 0 else whole) / 100
DEPOTS = [("NORTH", 1), ("SOUTH", 1), ("EAST", 0), ("WEST", 1), ("YARD", 1)]
ASSETS = [("GEN-1", 0, "available"), ("GEN-2", 0, "available"), ("DRILL-1", 1, "available"),
    ("SAW-1", 1, "retired"), ("PUMP-1", 2, "maintenance"), ("MIX-1", 4, "available")]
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
    ((5,), D(2, 2), D(2, 3), "cancelled", D(2, 3), D(2, 3), ((0, D(2, 2)),), None)]
MAINT = [(0, D(2, 3), "done", 7500), (2, D(2, 3), "done", 2000), (4, D(1, 15), "done", 3000), (1, D(2, 3), "scheduled", 9999),
    (3, D(3, 2), "done", 4500), (0, D(2, 4), "cancelled", 1111), (2, D(4, 1), "done", 10**9), (1, D(2, 20), "done", 60000), (5, D(2, 2), "done", 0)]
MAXIMA = {"utilization": 35, "profitability": 35, "reliability": 20, "maintenance_efficiency": 10}
def seed(store):
    depots = [insert_depot(store, c, name=f"{c.title()} depot", active=a) for c, a in DEPOTS]
    category = insert_category(store, "POWER"); customer = insert_customer(store, "CUST-1")
    assets = [insert_asset(store, c, depots[d], category, status=s) for c, d, s in ASSETS]; surveys = []
    with store.transaction():
        for lines, starts, ends, status, due, returned, charges, survey in RES:
            ex = store.connection.execute
            rid = int(ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, 0, 0, ?)", (customer, stamp(starts), stamp(ends), status, stamp(starts))).lastrowid)
            for line in lines: ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (rid, assets[line]))
            rental = int(ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)", (rid, stamp(starts), stamp(due), stamp(returned) if returned else None, "returned" if returned else "out", stamp(starts))).lastrowid)
            for amount, created in charges: ex("INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) VALUES (?, 'rental', ?, '', ?)", (rental, amount, stamp(created)))
            if survey: surveys.append((rental, survey))
        for asset, starts, status, cost in MAINT: store.connection.execute("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, ?, ?)", (assets[asset], stamp(starts), stamp(starts + timedelta(days=1)), status, cost, stamp(starts)))
        store.connection.execute("INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) VALUES ('tester', ?, 'rental', 999999, 'not json', ?)", (customer_surveys.RECORDED_ACTION, stamp(D(2, 2))))
    for rental, (score, at) in surveys: customer_surveys.record_survey(store, "tester", rental, score, at=at)
    return store
def raw_rows(start, end):
    window = int((end - start).total_seconds()); rows = []
    for index, (code, active) in enumerate(DEPOTS):
        count = sum(1 for a in ASSETS if a[1] == index)
        rows.append({"depot_code": code, "name": f"{code.title()} depot", "active": bool(active), "asset_count": count,
            "booked_seconds": 0, "capacity_seconds": count * window, "revenue_cents": 0, "maintenance_cost_cents": 0,
            "due_lines": 0, "overdue_lines": 0, "surveys": []})
    unattributed = 0; headline = []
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
            headline.append(survey[0])
            for depot in {ASSETS[line][1] for line in lines}: rows[depot]["surveys"].append(survey[0])
    for asset, starts, status, cost in MAINT:
        if status == "done" and start <= starts < end: rows[ASSETS[asset][1]]["maintenance_cost_cents"] += cost
    for row in rows: row["profit_cents"] = row["revenue_cents"] - row["maintenance_cost_cents"]
    return rows, unattributed, headline
def median(values):
    if not values: return None
    ordered = sorted(values); middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
def relative(ratio, maximum): return Fraction(maximum) * min(max(ratio, Fraction(0)), Fraction(3, 2)) / Fraction(3, 2)
def survey_fig(scores): return (len(scores), present(Fraction(sum(scores), len(scores))) if scores else None, sum(1 for s in scores if s <= 2))
def model(start, end, limit=None):
    rows, unattributed, headline = raw_rows(start, end)
    total = {k: sum(r[k] for r in rows) for k in ("asset_count", "booked_seconds", "capacity_seconds", "revenue_cents", "maintenance_cost_cents", "profit_cents", "due_lines", "overdue_lines")}
    f_util = Fraction(total["booked_seconds"], total["capacity_seconds"]) if total["capacity_seconds"] else None
    f_ppa = Fraction(total["profit_cents"], total["asset_count"]) if total["asset_count"] else None
    f_over = Fraction(total["overdue_lines"], total["due_lines"]) if total["due_lines"] else None
    count, average, low = survey_fig(headline)
    med_util = median([Fraction(r["booked_seconds"], r["capacity_seconds"]) for r in rows if r["capacity_seconds"]])
    benchmark = {"asset_count": total["asset_count"], "booked_seconds": total["booked_seconds"], "capacity_seconds": total["capacity_seconds"],
        "utilization_percent": present(f_util * 100 if f_util is not None else None), "median_utilization_percent": present(med_util * 100 if med_util is not None else None),
        "revenue_cents": total["revenue_cents"], "maintenance_cost_cents": total["maintenance_cost_cents"], "profit_cents": total["profit_cents"],
        "profit_per_asset_cents": present(f_ppa), "median_profit_per_asset_cents": present(median([Fraction(r["profit_cents"], r["asset_count"]) for r in rows if r["asset_count"]])),
        "revenue_per_booked_day_cents": present(Fraction(total["revenue_cents"] * 86400, total["booked_seconds"]) if total["booked_seconds"] else None),
        "profit_per_booked_day_cents": present(Fraction(total["profit_cents"] * 86400, total["booked_seconds"]) if total["booked_seconds"] else None),
        "due_lines": total["due_lines"], "overdue_lines": total["overdue_lines"], "overdue_rate_percent": present(f_over * 100 if f_over is not None else None),
        "survey_count": count, "survey_average_score": average, "survey_low_score_count": low}
    entries = []
    for row in rows:
        util = Fraction(row["booked_seconds"], row["capacity_seconds"]) if row["capacity_seconds"] else None
        util_index = util / f_util * 100 if util is not None and f_util else None
        ppa = Fraction(row["profit_cents"], row["asset_count"]) if row["asset_count"] else None
        profit_index = ppa / f_ppa * 100 if ppa is not None and f_ppa is not None and f_ppa > 0 else None
        over = Fraction(row["overdue_lines"], row["due_lines"]) if row["due_lines"] else None
        over_delta = (over - f_over) * 100 if over is not None and f_over is not None else None
        points: dict[str, Fraction | None] = {
            "utilization": (relative(util / f_util, 35) if f_util > 0 else Fraction(0)) if row["asset_count"] and f_util is not None else None,
            "profitability": (relative(ppa / f_ppa, 35) if f_ppa > 0 else Fraction(35) if ppa > 0 else Fraction(35, 2) if ppa == 0 else Fraction(0)) if row["asset_count"] and f_ppa is not None else None,
            "reliability": 20 * (1 - over) if over is not None else None,
            "maintenance_efficiency": 10 * (1 - min(max(Fraction(row["maintenance_cost_cents"], row["revenue_cents"]), Fraction(0)), Fraction(1))) if row["revenue_cents"] > 0 else None}
        available = sum(MAXIMA[n] for n, p in points.items() if p is not None)
        score = sum((p for p in points.values() if p), Fraction(0)) * 100 / available if available else None
        reasons = (["inactive"] if not row["active"] else []) + (["no_assets"] if not row["asset_count"] else ["no_bookings"] if not row["booked_seconds"] else []) + (["loss_making"] if row["profit_cents"] < 0 else [])
        for index, above, below in ((util_index, "above_benchmark_utilization", "below_benchmark_utilization"), (profit_index, "above_benchmark_profit_per_asset", "below_benchmark_profit_per_asset")):
            if index is not None and index >= 110: reasons.append(above)
            elif index is not None and index <= 90: reasons.append(below)
        if over_delta is not None and over_delta > 0: reasons.append("overdue_above_benchmark")
        elif over_delta is not None and over_delta < 0: reasons.append("overdue_below_benchmark")
        scount, saverage, slow = survey_fig(row["surveys"])
        entries.append({"rank": None, "percentile": None, "depot_code": row["depot_code"], "name": row["name"], "active": row["active"],
            "asset_count": row["asset_count"], "booked_seconds": row["booked_seconds"], "capacity_seconds": row["capacity_seconds"],
            "utilization_percent": present(util * 100 if util is not None else None), "utilization_index": present(util_index),
            "utilization_delta_points": present((util - f_util) * 100 if util is not None and f_util is not None else None),
            "revenue_cents": row["revenue_cents"], "maintenance_cost_cents": row["maintenance_cost_cents"], "profit_cents": row["profit_cents"],
            "revenue_share_percent": present(Fraction(row["revenue_cents"] * 100, total["revenue_cents"])) if total["revenue_cents"] > 0 else None,
            "profit_share_percent": present(Fraction(row["profit_cents"] * 100, total["profit_cents"])) if total["profit_cents"] > 0 else None,
            "profit_per_asset_cents": present(ppa), "profit_per_asset_index": present(profit_index),
            "profit_per_asset_delta_cents": present(ppa - f_ppa if ppa is not None and f_ppa is not None else None),
            "revenue_per_booked_day_cents": present(Fraction(row["revenue_cents"] * 86400, row["booked_seconds"]) if row["booked_seconds"] else None),
            "profit_per_booked_day_cents": present(Fraction(row["profit_cents"] * 86400, row["booked_seconds"]) if row["booked_seconds"] else None),
            "maintenance_share_percent": present(Fraction(row["maintenance_cost_cents"] * 100, row["revenue_cents"])) if row["revenue_cents"] > 0 else None,
            "due_lines": row["due_lines"], "overdue_lines": row["overdue_lines"], "overdue_rate_percent": present(over * 100 if over is not None else None),
            "overdue_delta_points": present(over_delta), "survey_count": scount, "survey_average_score": saverage, "survey_low_score_count": slow,
            "score": present(score), "band": "unrated" if score is None else "leader" if score >= 75 else "strong" if score >= 60 else "average" if score >= 45 else "lagging",
            "available_points": available, "components": {n: {"points": present(p), "max_points": MAXIMA[n], "available": p is not None} for n, p in points.items()},
            "reasons": reasons, "_exact": score})
    rated = sorted((e for e in entries if e["_exact"] is not None), key=lambda e: (-e["_exact"], -e["profit_cents"], e["depot_code"]))
    unrated = sorted((e for e in entries if e["_exact"] is None), key=lambda e: e["depot_code"])
    for position, entry in enumerate(rated, 1):
        entry["rank"] = position; entry["percentile"] = present(Fraction((len(rated) - position) * 100, len(rated) - 1)) if len(rated) > 1 else 100.0
    ranked = rated + unrated
    for entry in ranked: del entry["_exact"]
    returned = ranked[:limit] if limit is not None else ranked
    return {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": int((end - start).total_seconds()), "depots": returned, "benchmark": benchmark,
        "totals": {"depot_count": len(rows), "rated_count": len(rated), "unrated_count": len(unrated), "returned_count": len(returned),
            "truncated": len(returned) < len(ranked), **total, "unattributed_revenue_cents": unattributed, "unattributed_profit_cents": unattributed,
            "revenue_including_unattributed_cents": total["revenue_cents"] + unattributed, "profit_including_unattributed_cents": total["profit_cents"] + unattributed,
            "leader_code": rated[0]["depot_code"] if rated else None, "laggard_code": rated[-1]["depot_code"] if rated else None},
        "survey_unreadable_records": 1}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20260202)
    fixed = [(D(1, 10), D(1, 12)), (D(2, 10), D(2, 11)), (D(2, 2), D(3, 10)), (D(4, 1), D(4, 3)), (D(12, 30, y=2025), D(1, 5)), (D(2, 2), D(2, 2) + timedelta(seconds=1)), (D(2, 2), D(2, 3)), (D(1, 30), D(2, 1))]
    cases = [(s, e, limit) for (s, e), limit in zip(fixed, (None, 1, 2, 4, 1000, None, 3, None), strict=True)]
    for _ in range(160):
        start = D(12, 28, y=2025) + timedelta(days=rng.randrange(160), hours=rng.choice((0, 1, 7, 23)))
        cases.append((start, start + timedelta(days=rng.randrange(1, 70), hours=rng.choice((0, 3, 11))), rng.choice((None, 1, 2, 3, 4, 5, 1000))))
    bands: set[str] = set(); cnt = dict.fromkeys(("truncated", "unrated", "unattributed", "nonpositive_fleet", "zero_booked", "survey_spread"), 0)
    for start, end, limit in cases:
        expected = model(start, end, limit); assert bench.depot_benchmark(store, start, end, limit=limit) == expected
        bands.update(e["band"] for e in expected["depots"]); cnt["truncated"] += expected["totals"]["truncated"]
        cnt["unrated"] += expected["totals"]["unrated_count"] > 0; cnt["unattributed"] += expected["totals"]["unattributed_revenue_cents"] != 0
        cnt["nonpositive_fleet"] += expected["benchmark"]["profit_cents"] <= 0; cnt["zero_booked"] += expected["benchmark"]["booked_seconds"] == 0
        cnt["survey_spread"] += expected["benchmark"]["survey_count"] != sum(e["survey_count"] for e in expected["depots"])
    assert audit_count(store) == before
    assert {"leader", "strong", "average", "lagging", "unrated"} <= bands, bands
    assert all(value >= 3 for value in cnt.values()), cnt
def small_store(path, spec):
    opened = Store.open(path); category = insert_category(opened, "POWER"); customer = insert_customer(opened, "CUST-1")
    with opened.transaction():
        for code, charge in spec:
            depot = insert_depot(opened, code, name=f"{code.title()} depot")
            if charge is None: continue
            asset = insert_asset(opened, f"{code}-1", depot, category); ex = opened.connection.execute
            rid = int(ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'confirmed', 0, 0, ?)", (customer, stamp(D(2, 2)), stamp(D(2, 3)), stamp(D(2, 2)))).lastrowid)
            ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (rid, asset))
            rental = int(ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)", (rid, stamp(D(2, 2)), stamp(D(2, 3)), stamp(D(2, 3)), stamp(D(2, 2)))).lastrowid)
            ex("INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) VALUES (?, 'rental', ?, '', ?)", (rental, charge, stamp(D(2, 2))))
    return opened
def test_boundaries_validation_rows_single(store: Store, tmp_path: Any) -> None:
    empty = bench.depot_benchmark(store, D(2, 2), D(2, 9))
    assert empty["depots"] == [] and empty["survey_unreadable_records"] == 0
    assert empty["benchmark"]["utilization_percent"] is None and empty["benchmark"]["survey_average_score"] is None
    assert empty["totals"]["leader_code"] is None and empty["totals"]["laggard_code"] is None
    seed(store); start, end = D(2, 2), D(3, 10); expected = model(start, end)
    for starts, ends in (("2026-02-02T11:00:00+02:00", stamp(end)), (stamp(start).lower(), stamp(end)), (f"  {stamp(start)}  ", stamp(end)), (start.astimezone(timezone(timedelta(hours=-5))), end)):
        assert bench.depot_benchmark(store, starts, ends) == expected
    assert bench.depot_benchmark(store, start, start + timedelta(days=3660)) == model(start, start + timedelta(days=3660))
    rows = bench.benchmark_rows(expected)
    assert [r["depot_code"] for r in rows] == [e["depot_code"] for e in expected["depots"]]
    for row, entry in zip(rows, expected["depots"], strict=True):
        assert {k: v for k, v in row.items() if k not in {f"{n}_points" for n in MAXIMA} and k != "reasons"} == {k: v for k, v in entry.items() if k not in ("components", "reasons")}
        assert row["reasons"] == ";".join(entry["reasons"])
        for name in MAXIMA: assert row[f"{name}_points"] == entry["components"][name]["points"]
    for foreign in ({}, {"depots": "x"}, {"depots": [{"depot_code": "NORTH"}]}):
        with raises_code(ValidationError, "bad_report"): bench.benchmark_rows(foreign)  # type: ignore[arg-type]
    for entry in expected["depots"]:
        assert bench.depot_benchmark_entry(store, f"  {entry['depot_code']}  ", start, end) == {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": expected["window_seconds"], "depot": entry, "benchmark": expected["benchmark"]}
    # Precedence: limit before window; code shape, then existence, then window.
    with raises_code(ValidationError, "bad_int"): bench.depot_benchmark(store, end, start, limit=0)
    for bad_limit in (0, -1, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"): bench.depot_benchmark(store, start, end, limit=bad_limit)  # type: ignore[arg-type]
    for args, error, code in ((("bad code!", end, start), ValidationError, "bad_code"), (("WESTX", end, start), NotFoundError, "depot_not_found"), (("unattributed", start, end), NotFoundError, "depot_not_found"), (("north", start, end), NotFoundError, "depot_not_found")):
        with raises_code(error, code): bench.depot_benchmark_entry(store, *args)
    for args in ((end, start), (start, start)):
        with raises_code(ValidationError, "bad_window"): bench.depot_benchmark(store, *args)
    bad_instants = ("2026-02-02T09:00:00.500Z", "2026-02-02T09:00:00", "2026-02-02", "", "x" * 5000, 7, b"2026-02-02T09:00:00Z",
        start.replace(microsecond=1), start.replace(tzinfo=None), start.replace(tzinfo=OffsetlessTz()), start.replace(tzinfo=BrokenTz()), start.replace(tzinfo=WideTz()))
    for bad in bad_instants:
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught: bench.depot_benchmark(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    tie = small_store(tmp_path / "tie.db", (("AAA", 100), ("BBB", 200), ("CCC", -10000)))
    ranked = bench.depot_benchmark(tie, D(2, 2), D(2, 3))["depots"]
    # Due instant equals the window end, so reliability is unmeasured for all three.
    assert [(e["depot_code"], e["rank"], e["percentile"], e["score"], e["band"]) for e in ranked] == [("BBB", 1, 100.0, 85.42, "leader"), ("AAA", 2, 50.0, 85.42, "leader"), ("CCC", 3, 0.0, 33.33, "lagging")]
    assert ranked[2]["reasons"] == ["loss_making"] and ranked[0]["reasons"] == []; tie.close()
    lone = small_store(tmp_path / "lone.db", (("ONLY", 5000), ("EMPTY", None)))
    depots = bench.depot_benchmark(lone, D(2, 2), D(2, 3))["depots"]
    assert [(e["depot_code"], e["rank"], e["percentile"], e["score"], e["band"]) for e in depots] == [("ONLY", 1, 100.0, 70.83, "strong"), ("EMPTY", None, None, None, "unrated")]; lone.close()
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    cli_ok(db, capsys, "depot", "add", "--code", "EAST", "--name", "East depot")
    cli_ok(db, capsys, "asset", "add", "--code", "GEN-1", "--name", "Generator", "--category", "TOOLS", "--depot", "EAST", "--daily-rate", "100.00", "--deposit", "500.00", "--replacement", "9000.00")
    opened = Store.open(db)
    with opened.transaction():
        ex = opened.connection.execute
        rid = int(ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (1, ?, ?, 'confirmed', 0, 0, ?)", (stamp(D(2, 2)), stamp(D(2, 4)), stamp(D(2, 2)))).lastrowid)
        for asset in (1, 2): ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (rid, asset))
        rental = int(ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)", (rid, stamp(D(2, 2)), stamp(D(2, 4)), stamp(D(2, 5)), stamp(D(2, 2)))).lastrowid)
        ex("INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) VALUES (?, 'rental', 30001, '', ?)", (rental, stamp(D(2, 2))))
    expected = bench.depot_benchmark(opened, D(2, 2), D(2, 9)); opened.close()
    args = ("report", "depot-benchmark", "--from", stamp(D(2, 2)), "--to", stamp(D(2, 9)))
    code, payload = run_cli_json(db, capsys, *args); assert (code, payload) == (0, expected)
    code, payload = run_cli_json(db, capsys, "report", "depot-benchmark-rows", "--from", "2026-02-02T11:00:00+02:00", "--to", stamp(D(2, 9)), "--limit", "1")
    assert code == 0 and payload == bench.benchmark_rows({**expected, "depots": expected["depots"][:1]})
    for extra in (("--limit", "0"), ("--limit", "1001")):
        code, payload = run_cli_json(db, capsys, *args, *extra); assert code == 2 and payload["error"] == "bad_int"
    code, payload = run_cli_json(db, capsys, "report", "depot-benchmark", "--from", stamp(D(2, 9)), "--to", stamp(D(2, 2)))
    assert code == 2 and payload["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "depot-benchmark", "--from", "junk", "--to", stamp(D(2, 9)))
    assert caught.value.code == 2
