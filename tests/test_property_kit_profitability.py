"""Property kit profitability: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (OffsetlessTz, audit_count, insert_asset, insert_category, insert_customer, insert_depot, insert_kit, raises_code, run_cli_json, seed_cli)
from kitward import kit_profitability as kp
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc; KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
def D(y, m, d, h=9): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rnd(fr):  # exact fraction to whole, halves away from zero
    mag = abs(fr); return (-1 if fr < 0 else 1) * ((2 * mag.numerator + mag.denominator) // (2 * mag.denominator))
def pct(part, total): return None if total <= 0 else rnd(Fraction(part * 10000, total)) / 100
def two(fr): return rnd(fr * 100) / 100
# code, depot, category, status, daily rate, replacement
ASSETS = [("GEN-1", "NORTH", "POWER", "available", 10001, 900001), ("GEN-2", "SOUTH", "POWER", "available", 8000, 600000), ("DRILL-1", "NORTH", "HAND", "available", 4000, 120001), ("SAW-1", "SOUTH", "HAND", "retired", 5000, 0),
    ("PUMP-1", "EAST", "POWER", "lost", 6000, 333333), ("MIX-1", "NORTH", "HAND", "maintenance", 7000, 1), ("LOOSE-1", "SOUTH", "POWER", "available", 9000, 500000)]
KITS = [("KIT-A", ["GEN-1", "DRILL-1"]), ("KIT-B", ["GEN-2", "DRILL-1"]), ("KIT-C", ["SAW-1", "PUMP-1", "MIX-1"]), ("KIT-D", ["MIX-1"]), ("KIT-EMPTY", []), ("KIT-Z", ["SAW-1"])]
# lines, charges (kind, cents, at), linked write-offs (cents, at)
RENTALS = [(["GEN-1", "DRILL-1"], [("rental", 30001, D(2026, 2, 10)), ("damage", 5000, D(2026, 2, 10)), ("rental", -1001, D(2026, 2, 11))], [(2001, D(2026, 2, 12))]), (["DRILL-1"], [("rental", 8000, D(2026, 3, 10))], []),
    (["GEN-2", "DRILL-1"], [("rental", 20000, D(2026, 2, 15)), ("late", -333, D(2026, 3, 15))], []), (["LOOSE-1"], [("rental", 7000, D(2026, 2, 20))], []),
    ([], [("other", 999, D(2026, 2, 20)), ("cleaning", -99, D(2026, 2, 21))], [(777, D(2026, 2, 22))]),
    (["SAW-1", "PUMP-1", "MIX-1", "LOOSE-1"], [("rental", 40003, D(2026, 3, 1, 0)), ("delivery", 1001, D(2026, 3, 2))], [(4001, D(2026, 3, 3))]),
    (["MIX-1"], [("other", -5001, D(2026, 1, 15)), ("rental", 1, D(2026, 4, 1, 0))], []),
    (["GEN-1", "GEN-2", "DRILL-1"], [("rental", 100003, D(2026, 2, 28)), ("cleaning", 333, D(2026, 3, 31))], [(999, D(2026, 3, 5))]),
    (["SAW-1"], [("damage", -1, D(2026, 2, 5))], []), (["PUMP-1"], [("rental", 10**12, D(2026, 2, 25))], []),
    (["GEN-2"], [("rental", 0, D(2026, 2, 18)), ("late", 12345, D(2025, 12, 31))], []), (["DRILL-1", "MIX-1"], [("rental", -20001, D(2026, 3, 20))], [(1, D(2026, 3, 21))])]
ORDERS = [("GEN-1", "done", 6000, D(2026, 2, 10)), ("DRILL-1", "done", 3000, D(2026, 3, 10)), ("GEN-2", "scheduled", 9999, D(2026, 2, 10)), ("LOOSE-1", "done", 1111, D(2026, 2, 10)),
    ("GEN-1", "done", 555, D(2026, 1, 10)), ("MIX-1", "done", 2222, D(2026, 3, 1)), ("SAW-1", "done", 333, D(2026, 2, 1, 0)),
    ("PUMP-1", "cancelled", 444, D(2026, 2, 10)), ("DRILL-1", "in_progress", 888, D(2026, 2, 10))]  # asset, status, cost, starts
BY_CODE = {a[0]: a for a in ASSETS}
def seed(store):
    depots = {c: insert_depot(store, c, active=0 if c == "EAST" else 1) for c in ("NORTH", "SOUTH", "EAST")}
    cats = {c: insert_category(store, c) for c in ("POWER", "HAND")}; cust = insert_customer(store, "CUST-1"); ids = {}
    for code, depot, cat, status, rate, repl in ASSETS: ids[code] = insert_asset(store, code, depots[depot], cats[cat], status=status, daily_rate_cents=rate, replacement_cents=repl)
    for code, members in KITS: insert_kit(store, code, [ids[m] for m in members])
    for rid, (lines, charges, writeoffs) in enumerate(RENTALS, 1):
        at = stamp(D(2026, 1, 2))
        store.connection.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?)", (rid, cust, at, stamp(D(2026, 1, 4)), at))
        for code in lines: store.connection.execute("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)", (rid, ids[code]))
        store.connection.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, created_at) VALUES (?, ?, ?, ?, ?, 'returned', ?)", (rid, rid, at, stamp(D(2026, 1, 4)), stamp(D(2026, 1, 4)), at))
        for kind, amount, when in charges: store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)", (rid, kind, amount, stamp(when)))
        for amount, when in writeoffs: store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) VALUES (?, ?, 'writeoff', ?, ?)", (cust, rid, amount, stamp(when)))
    store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) VALUES (?, NULL, 'writeoff', 500, ?)", (cust, stamp(D(2026, 2, 12))))
    for code, status, cost, when in ORDERS: store.connection.execute("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, ?, ?)", (ids[code], stamp(when), stamp(when + timedelta(days=1)), status, cost, stamp(D(2026, 1, 2))))
    store.connection.commit(); return store
def alloc(amount, lines):  # house split: depot then asset, remainder first
    ordered = sorted(lines, key=lambda c: (BY_CODE[c][1], c)); share = abs(amount) // len(ordered); share = -share if amount < 0 else share
    return [(code, share + (amount - share * len(ordered) if i == 0 else 0)) for i, code in enumerate(ordered)]
def model(start, end, life=10, kit_code=None, limit=None):
    seconds = int((end - start).total_seconds()); chosen = [k for k in KITS if kit_code in (None, k[0])]
    acc = {code: {"gross": 0, "credits": 0, "whole": 0, "writeoff": 0, "kinds": dict.fromkeys(KINDS, 0), "rentals": set(), "whole_rentals": set(), "comp_net": {}, "comp_wo": {}} for code, _ in chosen}
    kits_of = {a[0]: [code for code, members in chosen if a[0] in members] for a in ASSETS}; win_gross = win_credits = unattributed = win_writeoff = 0
    for rid, (lines, charges, writeoffs) in enumerate(RENTALS, 1):
        for kind, amount, when in charges:
            if not start <= when < end: continue
            win_gross += max(amount, 0); win_credits += max(-amount, 0)
            if not lines: unattributed += amount; continue
            for asset, cents in alloc(amount, lines):
                for code in kits_of[asset]:
                    a = acc[code]; a["gross" if amount > 0 else "credits"] += cents if amount > 0 else -cents if amount < 0 else 0
                    a["kinds"][kind] += cents; a["rentals"].add(rid); a["comp_net"][asset] = a["comp_net"].get(asset, 0) + cents
                    if set(dict(KITS)[code]) <= set(lines): a["whole"] += cents; a["whole_rentals"].add(rid)
        for amount, when in writeoffs:
            if not start <= when < end: continue
            win_writeoff += amount
            if not lines: continue
            for asset, cents in alloc(amount, lines):
                for code in kits_of[asset]: acc[code]["writeoff"] += cents; acc[code]["comp_wo"][asset] = acc[code]["comp_wo"].get(asset, 0) + cents
    maint = {}
    for code, status, cost, when in ORDERS:
        if status == "done" and start <= when < end: n, total = maint.get(code, (0, 0)); maint[code] = (n + 1, total + cost)
    entries = []
    for code, members in chosen:
        a = acc[code]; rows = []; repl = maint_cents = maint_orders = 0
        for asset in sorted(members):
            _, depot, cat, status, rate, asset_repl = BY_CODE[asset]; orders, cost = maint.get(asset, (0, 0))
            repl += asset_repl; maint_cents += cost; maint_orders += orders; net, wo = a["comp_net"].get(asset, 0), a["comp_wo"].get(asset, 0)
            depr = rnd(Fraction(asset_repl * seconds, life * 365 * 86400))
            rows.append({"asset_code": asset, "asset_name": f"Asset {asset}", "category_code": cat, "depot_code": depot, "status": status, "daily_rate_cents": rate, "replacement_cents": asset_repl, "net_revenue_cents": net, "maintenance_cents": cost, "maintenance_orders": orders, "writeoff_cents": wo, "depreciation_cents": depr, "profit_cents": net - cost - wo - depr})
        net = a["gross"] - a["credits"]; depr = rnd(Fraction(repl * seconds, life * 365 * 86400))
        direct = maint_cents + depr + a["writeoff"]; profit = net - direct; count = len(members)
        unrentable = any(BY_CODE[m][3] in ("retired", "lost") for m in members)
        flags = [name for name, applies in (("empty", count == 0), ("has_unrentable_component", unrentable), ("loss_making", bool(count) and profit < 0), ("no_revenue", bool(count) and net <= 0), ("writeoff_present", bool(a["writeoff"])), ("never_hired_whole", bool(count and a["rentals"] and not a["whole_rentals"]))) if applies]
        entry = {"kit_code": code, "kit_name": f"Kit {code}", "rank": None, "component_count": count, "empty": count == 0, "has_unrentable_component": unrentable, "replacement_value_cents": repl,
            "list_daily_rate_cents": sum(BY_CODE[m][4] for m in members), "rental_count": len(a["rentals"]), "whole_kit_rentals": len(a["whole_rentals"]), "partial_rentals": len(a["rentals"] - a["whole_rentals"]),
            "gross_revenue_cents": a["gross"], "credits_cents": a["credits"], "net_revenue_cents": net, "whole_kit_net_cents": a["whole"], "partial_net_cents": net - a["whole"], "whole_kit_share_percent": pct(a["whole"], net),
            "maintenance_cents": maint_cents, "maintenance_orders": maint_orders, "depreciation_cents": depr, "writeoff_cents": a["writeoff"], "direct_costs_cents": direct, "profit_cents": profit,
            "margin_percent": pct(profit, net), "return_on_replacement_percent": pct(profit, repl),
            "revenue_per_kit_day_cents": None if not count else two(Fraction(net * 86400, seconds)), "profit_per_kit_day_cents": None if not count else two(Fraction(profit * 86400, seconds)),
            "payback_years": None if profit <= 0 or repl <= 0 else two(Fraction(repl * seconds, profit * 365 * 86400)),
            "band": "empty" if not count else "profitable" if profit > 0 else "break_even" if profit == 0 else "loss_making", "flags": flags, "components": rows}
        entry.update({f"{kind}_cents": a["kinds"][kind] for kind in KINDS}); entries.append(entry)
    ranked = sorted((e for e in entries if not e["empty"]), key=lambda e: (-e["profit_cents"], -e["net_revenue_cents"], e["kit_code"]))
    for rank, entry in enumerate(ranked, 1): entry["rank"] = rank
    ordered = ranked + [e for e in entries if e["empty"]]
    money = ("replacement_value_cents", "gross_revenue_cents", "credits_cents", "net_revenue_cents", "whole_kit_net_cents", "partial_net_cents", "maintenance_cents", "depreciation_cents", "writeoff_cents", "direct_costs_cents", "profit_cents", *(f"{k}_cents" for k in KINDS))
    totals = {"kit_count": len(entries), "empty_kit_count": sum(e["empty"] for e in entries), "component_slots": sum(e["component_count"] for e in entries),
        "profitable_count": sum(e["band"] == "profitable" for e in entries), "break_even_count": sum(e["band"] == "break_even" for e in entries),
        "loss_making_count": sum(e["band"] == "loss_making" for e in entries), "maintenance_orders": sum(e["maintenance_orders"] for e in entries)}
    totals.update({f: sum(e[f] for e in entries) for f in money})
    totals.update({"margin_percent": pct(totals["profit_cents"], totals["net_revenue_cents"]), "whole_kit_share_percent": pct(totals["whole_kit_net_cents"], totals["net_revenue_cents"]),
        "window_gross_cents": win_gross, "window_credits_cents": win_credits, "window_net_revenue_cents": win_gross - win_credits, "window_writeoff_cents": win_writeoff, "unattributed_net_cents": unattributed})
    return {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": seconds, "life_years": life, "kits": ordered[:limit] if limit is not None else ordered, "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227)
    seen = dict.fromkeys(("profitable", "loss_making", "break_even", "empty", "truncated", "filtered", "unattributed", "writeoff", "never_whole", "unrentable", "no_revenue", "payback", "no_payback"), 0)
    fixed = [(D(2026, 2, 1, 0), D(2026, 4, 1, 0)), (D(2026, 1, 1, 0), D(2026, 2, 1, 0)), (D(2025, 12, 1, 0), D(2026, 5, 1, 0)), (D(2026, 3, 1, 0), D(2026, 3, 2, 0)), (D(2024, 1, 1, 0), D(2024, 4, 1, 0))]
    cases = [(s, e, life, kit, lim) for s, e in fixed for life, kit, lim in ((10, None, None), (1, "KIT-A", 1), (100, "KIT-EMPTY", 1000))]
    for _ in range(160):
        start = D(2025, 10, 1, 0) + timedelta(days=rng.randrange(0, 240), hours=rng.randrange(0, 24))
        cases.append((start, start + timedelta(days=rng.choice((1, 7, 28, 90, 365))), rng.choice((1, 5, 10, 100)), rng.choice((None, None, "KIT-C", "KIT-Z")), rng.choice((None, 1, 2, 1000))))
    for start, end, life, kit, limit in cases:
        got = kp.kit_profitability_report(store, stamp(start), stamp(end), life_years=life, kit_code=kit, limit=limit)
        assert got == model(start, end, life, kit, limit); full = model(start, end, life, kit)
        for entry in full["kits"]:
            seen[entry["band"]] += 1; seen["writeoff"] += "writeoff_present" in entry["flags"]; seen["never_whole"] += "never_hired_whole" in entry["flags"]
            seen["unrentable"] += entry["has_unrentable_component"]; seen["no_revenue"] += "no_revenue" in entry["flags"]; seen["payback"] += entry["payback_years"] is not None
            seen["no_payback"] += entry["payback_years"] is None and not entry["empty"]
        seen["truncated"] += limit is not None and len(got["kits"]) < len(full["kits"]); seen["filtered"] += kit is not None; seen["unattributed"] += full["totals"]["unattributed_net_cents"] != 0
    assert audit_count(store) == before; assert all(seen[k] >= 3 for k in seen), seen
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = kp.kit_profitability_report(store, "2026-02-01T00:00:00Z", "2026-04-01T00:00:00Z")
    assert empty["kits"] == [] and empty["totals"]["kit_count"] == 0 and empty["totals"]["margin_percent"] is None and empty["totals"]["window_net_revenue_cents"] == 0
    seed(store); start, end = D(2026, 2, 1, 0), D(2026, 4, 1, 0); full = model(start, end)
    assert kp.kit_profitability_report(store, "2026-02-01T02:00:00+02:00", "2026-04-01t00:00:00z") == full
    single = kp.kit_profitability(store, " KIT-B ", stamp(start), stamp(end))
    assert single == {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": full["window_seconds"], "life_years": 10, **next(e for e in full["kits"] if e["kit_code"] == "KIT-B")}
    assert kp.kit_profitability(store, "KIT-EMPTY", stamp(start), stamp(end))["rank"] is None
    rows = kp.kit_profitability_rows(kp.kit_profitability_report(store, stamp(start), stamp(end), limit=2))
    assert [r["kit_code"] for r in rows] == [e["kit_code"] for e in full["kits"][:2]] and rows[0]["flags"] == ",".join(full["kits"][0]["flags"]) and "components" not in rows[0]
    assert all(rows[i][k] == full["kits"][i][k] for i in range(2) for k in rows[i] if k != "flags")
    for foreign in ({}, {"kits": "x"}, {"kits": [{"kit_code": "KIT-A"}]}, []):
        with raises_code(ValidationError, "bad_report"): kp.kit_profitability_rows(foreign)  # type: ignore[arg-type]
    for code in ("KIT-NOPE", "kit-a"):
        with raises_code(NotFoundError, "kit_not_found"): kp.kit_profitability(store, code, stamp(start), stamp(end))
        with raises_code(NotFoundError, "kit_not_found"): kp.kit_profitability_report(store, stamp(start), stamp(end), kit_code=code)
    # precedence: start, end, window, life, limit, then kit shape/existence
    for args, kwargs, code in ((("junk", "junk"), {"life_years": 0}, "bad_time"), ((stamp(start), "junk"), {"life_years": 0}, "bad_time"),
            ((stamp(end), stamp(start)), {"life_years": 0}, "bad_window"), ((stamp(start), stamp(end)), {"life_years": 0, "limit": 0}, "bad_int"),
            ((stamp(start), stamp(end)), {"limit": 0, "kit_code": "NOPE"}, "bad_int")):
        with raises_code(ValidationError, code): kp.kit_profitability_report(store, *args, **kwargs)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_code"): kp.kit_profitability(store, "not a code!", "junk", "junk")
    for field in ("life_years", "limit"):
        for bad in (0, -1, 101 if field == "life_years" else 1001, True, 1.5, "3", None, 10**5000):
            if field == "limit" and bad is None: continue
            with raises_code(ValidationError, "bad_int"): kp.kit_profitability_report(store, stamp(start), stamp(end), **{field: bad})  # type: ignore[arg-type]
    assert kp.kit_profitability_report(store, stamp(start), stamp(end), life_years=1, limit=1000) == model(start, end, 1, None, 1000)
    assert kp.kit_profitability_report(store, stamp(start), stamp(start + timedelta(days=3660)), life_years=100) == model(start, start + timedelta(days=3660), 100)
    with raises_code(ValidationError, "bad_window"): kp.kit_profitability_report(store, stamp(start), stamp(start + timedelta(days=3660, seconds=1)))
    for bad in ("2026-02-01T00:00:00.500Z", "2026-02-01T00:00:00", "2026-02-01", "", "x" * 5000, 20260201, datetime(2026, 2, 1), datetime(2026, 2, 1, tzinfo=OffsetlessTz()), datetime(2026, 2, 1, 0, 0, 0, 500000, tzinfo=UTC)):
        for args in ((bad, stamp(end)), (stamp(start), bad)):
            with raises_code(ValidationError, "bad_time") as caught: kp.kit_profitability_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys); store = Store.open(db)
    asset = store.fetch_one("SELECT id FROM assets WHERE code = 'DRILL-1'")["id"]; cust = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")["id"]
    kit = store.connection.execute("INSERT INTO kits(code, name, created_at) VALUES ('KIT-CLI', 'Kit KIT-CLI', '2026-01-01T00:00:00Z')").lastrowid
    store.connection.execute("INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?)", (kit, asset))
    store.connection.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (1, ?, '2026-02-10T09:00:00Z', '2026-02-12T09:00:00Z', 'fulfilled', '2026-02-01T09:00:00Z')", (cust,))
    store.connection.execute("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (1, ?, 2500, 10000)", (asset,))
    store.connection.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, created_at) VALUES (1, 1, '2026-02-10T09:00:00Z', '2026-02-12T09:00:00Z', '2026-02-12T09:00:00Z', 'returned', '2026-02-01T09:00:00Z')")
    store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (1, 'rental', 30001, '2026-02-10T09:00:00Z')")
    store.connection.execute("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, cost_cents, created_at) VALUES (?, 'service', '2026-02-11T09:00:00Z', '2026-02-12T09:00:00Z', 'done', 1000, '2026-02-01T09:00:00Z')", (asset,))
    store.connection.commit(); expected = kp.kit_profitability_report(store, "2026-02-01T00:00:00Z", "2026-04-01T00:00:00Z", life_years=5, kit_code="KIT-CLI"); store.close()
    code, doc = run_cli_json(db, capsys, "report", "kit-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", "--life-years", "5", "--kit", "KIT-CLI")
    assert code == 0 and doc == expected and doc["kits"][0]["net_revenue_cents"] == 30001
    code, rows = run_cli_json(db, capsys, "report", "kit-profitability-rows", "--from", "2026-02-01T02:00:00+02:00", "--to", "2026-04-01T00:00:00Z", "--limit", "1")
    assert code == 0 and len(rows) == 1 and rows[0]["kit_code"] == "KIT-CLI"
    code, doc = run_cli_json(db, capsys, "report", "kit-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", "--kit", "NOPE")
    assert code == 1 and doc["error"] == "kit_not_found"
    for extra in (("--limit", "0"), ("--life-years", "0")):
        code, doc = run_cli_json(db, capsys, "report", "kit-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", *extra); assert code == 2 and doc["error"] == "bad_int"
    code, doc = run_cli_json(db, capsys, "report", "kit-profitability", "--from", "2026-04-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and doc["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "kit-profitability", "--from", "junk", "--to", "2026-04-01T00:00:00Z")
    assert caught.value.code == 2
