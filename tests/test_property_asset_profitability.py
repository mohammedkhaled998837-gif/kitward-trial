"""Property asset (rental cohort) profitability: exact model, boundaries, CLI."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (OffsetlessTz, audit_count, insert_asset, insert_category, insert_customer, insert_depot, raises_code, run_cli_json, seed_cli)
from kitward import rental_profitability as rp
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc; KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
MONEY = ("gross_revenue_cents", "credits_cents", "net_revenue_cents", "cash_payments_cents", "ordinary_refunds_cents", "writeoff_cents", "outstanding_cents", "deposit_held_cents", "deposit_refunded_cents", "deposit_outstanding_cents", "inspection_damage_cents", "unrecovered_damage_cents", "depreciation_cents", "direct_costs_cents", "profit_cents")
def D(y, m, d, h=9): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rnd(fr):
    mag = abs(fr); return (-1 if fr < 0 else 1) * ((2 * mag.numerator + mag.denominator) // (2 * mag.denominator))
def pct(part, total): return None if total <= 0 else rnd(Fraction(part * 10000, total)) / 100
def two(fr): return rnd(fr * 100) / 100
# code -> depot, category, replacement
ASSETS = {"GEN-1": ("NORTH", "POWER", 900001), "GEN-2": ("SOUTH", "POWER", 600000), "DRILL-1": ("NORTH", "HAND", 120001), "SAW-1": ("SOUTH", "HAND", 0), "PUMP-1": ("EAST", "POWER", 333333)}
# customer, lines, out, due, returned, status, held, charges, payments(kind, amt, note), inspections(asset, damage)
RENTALS = [
    ("CUST-1", ["GEN-1", "DRILL-1"], D(2026, 2, 2), D(2026, 2, 4), D(2026, 2, 5), "returned", 100000, [("rental", 30001), ("damage", 5000), ("rental", -1001), ("late", 2500)], [("payment", 20000, ""), ("refund", 1000, "goodwill"), ("writeoff", 2001, ""), ("refund", 40000, "Deposit Refund"), ("deposit", 100000, "")], [("GEN-1", 8000), ("DRILL-1", 500)]),
    ("CUST-1", ["SAW-1"], D(2026, 2, 3), D(2026, 2, 4), D(2026, 2, 4), "returned", 0, [], [], []),
    ("CUST-2", ["GEN-2"], D(2026, 2, 10), D(2026, 2, 12), None, "out", 50000, [("rental", 20000), ("delivery", 1001)], [("payment", 5000, "")], []),
    ("CUST-2", [], D(2026, 2, 15), D(2026, 2, 16), D(2026, 2, 20), "returned", 10000, [("other", 999), ("cleaning", -99)], [("refund", 15000, "deposit refund over"), ("writeoff", 777, "")], []),
    ("cust-3", ["PUMP-1", "GEN-2", "DRILL-1"], D(2026, 3, 1, 0), D(2026, 3, 3, 0), D(2026, 3, 3, 0), "returned", 30000, [("rental", 10**12), ("damage", -4000)], [("payment", 10**11, ""), ("refund", 30000, " deposit refund")], [("PUMP-1", 3000)]),
    ("CUST-1", ["DRILL-1"], D(2026, 3, 5), D(2026, 3, 6), D(2026, 3, 4), "returned", 5000, [("rental", -5001)], [], [("DRILL-1", 9000)]),
    ("CUST-2", ["GEN-1"], D(2026, 3, 10), D(2026, 3, 12), D(2026, 3, 11), "out", 0, [("rental", 8000)], [("payment", 9000, "")], []),
    ("cust-3", ["GEN-2", "SAW-1"], D(2026, 4, 1, 0), D(2026, 4, 2, 0), None, "returned", 20000, [("rental", 12345), ("other", 0)], [("writeoff", 12345, "")], [("GEN-2", 100)]),
    ("CUST-1", ["PUMP-1"], D(2025, 12, 31), D(2026, 1, 2), D(2026, 1, 2), "returned", 0, [("rental", 7000)], [("payment", 7000, "")], []),
    ("CUST-2", ["DRILL-1", "SAW-1"], D(2026, 2, 20), D(2026, 2, 21), D(2026, 2, 21, 10), "returned", 8000, [("cleaning", 333), ("damage", 1)], [("refund", 8000, "DEPOSIT REFUNDS")], [("SAW-1", 1)]),
]
def seed(store):
    depots = {c: insert_depot(store, c, active=0 if c == "EAST" else 1) for c in ("NORTH", "SOUTH", "EAST")}
    cats = {c: insert_category(store, c) for c in ("POWER", "HAND")}
    custs = {c: insert_customer(store, c, blocked=1 if c == "CUST-2" else 0) for c in ("CUST-1", "CUST-2", "cust-3")}
    ids = {code: insert_asset(store, code, depots[d], cats[c], replacement_cents=r) for code, (d, c, r) in ASSETS.items()}
    ex = store.connection.execute
    for rid, (cust, lines, out, due, returned, status, held, charges, payments, inspections) in enumerate(RENTALS, 1):
        ex("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?)", (rid, custs[cust], stamp(out), stamp(max(due, out + timedelta(days=1))), stamp(out)))
        for code in lines: ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)", (rid, ids[code]))
        ex("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
           (rid, rid, stamp(out), stamp(due), None if returned is None else stamp(returned), status, held, stamp(out)))
        for kind, amount in charges: ex("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)", (rid, kind, amount, stamp(out)))
        for kind, amount, note in payments: ex("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, ?, ?, ?, ?, ?)", (custs[cust], rid, kind, amount, note, stamp(out)))
        for code, damage in inspections: ex("INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) VALUES (?, ?, 'fail', ?, ?)", (ids[code], rid, damage, stamp(out)))
    ex("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) VALUES (?, NULL, 'payment', 424242, ?)", (custs["CUST-1"], stamp(D(2026, 2, 10))))
    ex("INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) VALUES (?, NULL, 'fail', 654321, ?)", (ids["GEN-1"], stamp(D(2026, 2, 10))))
    store.connection.commit(); return store
def entry(rid, life):
    cust, lines, out, due, returned, status, held, charges, payments, inspections = RENTALS[rid - 1]; lines = sorted(lines)
    hire_end = returned if returned is not None else due; hire = int((hire_end - out).total_seconds()); still = status == "out"
    gross = sum(a for _, a in charges if a > 0); credits = sum(-a for _, a in charges if a < 0); net = gross - credits
    cash = sum(a for k, a, _ in payments if k == "payment"); writeoff = sum(a for k, a, _ in payments if k == "writeoff")
    dep_ref = sum(a for k, a, n in payments if k == "refund" and n.lower().startswith("deposit refund"))
    refunds = sum(a for k, a, n in payments if k == "refund" and not n.lower().startswith("deposit refund"))
    insp_damage = sum(d for _, d in inspections); damage_net = sum(a for k, a in charges if k == "damage")
    unrecovered = max(0, insp_damage - max(0, damage_net)); repl = sum(ASSETS[c][2] for c in lines)
    depr = rnd(Fraction(repl * max(0, hire), life * 365 * 86400)); direct = depr + writeoff + unrecovered; profit = net - direct
    outstanding = net - cash + refunds - writeoff
    flags = [n for n, ok in (("provisional", still), ("loss_making", profit < 0), ("writeoff_present", bool(writeoff)), ("unrecovered_damage", bool(unrecovered)),
        ("outstanding", not still and outstanding > 0), ("deposit_over_refunded", dep_ref > held), ("negative_hire_duration", hire < 0)) if ok]
    result = {"rental_id": rid, "reservation_id": rid, "customer_code": cust, "customer_name": f"Customer {cust}",
        "depot_code": ASSETS[lines[0]][0] if lines else None, "asset_codes": lines, "category_codes": sorted({ASSETS[c][1] for c in lines}),
        "status": status, "provisional": still, "checked_out_at": stamp(out), "due_at": stamp(due),
        "returned_at": None if returned is None else stamp(returned), "hire_seconds": hire,
        "late_seconds": None if returned is None else max(0, int((returned - due).total_seconds())), "charge_count": len(charges),
        "gross_revenue_cents": gross, "credits_cents": credits, "net_revenue_cents": net, "cash_payments_cents": cash,
        "ordinary_refunds_cents": refunds, "writeoff_cents": writeoff, "outstanding_cents": outstanding,
        "collection_percent": pct(cash - refunds, net), "deposit_held_cents": held, "deposit_refunded_cents": dep_ref,
        "deposit_outstanding_cents": held - dep_ref, "inspection_count": len(inspections), "inspection_damage_cents": insp_damage,
        "unrecovered_damage_cents": unrecovered, "replacement_value_cents": repl, "depreciation_cents": depr,
        "direct_costs_cents": direct, "profit_cents": profit, "margin_percent": pct(profit, net),
        "profit_per_hire_day_cents": None if hire <= 0 else two(Fraction(profit * 86400, hire)),
        "band": "profitable" if profit > 0 else "break_even" if profit == 0 else "loss_making", "flags": flags}
    result.update({f"{k}_cents": sum(a for kind, a in charges if kind == k) for k in KINDS}); return result
def rollup(entries, key):
    groups = {}
    for e in entries: groups.setdefault(e[key], []).append(e)
    rows = [{key: name, "rental_count": len(m), "loss_making_count": sum(x["band"] == "loss_making" for x in m),
        "net_revenue_cents": sum(x["net_revenue_cents"] for x in m), "direct_costs_cents": sum(x["direct_costs_cents"] for x in m),
        "profit_cents": sum(x["profit_cents"] for x in m), "margin_percent": pct(sum(x["profit_cents"] for x in m), sum(x["net_revenue_cents"] for x in m)),
        "outstanding_cents": sum(x["outstanding_cents"] for x in m)} for name, m in groups.items()]
    return sorted(rows, key=lambda r: (-r["profit_cents"], str(r[key])))
def model(start, end, life=10, customer=None, depot=None, status=None, limit=None):
    entries = [entry(rid, life) for rid, r in enumerate(RENTALS, 1) if start <= r[2] < end]
    if customer is not None: entries = [e for e in entries if e["customer_code"] == customer]
    if depot is not None: entries = [e for e in entries if e["depot_code"] == depot]
    if status is not None: entries = [e for e in entries if e["status"] == status]
    ranked = sorted(entries, key=lambda e: (-e["profit_cents"], -e["net_revenue_cents"], e["rental_id"]))
    for rank, e in enumerate(ranked, 1): e["rank"] = rank
    totals = {"rental_count": len(entries), "returned_count": sum(e["status"] == "returned" for e in entries), "out_count": sum(e["status"] == "out" for e in entries),
        "profitable_count": sum(e["band"] == "profitable" for e in entries), "break_even_count": sum(e["band"] == "break_even" for e in entries),
        "loss_making_count": sum(e["band"] == "loss_making" for e in entries), "hire_seconds": sum(e["hire_seconds"] for e in entries)}
    totals.update({f: sum(e[f] for e in entries) for f in (*MONEY, *(f"{k}_cents" for k in KINDS))})
    profits = sorted(e["profit_cents"] for e in entries)
    if profits:
        mid = len(profits) // 2; median = Fraction(profits[mid]) if len(profits) % 2 else Fraction(profits[mid - 1] + profits[mid], 2)
        totals["average_profit_cents"] = two(Fraction(totals["profit_cents"], len(profits))); totals["median_profit_cents"] = two(median)
    else: totals["average_profit_cents"] = totals["median_profit_cents"] = None
    totals["margin_percent"] = pct(totals["profit_cents"], totals["net_revenue_cents"])
    totals["collection_percent"] = pct(totals["cash_payments_cents"] - totals["ordinary_refunds_cents"], totals["net_revenue_cents"])
    selected = ranked[:limit] if limit is not None else ranked
    return {"starts_at": stamp(start), "ends_at": stamp(end), "life_years": life, "rentals": selected,
        "rental_count": len(selected), "truncated": limit is not None and len(ranked) > limit, "totals": totals,
        "by_customer": rollup(entries, "customer_code"), "by_depot": rollup(entries, "depot_code")}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227)
    seen = dict.fromkeys(("profitable", "loss_making", "break_even", "truncated", "filtered", "provisional", "unrecovered", "over_refunded", "negative_hire", "outstanding", "empty", "lineless"), 0)
    fixed = [(D(2026, 2, 1, 0), D(2026, 4, 1, 0)), (D(2026, 2, 2), D(2026, 2, 3)), (D(2025, 12, 1, 0), D(2026, 5, 1, 0)), (D(2024, 1, 1, 0), D(2024, 4, 1, 0)), (D(2026, 3, 1, 0), D(2026, 4, 1, 0))]
    cases = [(s, e, life, cust, depot, status, lim) for s, e in fixed for life, cust, depot, status, lim in ((10, None, None, None, None), (1, "CUST-1", None, "returned", 1), (100, None, "SOUTH", None, 1000), (5, None, None, "out", 2))]
    for _ in range(160):
        start = D(2025, 11, 1, 0) + timedelta(days=rng.randrange(0, 180), hours=rng.randrange(0, 24))
        cases.append((start, start + timedelta(days=rng.choice((1, 7, 28, 90, 365))), rng.choice((1, 5, 10, 100)),
            rng.choice((None, None, "CUST-2", "cust-3")), rng.choice((None, None, "NORTH", "EAST")), rng.choice((None, None, "out", "returned")), rng.choice((None, 1, 3, 1000))))
    for start, end, life, cust, depot, status, limit in cases:
        got = rp.rental_profitability_report(store, stamp(start), stamp(end), life_years=life, customer_code=cust, depot_code=depot, status=status, limit=limit)
        assert got == model(start, end, life, cust, depot, status, limit); full = model(start, end, life, cust, depot, status)
        for e in full["rentals"]:
            seen[e["band"]] += 1; seen["provisional"] += e["provisional"]; seen["unrecovered"] += "unrecovered_damage" in e["flags"]
            seen["over_refunded"] += "deposit_over_refunded" in e["flags"]; seen["negative_hire"] += "negative_hire_duration" in e["flags"]
            seen["outstanding"] += "outstanding" in e["flags"]; seen["lineless"] += e["depot_code"] is None
        seen["truncated"] += got["truncated"]; seen["filtered"] += any(v is not None for v in (cust, depot, status)); seen["empty"] += not full["rentals"]
    assert audit_count(store) == before; assert all(seen[k] >= 3 for k in seen), seen
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = rp.rental_profitability_report(store, "2026-02-01T00:00:00Z", "2026-04-01T00:00:00Z")
    assert empty["rentals"] == [] and empty["rental_count"] == 0 and empty["truncated"] is False
    assert empty["by_customer"] == [] and empty["by_depot"] == [] and empty["totals"]["rental_count"] == 0
    assert empty["totals"]["average_profit_cents"] is None and empty["totals"]["median_profit_cents"] is None
    assert empty["totals"]["margin_percent"] is None and empty["totals"]["collection_percent"] is None
    seed(store); start, end = D(2026, 2, 1, 0), D(2026, 4, 1, 0); full = model(start, end)
    assert rp.rental_profitability_report(store, "2026-02-01T02:00:00+02:00", "2026-04-01t00:00:00z") == full
    assert rp.rental_profitability(store, 5, life_years=1) == entry(5, 1) and "rank" not in rp.rental_profitability(store, 5)
    rows = rp.profitability_rows(rp.rental_profitability_report(store, stamp(start), stamp(end), limit=2))
    assert [r["rental_id"] for r in rows] == [e["rental_id"] for e in full["rentals"][:2]]
    assert rows[0]["asset_codes"] == ",".join(full["rentals"][0]["asset_codes"]) and rows[0]["flags"] == ",".join(full["rentals"][0]["flags"])
    assert all(rows[i][k] == full["rentals"][i][k] for i in range(2) for k in rows[i] if k not in ("asset_codes", "category_codes", "flags"))
    for foreign in ({}, {"rentals": "x"}, {"rentals": [{"rental_id": 1}]}, []):
        with raises_code(ValidationError, "bad_report"): rp.profitability_rows(foreign)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "rental_not_found"): rp.rental_profitability(store, 999)
    for field, code in (("customer_code", "customer_not_found"), ("depot_code", "depot_not_found")):
        with raises_code(NotFoundError, code): rp.rental_profitability_report(store, stamp(start), stamp(end), **{field: "NOPE"})  # type: ignore[arg-type]
    # precedence: start, end, window, life, limit, status, shapes, existence
    for args, kwargs, code in ((("junk", "junk"), {"life_years": 0}, "bad_time"), ((stamp(start), "junk"), {"life_years": 0}, "bad_time"),
            ((stamp(end), stamp(start)), {"life_years": 0}, "bad_window"), ((stamp(start), stamp(end)), {"life_years": 0, "limit": 0}, "bad_int"),
            ((stamp(start), stamp(end)), {"limit": 0, "status": "gone"}, "bad_int"), ((stamp(start), stamp(end)), {"status": "gone", "customer_code": "NOPE"}, "bad_choice"),
            ((stamp(start), stamp(end)), {"customer_code": "not a code!", "depot_code": "NOPE"}, "bad_code")):
        with raises_code(ValidationError, code): rp.rental_profitability_report(store, *args, **kwargs)  # type: ignore[arg-type]
    for field in ("life_years", "limit", "rental_id"):
        for bad in (0, -1, 101 if field == "life_years" else 1001 if field == "limit" else 2**63, True, 1.5, "3", None, 10**5000):
            if field == "limit" and bad is None: continue
            with raises_code(ValidationError, "bad_int"):
                rp.rental_profitability(store, bad) if field == "rental_id" else rp.rental_profitability_report(store, stamp(start), stamp(end), **{field: bad})  # type: ignore[arg-type]
    assert rp.rental_profitability_report(store, stamp(start), stamp(end), life_years=100, limit=1000, status="out") == model(start, end, 100, status="out", limit=1000)
    assert rp.rental_profitability_report(store, stamp(start), stamp(start + timedelta(days=3660))) == model(start, start + timedelta(days=3660))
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
    store.connection.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (1, 1, '2026-02-10T09:00:00Z', '2026-02-13T09:00:00Z', '2026-02-12T09:00:00Z', 'returned', 10000, '2026-02-01T09:00:00Z')")
    store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (1, 'rental', 30001, '2026-02-10T09:00:00Z')")
    store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, 1, 'refund', 10000, 'deposit refund', '2026-02-12T09:00:00Z')", (cust,))
    store.connection.commit(); expected = rp.rental_profitability_report(store, "2026-02-01T00:00:00Z", "2026-04-01T00:00:00Z", life_years=5); store.close()
    code, doc = run_cli_json(db, capsys, "report", "rental-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", "--life-years", "5")
    assert code == 0 and doc == expected and doc["rentals"][0]["net_revenue_cents"] == 30001
    code, rows = run_cli_json(db, capsys, "report", "rental-profitability-rows", "--from", "2026-02-01T02:00:00+02:00", "--to", "2026-04-01T00:00:00Z", "--limit", "1", "--status", "returned")
    assert code == 0 and len(rows) == 1 and rows[0]["asset_codes"] == "DRILL-1"
    code, doc = run_cli_json(db, capsys, "report", "rental-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", "--customer", "NOPE")
    assert code == 1 and doc["error"] == "customer_not_found"
    for extra in (("--limit", "0"), ("--life-years", "0"), ("--status", "gone")):
        code, doc = run_cli_json(db, capsys, "report", "rental-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", *extra)
        assert code == 2 and doc["error"] in ("bad_int", "bad_choice")
    code, doc = run_cli_json(db, capsys, "report", "rental-profitability", "--from", "2026-04-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and doc["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "rental-profitability", "--from", "junk", "--to", "2026-04-01T00:00:00Z")
    assert caught.value.code == 2
