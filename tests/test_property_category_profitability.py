"""Property category profitability: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (OffsetlessTz, audit_count, insert_asset, insert_category, insert_charge, insert_customer, insert_depot,
    insert_maintenance_order, insert_payment, insert_reservation, insert_returned_rental, raises_code, run_cli_json, seed_cli)
from kitward import category_profitability as cp; from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc; KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
def D(m, d, h=9, y=2026): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def present(fr):
    if fr is None: return None
    s = fr * 100; whole = (2 * abs(s.numerator) + s.denominator) // (2 * s.denominator); return (-whole if s < 0 else whole) / 100  # half away, 2dp
def pct(part, total): return present(Fraction(part * 100, total)) if total > 0 else None
def rhu(fr): return (2 * fr.numerator + fr.denominator) // (2 * fr.denominator)  # non-negative here
def band(net, profit):
    if net <= 0: return "no_revenue"
    if profit < 0: return "loss_making"
    margin = Fraction(profit * 100, net); return "strong" if margin >= 40 else "healthy" if margin >= 20 else "thin"  # exact edges
CATS = ["POWER", "TOOL", "LIFT", "EMPTY", "ZERO"]; DEPOTS = ["NORTH", "SOUTH", "EAST"]
ASSETS = [("GEN-1", 0, 0, "available", 3650000, D(6, 1, y=2025)), ("GEN-2", 0, 0, "maintenance", 1825000, D(2, 15)), ("DRILL-1", 1, 1, "available", 730000, D(6, 1, y=2025)),
    ("SAW-1", 1, 1, "retired", 365000, D(6, 1, y=2025)), ("PUMP-1", 2, 2, "maintenance", 200000, D(6, 1, y=2025)), ("MIX-1", 0, 2, "lost", 50000, D(6, 1, y=2025)),
    ("NEW-1", 1, 0, "available", 12345, D(4, 1)), ("ZERO-1", 0, 4, "available", 0, D(6, 1, y=2025)), ("ODD-1", 1, 1, "available", 777, D(1, 20))]
HIRES = [((0, 2), D(2, 2), D(2, 9)), ((1,), D(2, 16), D(2, 18)), ((5,), D(2, 20), D(2, 21)), ((), D(2, 10), D(2, 11)), ((0, 1, 2), D(3, 1), D(3, 4)),
    ((6,), D(4, 2), D(4, 3)), ((3,), D(2, 20), D(2, 21)), ((8,), D(1, 21), D(1, 22)), ((0,), D(5, 10), D(5, 12)),
    ((2,), D(12, 20, y=2025), D(12, 22, y=2025)), ((7,), D(2, 5), D(2, 6)), ((4,), D(3, 20), D(3, 21))]
EXTRA = [((0,), D(2, 3), D(2, 6), "confirmed"), ((0,), D(2, 9), D(2, 10), "confirmed"), ((2,), D(2, 2), D(2, 9), "draft"), ((1,), D(3, 2), D(3, 3), "cancelled"),
    ((4,), D(1, 10), D(1, 12), "confirmed"), ((6,), D(3, 25), D(3, 27), "confirmed"), ((3,), D(2, 22), D(2, 23), "confirmed"), ((0, 2), D(4, 20), D(4, 22), "expired")]
CHARGES = [(0, "rental", 30001, D(2, 2)), (0, "damage", 5000, D(2, 9)), (0, "damage", -4000, D(2, 10)), (1, "rental", 20000, D(2, 16)), (2, "damage", -3000, D(2, 21)),
    (3, "other", 777, D(2, 10)), (4, "rental", 100001, D(3, 1)), (4, "cleaning", -1, D(3, 3)), (5, "rental", 9000, D(4, 2)), (6, "rental", 4000, D(2, 20)),
    (7, "late", 111, D(1, 22)), (8, "rental", 10**12, D(5, 10)), (9, "delivery", 2500, D(12, 20, y=2025)), (10, "rental", 0, D(2, 5)),
    (10, "other", 100, D(2, 6)), (11, "rental", 6000, D(3, 20)), (0, "rental", 888888, D(3, 1, 0)), (1, "late", -500, D(2, 1, 0))]
MAINT = [(0, D(2, 5), D(2, 7), "done", 7000), (1, D(2, 5), D(2, 6), "scheduled", 999), (2, D(2, 10), D(2, 11), "done", 3000), (0, D(1, 31), D(2, 2), "done", 555),
    (3, D(2, 12), D(2, 13), "done", 4000), (4, D(2, 15), D(2, 20), "done", 9000), (4, D(2, 18), D(2, 25), "done", 1000),
    (6, D(3, 10), D(3, 11), "done", 500), (8, D(1, 22), D(1, 23), "done", 100)]
PAYMENTS = [("writeoff", 2000, D(2, 20)), ("writeoff", 500, D(3, 10)), ("writeoff", 700, D(4, 15)), ("deposit", 50000, D(2, 2)), ("payment", 12345, D(2, 3))]
@pytest.fixture()
def world(store: Store) -> Store:
    depots = [insert_depot(store, code, active=0 if code == "EAST" else 1) for code in DEPOTS]
    cats = [insert_category(store, code) for code in CATS]; customer = insert_customer(store, "CUST-1"); ids = []
    for code, depot, cat, status, repl, created in ASSETS:
        ids.append(insert_asset(store, code, depots[depot], cats[cat], replacement_cents=repl, status=status))
        store.connection.execute("UPDATE assets SET created_at = ? WHERE id = ?", (stamp(created), ids[-1]))
    for rid, (lines, out, due) in enumerate(HIRES, 1): insert_returned_rental(store, rid, customer, [ids[i] for i in lines], checked_out_at=stamp(out), due_at=stamp(due), deposit_held_cents=0)
    for lines, starts, ends, status in EXTRA: insert_reservation(store, customer, [(ids[i], 10000) for i in lines], starts_at=stamp(starts), ends_at=stamp(ends), status=status, quoted_cents=0)
    for hire, kind, amount, at in CHARGES: insert_charge(store, hire + 1, kind, amount, stamp(at))
    for asset, starts, ends, status, cost in MAINT: insert_maintenance_order(store, ids[asset], stamp(starts), status, cost, ends_at=stamp(ends))
    for kind, amount, at in PAYMENTS: insert_payment(store, customer, 1, kind, amount, stamp(at))
    return store
def merged(intervals):
    total, cur = 0, None
    for starts, ends in sorted(intervals):
        if cur is None or starts > cur[1]: total += int((cur[1] - cur[0]).total_seconds()) if cur else 0; cur = [starts, ends]
        elif ends > cur[1]: cur[1] = ends
    return total + (int((cur[1] - cur[0]).total_seconds()) if cur else 0)
def fresh(): return {"gross": 0, "credits": 0, "net": 0, "charges": set(), "rentals": set(), "kinds": dict.fromkeys(KINDS, 0),
    "assets": 0, "capital": 0, "exposure": 0, "depr": Fraction(0), "weighted": Fraction(0), "maint": 0, "orders": 0, "booked": {}, "down": {}}
def model(start, end, life=10, limit=None):
    window, buckets, all_charges, all_rentals = int((end - start).total_seconds()), {code: fresh() for code in CATS}, set(), set()
    for cid, (hire, kind, amount, at) in enumerate(CHARGES, 1):
        if not start <= at < end: continue
        all_charges.add(cid); all_rentals.add(hire); lines = sorted(HIRES[hire][0], key=lambda i: (DEPOTS[ASSETS[i][1]], ASSETS[i][0]))
        if lines:
            share = abs(amount) // len(lines) * (1 if amount >= 0 else -1)
            alloc = [(CATS[ASSETS[i][2]], share + (amount - share * len(lines) if n == 0 else 0)) for n, i in enumerate(lines)]
        else: alloc = [("unattributed", amount)]
        for code, cents in alloc:
            e = buckets.setdefault(code, fresh()); e["net"] += cents; e["kinds"][kind] += cents; e["charges"].add(cid); e["rentals"].add(hire)
            e["gross"] += cents if cents > 0 else 0; e["credits"] -= cents if cents < 0 else 0
    excluded = {"retired_lost_count": 0, "retired_lost_cents": 0, "not_in_service_count": 0}
    for _code, _depot, cat, status, repl, created in ASSETS:
        if created >= end: excluded["not_in_service_count"] += 1; continue
        if status not in ("available", "maintenance"): excluded["retired_lost_count"] += 1; excluded["retired_lost_cents"] += repl; continue
        e, exposure = buckets[CATS[cat]], int((end - max(created, start)).total_seconds()); e["assets"] += 1; e["capital"] += repl; e["exposure"] += exposure
        e["depr"] += Fraction(repl * exposure, life * 365 * 86400); e["weighted"] += Fraction(repl * exposure, window)
    for asset, starts, ends, status, cost in MAINT:
        if status != "done" or not start <= starts < end: continue
        e = buckets[CATS[ASSETS[asset][2]]]; e["maint"] += cost; e["orders"] += 1
        if min(ends, end) > starts: e["down"].setdefault(ASSETS[asset][0], []).append((starts, min(ends, end)))
    for lines, starts, ends, status in [(h[0], h[1], h[2], "fulfilled") for h in HIRES] + list(EXTRA):
        if status not in ("confirmed", "fulfilled"): continue
        for i in lines:
            clip = (max(starts, start), min(ends, end))
            if clip[1] > clip[0]: buckets[CATS[ASSETS[i][2]]]["booked"].setdefault(ASSETS[i][0], []).append(clip)
    writeoffs = sum(a for k, a, at in PAYMENTS if k == "writeoff" and start <= at < end); writeoff_count = sum(1 for k, a, at in PAYMENTS if k == "writeoff" and start <= at < end)
    if writeoffs: buckets.setdefault("unattributed", fresh())
    rows = []
    for code, e in buckets.items():
        depr, row_wo = rhu(e["depr"]), writeoffs if code == "unattributed" else 0
        direct, profit = e["maint"] + depr + row_wo, e["net"] - e["maint"] - depr - row_wo
        booked, exposure = sum(merged(v) for v in e["booked"].values()), e["exposure"]
        util = Fraction(booked * 100, exposure) if exposure > 0 else None
        reasons = [name for cond, name in ((e["net"] <= 0 and (e["gross"] or e["credits"]), "negative_net_revenue"), (profit < 0, "loss_making"),
            (e["gross"] > 0 and e["credits"] * 10 > e["gross"], "credits_high"), (e["net"] > 0 and e["maint"] * 4 > e["net"], "maintenance_heavy"),
            (e["net"] > 0 and depr > e["net"], "depreciation_heavy")) if cond]
        reasons += ["idle_capital"] if e["capital"] > 0 and booked == 0 else ["low_utilisation"] if util is not None and util < 20 else []
        reasons += ["writeoffs_unattributed"] if code == "unattributed" and row_wo else []
        rows.append({"category_code": code, "name": "Unattributed" if code == "unattributed" else f"Category {code}", "asset_count": e["assets"], "charge_count": len(e["charges"]),
            "rental_count": len(e["rentals"]), "gross_revenue_cents": e["gross"], "credits_cents": e["credits"], "net_revenue_cents": e["net"], "by_kind_cents": e["kinds"],
            "maintenance_cents": e["maint"], "maintenance_orders": e["orders"], "downtime_days": present(Fraction(sum(merged(v) for v in e["down"].values()), 86400)),
            "depreciation_cents": depr, "writeoff_cents": row_wo, "direct_cost_cents": direct, "profit_cents": profit, "margin_percent": pct(profit, e["net"]),
            "band": band(e["net"], profit), "capital_cents": e["capital"], "weighted_capital_cents": rhu(e["weighted"]),
            "annualised_return_on_capital_percent": None if e["weighted"] <= 0 else present(Fraction(profit * 365 * 86400, window) * 100 / e["weighted"]),
            "exposure_days": present(Fraction(exposure, 86400)), "booked_days": present(Fraction(booked, 86400)), "utilisation_percent": present(util),
            "net_revenue_per_available_day_cents": None if exposure <= 0 else present(Fraction(e["net"] * 86400, exposure)),
            "profit_per_booked_day_cents": None if booked <= 0 else present(Fraction(profit * 86400, booked)), "reasons": reasons, "_weighted": e["weighted"], "_exposure": exposure, "_booked": booked})
    total_net, total_profit, total_capital = (sum(r[k] for r in rows) for k in ("net_revenue_cents", "profit_cents", "capital_cents"))
    for row in rows: row["net_share_percent"] = pct(row["net_revenue_cents"], total_net); row["profit_share_percent"] = pct(row["profit_cents"], total_profit); row["capital_share_percent"] = pct(row["capital_cents"], total_capital)
    ranked = sorted(rows, key=lambda r: (-r["profit_cents"], -r["net_revenue_cents"], r["category_code"]))
    for position, row in enumerate(ranked, 1): row["rank"] = position
    weighted, exposure, booked = sum((r["_weighted"] for r in rows), Fraction(0)), sum(r["_exposure"] for r in rows), sum(r["_booked"] for r in rows)
    totals = {"category_count": len([c for c in buckets if c != "unattributed"]), "asset_count": sum(r["asset_count"] for r in rows), "charge_count": len(all_charges),
        "rental_count": len(all_rentals), "gross_revenue_cents": sum(r["gross_revenue_cents"] for r in rows), "credits_cents": sum(r["credits_cents"] for r in rows),
        "net_revenue_cents": total_net, "maintenance_cents": sum(r["maintenance_cents"] for r in rows), "maintenance_orders": sum(r["maintenance_orders"] for r in rows),
        "depreciation_cents": sum(r["depreciation_cents"] for r in rows), "writeoff_cents": writeoffs, "writeoff_count": writeoff_count,
        "direct_cost_cents": sum(r["direct_cost_cents"] for r in rows), "profit_cents": total_profit, "margin_percent": pct(total_profit, total_net),
        "band": band(total_net, total_profit), "capital_cents": total_capital, "weighted_capital_cents": rhu(weighted),
        "annualised_return_on_capital_percent": None if weighted <= 0 else present(Fraction(total_profit * 365 * 86400, window) * 100 / weighted),
        "exposure_days": present(Fraction(exposure, 86400)), "booked_days": present(Fraction(booked, 86400)), "utilisation_percent": None if exposure <= 0 else present(Fraction(booked * 100, exposure)),
        "profitable_category_count": sum(1 for r in rows if r["category_code"] != "unattributed" and r["profit_cents"] > 0),
        "loss_making_category_count": sum(1 for r in rows if r["category_code"] != "unattributed" and r["profit_cents"] < 0), **excluded}
    for row in ranked: del row["_weighted"], row["_exposure"], row["_booked"]
    shown = ranked if limit is None else ranked[:limit]
    return {"starts_at": stamp(start), "ends_at": stamp(end), "window_days": present(Fraction(window, 86400)), "life_years": life, "categories": shown, "category_count": len(shown), "truncated": len(shown) < len(ranked), "totals": totals}
def test_seeded_sweep_exact_model(world: Store) -> None:
    rng, seen = random.Random(20260201), {"bands": set()}
    cases = [(D(2, 1, 0), D(3, 1, 0), 10, None), (D(1, 1, 0), D(4, 1, 0), 5, 2), (D(12, 1, 0, y=2025), D(6, 1, 0), 1, None), (D(4, 1, 0), D(5, 1, 0), 50, 1), (D(2, 10, 0), D(2, 11, 0), 10, 1000), (D(3, 1, 0), D(4, 1, 0), 10, None)]
    for _ in range(160):
        start = D(12, 1, 0, y=2025) + timedelta(days=rng.randrange(0, 150), hours=rng.choice((0, 9)))
        cases.append((start, start + timedelta(days=rng.randrange(1, 90)), rng.choice((1, 5, 10, 50)), rng.choice((None, 1, 2, 5, 1000))))
    before = audit_count(world)
    for start, end, life, limit in cases:
        report, full = cp.category_profitability_report(world, start, end, life_years=life, limit=limit), model(start, end, life)
        assert report == model(start, end, life, limit), (start, end, life, limit)
        seen["truncated"] = seen.get("truncated", 0) + report["truncated"]; seen["unattributed"] = seen.get("unattributed", 0) + any(r["category_code"] == "unattributed" for r in full["categories"])
        seen["share_none"] = seen.get("share_none", 0) + any(r["net_share_percent"] is None for r in full["categories"]); seen["excluded"] = seen.get("excluded", 0) + (full["totals"]["not_in_service_count"] > 0)
        for row in full["categories"]:
            seen["bands"].add(row["band"])
            for reason in row["reasons"]: seen[reason] = seen.get(reason, 0) + 1
    assert audit_count(world) == before
    for key in ("truncated", "unattributed", "share_none", "excluded", "negative_net_revenue", "loss_making", "credits_high", "maintenance_heavy", "depreciation_heavy", "idle_capital", "low_utilisation", "writeoffs_unattributed"): assert seen.get(key, 0) >= 3, (key, seen)
    assert len(seen["bands"]) >= 4, seen
def test_boundaries_validation_rows_single(world: Store, tmp_path: Any) -> None:
    start, end = D(2, 1, 0), D(3, 1, 0); report = cp.category_profitability_report(world, start, end); assert report == model(start, end)
    for spelling in (("2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"), (" 2026-02-01t00:00:00z ", "2026-03-01t00:00:00z")):
        assert cp.category_profitability_report(world, *spelling) == report
    assert cp.category_profitability_report(world, start, start + timedelta(days=3660)) == model(start, start + timedelta(days=3660))
    single = cp.category_profitability(world, " POWER ", start, end)
    assert single == {"starts_at": report["starts_at"], "ends_at": report["ends_at"], "life_years": 10, "fleet_profit_cents": report["totals"]["profit_cents"],
        "fleet_margin_percent": report["totals"]["margin_percent"], **next(r for r in report["categories"] if r["category_code"] == "POWER")}
    assert cp.category_profitability(world, "unattributed", start, end)["writeoff_cents"] == 2000
    rows = cp.category_profitability_rows(report); assert rows == report["categories"] and rows[0] is not report["categories"][0]
    for foreign in ({}, {"categories": "x"}, {"categories": [{"category_code": "POWER"}]}, {"categories": [[]]}, []):
        with raises_code(ValidationError, "bad_report"): cp.category_profitability_rows(foreign)  # type: ignore[arg-type]
    empty_store = Store.open(tmp_path / "empty.db"); empty = cp.category_profitability_report(empty_store, start, end)
    assert empty["categories"] == [] and empty["totals"]["category_count"] == 0 and empty["totals"]["margin_percent"] is None and cp.category_profitability_rows(empty) == []
    with raises_code(NotFoundError, "category_not_found"): cp.category_profitability(empty_store, "POWER", start, end)
    bands_store = Store.open(tmp_path / "bands.db"); customer, depot = insert_customer(bands_store, "CUST-1"), insert_depot(bands_store, "NORTH")
    for n, maint in enumerate((6000, 8000, 8001, 10001, None)):  # margin edges 40/20/thin/loss/no revenue
        cat = insert_category(bands_store, f"CAT-{n}"); asset = insert_asset(bands_store, f"A-{n}", depot, cat, replacement_cents=0)
        insert_returned_rental(bands_store, n + 1, customer, [asset], checked_out_at=stamp(D(2, 2)), due_at=stamp(D(2, 3)), deposit_held_cents=0)
        if maint is not None: insert_charge(bands_store, n + 1, "rental", 10000, stamp(D(2, 2))); insert_maintenance_order(bands_store, asset, stamp(D(2, 4)), "done", maint, ends_at=stamp(D(2, 5)))
    by_code = {r["category_code"]: r for r in cp.category_profitability_report(bands_store, start, end)["categories"]}
    assert [(by_code[f"CAT-{n}"]["margin_percent"], by_code[f"CAT-{n}"]["band"]) for n in range(5)] == [(40.0, "strong"), (20.0, "healthy"), (19.99, "thin"), (-0.01, "loss_making"), (None, "no_revenue")]
    for args, kwargs, code in (((end, start), {"life_years": 0}, "bad_int"), ((start, end), {"life_years": 0, "limit": 0}, "bad_int"), ((start, end), {"limit": 0}, "bad_int"),
            (("junk", "junk"), {"limit": 0}, "bad_int"), (("junk", end), {}, "bad_time"), ((start, "junk"), {}, "bad_time"), ((end, start), {}, "bad_window"),
            ((start, start), {}, "bad_window"), ((start, start + timedelta(days=3660, seconds=1)), {}, "bad_window")):
        with raises_code(ValidationError, code): cp.category_profitability_report(world, *args, **kwargs)  # type: ignore[arg-type]
    for kwargs in ({"life_years": 0}, {"life_years": 51}, {"life_years": True}, {"life_years": 1.5}, {"life_years": "10"}, {"life_years": None}, {"life_years": 10**5000},
            {"limit": 0}, {"limit": 1001}, {"limit": False}, {"limit": 1.5}, {"limit": "2"}, {"limit": 10**5000}):
        with raises_code(ValidationError, "bad_int"): cp.category_profitability_report(world, start, end, **kwargs)  # type: ignore[arg-type]
    for life in (1, 50): assert cp.category_profitability_report(world, start, end, life_years=life) == model(start, end, life)
    for bad in ("2026-02-01T09:00:00.500Z", "2026-02-01T09:00:00", "2026-02-01", "", "x" * 5000, 7, b"2026-02-01T09:00:00Z", start.replace(microsecond=1), start.replace(tzinfo=None), start.replace(tzinfo=OffsetlessTz())):
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught: cp.category_profitability_report(world, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    for code, error, err_code in (("NOPE", NotFoundError, "category_not_found"), ("power", NotFoundError, "category_not_found"), ("not a code", ValidationError, "bad_code"), ("", ValidationError, "blank")):
        with raises_code(error, err_code): cp.category_profitability(world, code, start, end)
    with raises_code(NotFoundError, "category_not_found"): cp.category_profitability(world, "unattributed", D(6, 1, 0), D(7, 1, 0))
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys, category=("POWER", "Power"), assets=(("GEN-1", "Generator", "100.00", "500.00", "36500.00"),)); opened = Store.open(db)
    insert_returned_rental(opened, 1, 1, [1], checked_out_at=stamp(D(2, 2)), due_at=stamp(D(2, 9)), deposit_held_cents=0)
    insert_returned_rental(opened, 2, 1, [], checked_out_at=stamp(D(2, 10)), due_at=stamp(D(2, 11)), deposit_held_cents=0)
    insert_charge(opened, 1, "rental", 30001, stamp(D(2, 2))); insert_charge(opened, 2, "other", 777, stamp(D(2, 10)))
    insert_maintenance_order(opened, 1, stamp(D(2, 5)), "done", 7000, ends_at=stamp(D(2, 7))); insert_payment(opened, 1, 1, "writeoff", 2000, stamp(D(2, 20)))
    expected = cp.category_profitability_report(opened, D(2, 1, 0), D(3, 1, 0)); opened.close()
    args = ("report", "category-profitability", "--from", stamp(D(2, 1, 0)), "--to", stamp(D(3, 1, 0)))
    code, payload = run_cli_json(db, capsys, *args); assert (code, payload) == (0, expected) and payload["totals"]["writeoff_cents"] == 2000 and payload["category_count"] == 2
    code, payload = run_cli_json(db, capsys, "report", "category-profitability-rows", "--from", "2026-02-01T02:00:00+02:00", "--to", stamp(D(3, 1, 0)), "--limit", "1", "--life-years", "5")
    assert code == 0 and len(payload) == 1 and payload[0]["rank"] == 1
    for extra in (("--limit", "0"), ("--life-years", "0"), ("--life-years", "51")):
        code, payload = run_cli_json(db, capsys, *args, *extra); assert code == 2 and payload["error"] == "bad_int"
    code, payload = run_cli_json(db, capsys, "report", "category-profitability", "--from", stamp(D(3, 1, 0)), "--to", stamp(D(2, 1, 0)))
    assert code == 2 and payload["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "category-profitability", "--from", "junk", "--to", stamp(D(3, 1, 0)))
    assert caught.value.code == 2
