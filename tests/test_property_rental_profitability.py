"""Property rental profitability: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (OffsetlessTz, audit_count, insert_asset, insert_category, insert_customer, insert_depot, raises_code, run_cli_json, seed_cli)
from kitward import rental_profitability as rp
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc; KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
def D(y, m, d, h=9): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return None if t is None else t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rnd(fr):  # exact fraction to whole, halves away from zero
    mag = abs(fr); return (-1 if fr < 0 else 1) * ((2 * mag.numerator + mag.denominator) // (2 * mag.denominator))
def pct(part, total): return None if total <= 0 else rnd(Fraction(part * 10000, total)) / 100
def two(fr): return rnd(fr * 100) / 100
# code, depot, category, replacement
ASSETS = [("GEN-1", "NORTH", "POWER", 3650001), ("DRILL-1", "NORTH", "HAND", 730001), ("SAW-1", "SOUTH", "HAND", 0),
    ("PUMP-1", "EAST", "POWER", 333333), ("MIX-1", "SOUTH", "POWER", 1)]
BY_CODE = {a[0]: a for a in ASSETS}
# customer, lines, out, due, returned, status, held, charges, payments (kind, cents, note), inspection damage
RENTALS = [
    ("ALPHA", ["GEN-1", "SAW-1"], D(2026, 2, 2), D(2026, 2, 9), D(2026, 2, 10), "returned", 100000,
     [("rental", 70001), ("late", 10000), ("damage", 30000), ("damage", -5000), ("cleaning", 2000), ("delivery", 3000), ("other", -1), ("rental", 0)],
     [("payment", 90000, ""), ("payment", 1234, "other-payer"), ("refund", 3000, ""), ("writeoff", 7000, ""), ("refund", 100000, "deposit refund"), ("deposit", 100000, "")], [40000, 1]),
    ("BETA", ["DRILL-1"], D(2026, 2, 5), D(2026, 2, 7), D(2026, 2, 6), "returned", 50000, [("rental", 20000), ("damage", -4000)], [("payment", 20000, ""), ("refund", 55000, "Deposit Refunds issued")], [3000]),
    ("ALPHA", ["SAW-1"], D(2026, 2, 20), D(2026, 2, 22), None, "out", 20000, [("rental", 8000), ("late", 500)], [("refund", 5000, "DEPOSIT REFUND")], []),
    ("BETA", [], D(2026, 2, 11), D(2026, 2, 12), D(2026, 2, 12), "returned", 0, [("other", 9999), ("cleaning", -999)], [("writeoff", 1000, "")], [2500]),
    ("cust-3", ["SAW-1"], D(2026, 2, 1, 0), D(2026, 2, 3, 0), D(2026, 2, 3, 0), "returned", 100, [("rental", 5000), ("cleaning", -5000)], [("refund", 100, " deposit refund")], []),
    ("BETA", ["PUMP-1"], D(2026, 3, 10), D(2026, 3, 12), D(2026, 3, 9), "returned", 0, [("rental", -20001)], [], [777]),
    ("ALPHA", ["MIX-1"], D(2026, 3, 31, 23), D(2026, 4, 2), None, "out", 0, [("rental", 10**12)], [("payment", 10**12, "")], []),
    ("cust-3", ["GEN-1", "DRILL-1", "MIX-1"], D(2026, 1, 15), D(2026, 1, 16), D(2026, 1, 15), "returned", 700, [("rental", 33333)], [("refund", 701, "deposit refund")], []),
    ("BETA", ["DRILL-1"], D(2026, 4, 5), D(2026, 4, 4), D(2026, 4, 6), "out", 0, [("rental", 4000)], [], []),
    ("ALPHA", ["PUMP-1", "GEN-1"], D(2026, 2, 14), D(2026, 2, 21), None, "returned", 300, [("rental", 21000), ("damage", 9000)], [("payment", 1000, "")], [9000]),
    ("BETA", ["MIX-1"], D(2025, 12, 20), D(2025, 12, 27), D(2025, 12, 28), "returned", 0, [("rental", 7000), ("late", 1000)], [("writeoff", 8000, "")], []),
    ("cust-3", ["SAW-1", "MIX-1"], D(2026, 2, 25), D(2026, 2, 26), D(2026, 2, 26, 10), "returned", 0, [("rental", 10001), ("damage", 5000), ("damage", -6000)], [], [100]),
]
def seed(store):
    depots = {c: insert_depot(store, c, active=0 if c == "EAST" else 1) for c in ("NORTH", "SOUTH", "EAST", "WEST")}
    cats = {c: insert_category(store, c) for c in ("POWER", "HAND", "EMPTY")}
    custs = {c: insert_customer(store, c, blocked=1 if c == "ALPHA" else 0) for c in ("ALPHA", "BETA", "cust-3", "QUIET")}
    ids = {code: insert_asset(store, code, depots[depot], cats[cat], replacement_cents=repl) for code, depot, cat, repl in ASSETS}
    for rid, (cust, lines, out, due, back, status, held, charges, payments, insp) in enumerate(RENTALS, 1):
        store.connection.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?)",
            (rid, custs[cust], stamp(out), stamp(out + timedelta(days=30)), stamp(out)))
        for code in lines: store.connection.execute("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)", (rid, ids[code]))
        store.connection.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (rid, rid, stamp(out), stamp(due), stamp(back), status, held, stamp(out)))
        for kind, amount in charges: store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)", (rid, kind, amount, stamp(out)))
        for kind, amount, note in payments:
            payer = custs["BETA" if note == "other-payer" else cust]
            store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, ?, ?, ?, ?, ?)", (payer, rid, kind, amount, note, stamp(out)))
        for damage in insp: store.connection.execute("INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) VALUES (?, ?, 'fail', ?, ?)",
            (ids[lines[0] if lines else "GEN-1"], rid, damage, stamp(out)))
    for kind, amount, note in (("payment", 999999, ""), ("writeoff", 8888, ""), ("refund", 7777, "deposit refund")):  # unlinked: never attributed
        store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, NULL, ?, ?, ?, ?)", (custs["ALPHA"], kind, amount, note, stamp(D(2026, 2, 15))))
    store.connection.commit(); return store
def entry(rid, life):
    cust, lines, out, due, back, status, held, charges, payments, insp = RENTALS[rid - 1]
    ordered = sorted(lines); hire_end = back if back is not None else due; seconds = int((hire_end - out).total_seconds())
    gross = sum(max(a, 0) for _, a in charges); credits = sum(max(-a, 0) for _, a in charges); net = gross - credits
    cash = sum(a for k, a, _ in payments if k == "payment")
    dep_ref = sum(a for k, a, n in payments if k == "refund" and n.lower().startswith("deposit refund"))
    refunds = sum(a for k, a, n in payments if k == "refund" and not n.lower().startswith("deposit refund"))
    writeoff = sum(a for k, a, _ in payments if k == "writeoff"); insp_total = sum(insp)
    damage_net = sum(a for k, a in charges if k == "damage"); unrecovered = max(0, insp_total - max(0, damage_net))
    repl = sum(BY_CODE[c][3] for c in lines); depr = rnd(Fraction(repl * max(0, seconds), life * 365 * 86400))
    direct = depr + writeoff + unrecovered; profit = net - direct; outstanding = net - cash + refunds - writeoff
    flags = [name for name, applies in (("provisional", status == "out"), ("loss_making", profit < 0), ("writeoff_present", bool(writeoff)),
        ("unrecovered_damage", bool(unrecovered)), ("outstanding", status != "out" and outstanding > 0),
        ("deposit_over_refunded", dep_ref > held), ("negative_hire_duration", seconds < 0)) if applies]
    result = {"rental_id": rid, "reservation_id": rid, "customer_code": cust, "customer_name": f"Customer {cust}",
        "depot_code": BY_CODE[ordered[0]][1] if ordered else None, "asset_codes": ordered,
        "category_codes": sorted({BY_CODE[c][2] for c in lines}), "status": status, "provisional": status == "out",
        "checked_out_at": stamp(out), "due_at": stamp(due), "returned_at": stamp(back), "hire_seconds": seconds,
        "late_seconds": None if back is None else max(0, int((back - due).total_seconds())), "charge_count": len(charges),
        "gross_revenue_cents": gross, "credits_cents": credits, "net_revenue_cents": net, "cash_payments_cents": cash,
        "ordinary_refunds_cents": refunds, "writeoff_cents": writeoff, "outstanding_cents": outstanding,
        "collection_percent": pct(cash - refunds, net), "deposit_held_cents": held, "deposit_refunded_cents": dep_ref,
        "deposit_outstanding_cents": held - dep_ref, "inspection_count": len(insp), "inspection_damage_cents": insp_total,
        "unrecovered_damage_cents": unrecovered, "replacement_value_cents": repl, "depreciation_cents": depr,
        "direct_costs_cents": direct, "profit_cents": profit, "margin_percent": pct(profit, net),
        "profit_per_hire_day_cents": None if seconds <= 0 else two(Fraction(profit * 86400, seconds)),
        "band": "profitable" if profit > 0 else "break_even" if profit == 0 else "loss_making", "flags": flags}
    result.update({f"{kind}_cents": sum(a for k, a in charges if k == kind) for kind in KINDS}); return result
MONEY = ("gross_revenue_cents", "credits_cents", "net_revenue_cents", "cash_payments_cents", "ordinary_refunds_cents", "writeoff_cents",
    "outstanding_cents", "deposit_held_cents", "deposit_refunded_cents", "deposit_outstanding_cents", "inspection_damage_cents",
    "unrecovered_damage_cents", "depreciation_cents", "direct_costs_cents", "profit_cents", *(f"{k}_cents" for k in KINDS))
def totals(entries):
    result = {"rental_count": len(entries), "returned_count": sum(e["status"] == "returned" for e in entries),
        "out_count": sum(e["status"] == "out" for e in entries), "profitable_count": sum(e["band"] == "profitable" for e in entries),
        "break_even_count": sum(e["band"] == "break_even" for e in entries), "loss_making_count": sum(e["band"] == "loss_making" for e in entries),
        "hire_seconds": sum(e["hire_seconds"] for e in entries)}
    result.update({f: sum(e[f] for e in entries) for f in MONEY}); profits = sorted(e["profit_cents"] for e in entries)
    if profits:
        mid = len(profits) // 2; median = Fraction(profits[mid]) if len(profits) % 2 else Fraction(profits[mid - 1] + profits[mid], 2)
        result.update({"average_profit_cents": two(Fraction(result["profit_cents"], len(profits))), "median_profit_cents": two(median)})
    else: result.update({"average_profit_cents": None, "median_profit_cents": None})
    result.update({"margin_percent": pct(result["profit_cents"], result["net_revenue_cents"]),
        "collection_percent": pct(result["cash_payments_cents"] - result["ordinary_refunds_cents"], result["net_revenue_cents"])}); return result
def rollup(entries, key):
    groups = {}
    for e in entries: groups.setdefault(e[key], []).append(e)
    rows = [{key: name, "rental_count": len(m), "loss_making_count": sum(x["band"] == "loss_making" for x in m),
        "net_revenue_cents": sum(x["net_revenue_cents"] for x in m), "direct_costs_cents": sum(x["direct_costs_cents"] for x in m),
        "profit_cents": sum(x["profit_cents"] for x in m), "margin_percent": pct(sum(x["profit_cents"] for x in m), sum(x["net_revenue_cents"] for x in m)),
        "outstanding_cents": sum(x["outstanding_cents"] for x in m)} for name, m in groups.items()]
    return sorted(rows, key=lambda r: (-r["profit_cents"], str(r[key])))
def model(start, end, life=10, cust=None, depot=None, status=None, limit=None):
    entries = [entry(rid, life) for rid, r in enumerate(RENTALS, 1) if start <= r[2] < end]
    if cust is not None: entries = [e for e in entries if e["customer_code"] == cust]
    if depot is not None: entries = [e for e in entries if e["depot_code"] == depot]
    if status is not None: entries = [e for e in entries if e["status"] == status]
    ranked = sorted(entries, key=lambda e: (-e["profit_cents"], -e["net_revenue_cents"], e["rental_id"]))
    for rank, e in enumerate(ranked, 1): e["rank"] = rank
    selected = ranked[:limit] if limit is not None else ranked
    return {"starts_at": stamp(start), "ends_at": stamp(end), "life_years": life, "rentals": selected,
        "rental_count": len(selected), "truncated": limit is not None and len(ranked) > limit,
        "totals": totals(entries), "by_customer": rollup(entries, "customer_code"), "by_depot": rollup(entries, "depot_code")}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227)
    seen = dict.fromkeys(("profitable", "break_even", "loss_making", "provisional", "writeoff", "unrecovered", "outstanding", "over_refunded", "negative", "line_less", "truncated", "filtered", "empty"), 0)
    fixed = [(D(2026, 2, 1, 0), D(2026, 4, 1, 0)), (D(2025, 12, 1, 0), D(2026, 5, 1, 0)), (D(2026, 2, 1, 0), D(2026, 2, 2, 0)), (D(2024, 1, 1, 0), D(2024, 4, 1, 0))]
    cases = [(s, e, life, cust, depot, status, lim) for s, e in fixed
        for life, cust, depot, status, lim in ((10, None, None, None, None), (1, "ALPHA", None, None, 1), (100, None, "SOUTH", "out", 1000), (5, "QUIET", "WEST", None, None))]
    for _ in range(160):
        start = D(2025, 11, 1, 0) + timedelta(days=rng.randrange(0, 200), hours=rng.randrange(0, 24))
        cases.append((start, start + timedelta(days=rng.choice((1, 7, 28, 90, 365))), rng.choice((1, 5, 10, 100)),
            rng.choice((None, None, "BETA", "cust-3")), rng.choice((None, None, "NORTH", "EAST")), rng.choice((None, None, "out", "returned")), rng.choice((None, 1, 2, 1000))))
    for start, end, life, cust, depot, status, limit in cases:
        got = rp.rental_profitability_report(store, stamp(start), stamp(end), life_years=life, customer_code=cust, depot_code=depot, status=status, limit=limit)
        assert got == model(start, end, life, cust, depot, status, limit); full = model(start, end, life, cust, depot, status)
        for e in full["rentals"]:
            seen[e["band"]] += 1; seen["provisional"] += e["provisional"]; seen["writeoff"] += "writeoff_present" in e["flags"]
            seen["unrecovered"] += "unrecovered_damage" in e["flags"]; seen["outstanding"] += "outstanding" in e["flags"]
            seen["over_refunded"] += "deposit_over_refunded" in e["flags"]; seen["negative"] += "negative_hire_duration" in e["flags"]; seen["line_less"] += e["depot_code"] is None
        seen["truncated"] += got["truncated"]; seen["filtered"] += any(x is not None for x in (cust, depot, status)); seen["empty"] += not full["rentals"]
    assert audit_count(store) == before; assert all(seen[k] >= 3 for k in seen), seen
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = rp.rental_profitability_report(store, "2026-02-01T00:00:00Z", "2026-04-01T00:00:00Z")
    assert empty == {"starts_at": "2026-02-01T00:00:00Z", "ends_at": "2026-04-01T00:00:00Z", "life_years": 10, "rentals": [],
        "rental_count": 0, "truncated": False, "totals": totals([]), "by_customer": [], "by_depot": []}
    seed(store); start, end = D(2026, 2, 1, 0), D(2026, 4, 1, 0); full = model(start, end)
    assert rp.rental_profitability_report(store, "2026-02-01T02:00:00+02:00", "2026-04-01t00:00:00z") == full
    assert rp.rental_profitability_report(store, stamp(start), stamp(end), customer_code=" ALPHA ", depot_code=" NORTH ") == model(start, end, 10, "ALPHA", "NORTH")
    for rid in (1, 4, 6, 11): assert rp.rental_profitability(store, rid, life_years=5) == entry(rid, 5)
    rows = rp.profitability_rows(rp.rental_profitability_report(store, stamp(start), stamp(end), limit=3))
    assert len(rows) == 3 and all(rows[i]["asset_codes"] == ",".join(full["rentals"][i]["asset_codes"]) for i in range(3))
    assert all(rows[i]["flags"] == ",".join(full["rentals"][i]["flags"]) and rows[i]["category_codes"] == ",".join(full["rentals"][i]["category_codes"]) for i in range(3))
    for foreign in ({}, {"rentals": "x"}, {"rentals": [{"rental_id": 1}]}, [], {"rentals": ({"rental_id": 1, "profit_cents": 2},)}):
        with raises_code(ValidationError, "bad_report"): rp.profitability_rows(foreign)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "rental_not_found"): rp.rental_profitability(store, 999)
    for code, kwargs in (("customer_not_found", {"customer_code": "alpha"}), ("depot_not_found", {"depot_code": "north"})):
        with raises_code(NotFoundError, code): rp.rental_profitability_report(store, stamp(start), stamp(end), **kwargs)
    # precedence: start, end, window, life, limit, status, code shapes, existence
    for args, kwargs, code in ((("junk", "junk"), {"life_years": 0}, "bad_time"), ((stamp(start), "junk"), {"life_years": 0}, "bad_time"),
            ((stamp(end), stamp(start)), {"life_years": 0}, "bad_window"), ((stamp(start), stamp(end)), {"life_years": 0, "limit": 0}, "bad_int"),
            ((stamp(start), stamp(end)), {"limit": 0, "status": "x"}, "bad_int"), ((stamp(start), stamp(end)), {"status": "x", "customer_code": "not a code!"}, "bad_choice"),
            ((stamp(start), stamp(end)), {"customer_code": "not a code!", "depot_code": "NOPE"}, "bad_code")):
        with raises_code(ValidationError, code): rp.rental_profitability_report(store, *args, **kwargs)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "customer_not_found"): rp.rental_profitability_report(store, stamp(start), stamp(end), customer_code="NOPE", depot_code="NOPE")
    for field in ("life_years", "limit"):
        for bad in (0, -1, 101 if field == "life_years" else 1001, True, 1.5, "3", None, 10**5000):
            if field == "limit" and bad is None: continue
            with raises_code(ValidationError, "bad_int"): rp.rental_profitability_report(store, stamp(start), stamp(end), **{field: bad})  # type: ignore[arg-type]
    for bad_id in (0, -1, True, 1.5, "1", None, 10**5000):
        with raises_code(ValidationError, "bad_int"): rp.rental_profitability(store, bad_id, life_years=0)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"): rp.rental_profitability(store, 1, life_years=101)
    for bad_status in ("cancelled", " out", "", "x" * 5000, 7, ["out"]):
        with raises_code(ValidationError, "bad_choice") as caught: rp.rental_profitability_report(store, stamp(start), stamp(end), status=bad_status)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    assert rp.rental_profitability_report(store, stamp(start), stamp(start + timedelta(days=3660)), life_years=100, limit=1000) == model(start, start + timedelta(days=3660), 100, limit=1000)
    with raises_code(ValidationError, "bad_window"): rp.rental_profitability_report(store, stamp(start), stamp(start + timedelta(days=3660, seconds=1)))
    for bad in ("2026-02-01T00:00:00.500Z", "2026-02-01T00:00:00", "2026-02-01", "", "x" * 5000, 20260201, datetime(2026, 2, 1), datetime(2026, 2, 1, tzinfo=OffsetlessTz()), datetime(2026, 2, 1, 0, 0, 0, 500000, tzinfo=UTC)):
        for args in ((bad, stamp(end)), (stamp(start), bad)):
            with raises_code(ValidationError, "bad_time") as caught: rp.rental_profitability_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys); store = Store.open(db)
    asset = store.fetch_one("SELECT id FROM assets WHERE code = 'DRILL-1'")["id"]; cust = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")["id"]
    store.connection.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (1, ?, '2026-02-10T09:00:00Z', '2026-02-12T09:00:00Z', 'fulfilled', '2026-02-01T09:00:00Z')", (cust,))
    store.connection.execute("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (1, ?, 2500, 10000)", (asset,))
    store.connection.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (1, 1, '2026-02-10T09:00:00Z', '2026-02-12T09:00:00Z', '2026-02-13T09:00:00Z', 'returned', 10000, '2026-02-01T09:00:00Z')")
    store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (1, 'rental', 30001, '2026-02-10T09:00:00Z'), (1, 'damage', 5000, '2026-02-13T09:00:00Z')")
    store.connection.execute("INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) VALUES (?, 1, 'fail', 8000, '2026-02-13T09:00:00Z')", (asset,))
    store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, 1, 'payment', 20000, '', '2026-02-14T09:00:00Z'), (?, 1, 'refund', 10000, 'deposit refund', '2026-02-14T09:00:00Z')", (cust, cust))
    store.connection.commit(); expected = rp.rental_profitability_report(store, "2026-02-01T00:00:00Z", "2026-04-01T00:00:00Z", life_years=5, customer_code="CUST-1", depot_code="MAIN", status="returned"); store.close()
    code, doc = run_cli_json(db, capsys, "report", "rental-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", "--life-years", "5", "--customer", "CUST-1", "--depot", "MAIN", "--status", "returned")
    assert code == 0 and doc == expected and doc["rentals"][0]["unrecovered_damage_cents"] == 3000
    code, rows = run_cli_json(db, capsys, "report", "rental-profitability-rows", "--from", "2026-02-01T02:00:00+02:00", "--to", "2026-04-01T00:00:00Z", "--limit", "1")
    assert code == 0 and len(rows) == 1 and rows[0]["asset_codes"] == "DRILL-1"
    code, doc = run_cli_json(db, capsys, "report", "rental-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", "--customer", "NOPE")
    assert code == 1 and doc["error"] == "customer_not_found"
    for extra, error in ((("--limit", "0"), "bad_int"), (("--life-years", "0"), "bad_int"), (("--status", "cancelled"), "bad_choice")):
        code, doc = run_cli_json(db, capsys, "report", "rental-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", *extra); assert code == 2 and doc["error"] == error
    code, doc = run_cli_json(db, capsys, "report", "rental-profitability", "--from", "2026-04-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and doc["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "rental-profitability", "--from", "junk", "--to", "2026-04-01T00:00:00Z")
    assert caught.value.code == 2
