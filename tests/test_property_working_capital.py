"""Property working capital: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E401, E501, E701, E702 -- packed size cap
# fmt: off
import calendar, random; from datetime import datetime, timedelta, timezone; from fractions import Fraction; from typing import Any; import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_asset, insert_category, insert_customer, insert_depot, insert_vendor, raises_code, run_cli_json, seed_cli)
from kitward import working_capital as wc; from kitward.errors import ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(y, m, d, h=9): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return None if t is None else t.strftime("%Y-%m-%dT%H:%M:%SZ")
def two(fr): return ((fr * 100 + Fraction(1, 2)).numerator // (fr * 100 + Fraction(1, 2)).denominator) / 100
pct = lambda part, total: None if total <= 0 else two(Fraction(part * 100, total))  # noqa: E731
ratio = lambda part, total: None if total <= 0 else two(Fraction(part, total))  # noqa: E731
CUSTS = [("ALPHA", 1, 80000), ("BETA", 0, 0), ("DELTA", 0, 5000), ("QUIET", 0, 0), ("cust-3", 0, 0)]  # code, blocked, limit
# customer, checkout, held, charges (at, cents), payments (payer, at, kind, cents, note)
RENTALS = [("ALPHA", D(2025, 11, 15), 50000, [(D(2025, 12, 1), 100001), (D(2026, 1, 10), -10001), (D(2026, 7, 2), 77777)],
     [("ALPHA", D(2025, 11, 15), "deposit", 50000, ""), ("ALPHA", D(2026, 1, 15), "payment", 40000, ""), ("ALPHA", D(2026, 2, 1), "refund", 20000, "Deposit refund partial"),
      ("ALPHA", D(2026, 2, 2), "refund", 3000, ""), ("ALPHA", D(2026, 3, 1), "writeoff", 7000, ""), ("BETA", D(2026, 4, 20), "payment", 1111, "other payer")]),
    ("BETA", D(2026, 1, 5), 0, [(D(2026, 1, 6), 30000), (D(2026, 4, 1), 0)], [("BETA", D(2026, 1, 20), "payment", 45000, ""), ("BETA", D(2026, 1, 21), "refund", 5000, "")]),
    ("cust-3", D(2026, 2, 10), 10000, [(D(2026, 2, 11), 20000)], [("cust-3", D(2026, 2, 12), "refund", 13000, "deposit refund")]),
    ("DELTA", D(2026, 3, 1), 0, [(D(2026, 3, 2), -5000)], [("DELTA", D(2026, 3, 3), "refund", 2000, " deposit refund"), ("DELTA", D(2026, 3, 4), "refund", 1000, "DEPOSIT REFUNDS")]),
    ("ALPHA", D(2026, 6, 15), 99999, [(D(2026, 6, 16), 10**12)], [("ALPHA", D(2026, 6, 17), "payment", 10**12, "")]),
    ("BETA", D(2025, 6, 1), 800, [(D(2025, 6, 2), 800)], [("BETA", D(2025, 6, 3), "refund", 800, "deposit refund")])]
UNLINKED = [("QUIET", D(2026, 4, 15), "payment", 12345, ""), ("QUIET", D(2026, 4, 16), "refund", 2345, "deposit refund"), ("DELTA", D(2026, 4, 17), "deposit", 9999, "")]
VENDORS = {"VEND-1": "Vendor One", "VEND-2": "Vendor Two"}
POS = [("VEND-1", "placed", D(2026, 1, 10), [(10, 4, 10000), (2, 2, 5000)]), ("VEND-1", "received", D(2025, 12, 1), [(2, 2, 5000)]),
    ("VEND-2", "placed", D(2026, 2, 1), [(3, 0, 7000)]), ("VEND-2", "draft", None, [(5, 0, 1000)]), ("VEND-2", "cancelled", D(2026, 1, 1), [(1, 0, 2000)]),
    ("VEND-1", "placed", None, [(1, 0, 7000)]), ("VEND-1", "placed", D(2026, 8, 1), [(3, 0, 9000)]), ("VEND-2", "received", D(2026, 5, 1), [(1, 1, 21000)]),
    ("VEND-1", "draft", D(2026, 9, 1), [(1, 0, 100)]), ("VEND-2", "cancelled", None, [(1, 0, 100)]), ("VEND-1", "placed", D(2026, 1, 20), [])]  # no lines: invisible
def seed(store):
    depot = insert_depot(store, "NORTH"); cat = insert_category(store, "POWER"); asset = insert_asset(store, "GEN-1", depot, cat)
    custs = {c: insert_customer(store, c, blocked=b, credit_limit_cents=lim) for c, b, lim in CUSTS}; vends = {c: insert_vendor(store, c, n) for c, n in VENDORS.items()}
    for rid, (cust, out, held, charges, payments) in enumerate(RENTALS, 1):
        store.connection.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?)", (rid, custs[cust], stamp(out), stamp(out + timedelta(days=30)), stamp(out)))
        store.connection.execute("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)", (rid, asset))
        store.connection.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 'returned', ?, ?)",
            (rid, rid, stamp(out), stamp(out + timedelta(days=2)), stamp(out + timedelta(days=2)), held, stamp(out)))
        for at, amount in charges: store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, 'rental', ?, ?)", (rid, amount, stamp(at)))
        for payer, at, kind, amount, note in payments:
            store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, ?, ?, ?, ?, ?)", (custs[payer], rid, kind, amount, note, stamp(at)))
    for payer, at, kind, amount, note in UNLINKED:
        store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, NULL, ?, ?, ?, ?)", (custs[payer], kind, amount, note, stamp(at)))
    for vendor, status, ordered, lines in POS:
        cur = store.connection.execute("INSERT INTO purchase_orders(vendor_id, status, ordered_at, created_at) VALUES (?, ?, ?, ?)", (vends[vendor], status, stamp(ordered), stamp(D(2025, 1, 1))))
        for qty, recv, unit in lines:
            store.connection.execute("INSERT INTO purchase_order_lines(po_id, category_id, description, quantity, unit_cost_cents, received_quantity) VALUES (?, ?, 'Generator', ?, ?, ?)", (cur.lastrowid, cat, qty, unit, recv))
    store.connection.commit(); return store
def payment_events(payments):
    out = []
    for payer, at, kind, amount, note in payments:
        if kind == "deposit": continue
        if kind == "refund" and note.lower().startswith("deposit refund"): out.append((at, payer, "custody", -amount))
        elif kind == "refund": out.append((at, payer, "balance", amount))
        else: out.append((at, payer, "balance", -amount))
    return out
def position(as_of):
    bal = {c: 0 for c, _, _ in CUSTS}; cus = {c: 0 for c, _, _ in CUSTS}; evts = payment_events(UNLINKED)
    for cust, checkout, held, charges, payments in RENTALS:
        if held > 0: evts.append((checkout, cust, "custody", held))
        evts += [(at, cust, "balance", amount) for at, amount in charges] + payment_events(payments)
    for at, cust, kind, cents in evts:
        if at <= as_of: (bal if kind == "balance" else cus)[cust] += cents
    return bal, cus
def figures(bal, cus):
    rec = sum(max(v, 0) for v in bal.values()); credit = sum(max(-v, 0) for v in bal.values())
    held = sum(max(v, 0) for v in cus.values()); over = sum(max(-v, 0) for v in cus.values())
    return {"receivables_cents": rec, "customer_credit_cents": credit, "net_receivables_cents": rec - credit, "deposit_custody_held_cents": held,
        "deposit_over_refunded_cents": over, "net_deposit_custody_cents": held - over, "current_assets_cents": rec + over, "current_liabilities_cents": credit + held, "net_working_capital_cents": rec + over - credit - held}
def obligations(as_of):
    received = unreceived = 0; counts = {"open": 0, "received": 0, "draft": 0, "cancelled": 0, "undated": 0}; by = {}
    for idx, (vendor, status, ordered, lines) in enumerate(POS):
        if not lines: continue
        if status in ("draft", "cancelled"): counts[status] += 1; continue
        if ordered is None: counts["undated"] += 1; continue
        if ordered > as_of: continue  # future orders invisible; draft/cancelled/undated counted above
        counts["received" if status == "received" else "open"] += 1
        entry = by.setdefault(vendor, {"vendor_code": vendor, "vendor_name": VENDORS[vendor], "received_cents": 0, "unreceived_cents": 0, "orders": set()})
        for qty, recv, unit in lines:
            received += recv * unit; unreceived += (qty - recv) * unit
            entry["received_cents"] += recv * unit; entry["unreceived_cents"] += (qty - recv) * unit
        entry["orders"].add(idx)
    vendors = [{"vendor_code": e["vendor_code"], "vendor_name": e["vendor_name"], "received_cents": e["received_cents"], "unreceived_cents": e["unreceived_cents"],
        "total_cents": e["received_cents"] + e["unreceived_cents"], "order_count": len(e["orders"])} for e in by.values()]
    vendors.sort(key=lambda e: (-e["total_cents"], e["vendor_code"]))
    return {"received_cents": received, "unreceived_commitments_cents": unreceived, "total_cents": received + unreceived, "open_order_count": counts["open"],
        "received_order_count": counts["received"], "draft_order_count": counts["draft"], "cancelled_order_count": counts["cancelled"], "undated_order_count": counts["undated"], "by_vendor": vendors}
def band(assets, liabilities):
    if liabilities == 0: return "strong" if assets else "unrated"
    r = Fraction(assets, liabilities)
    return "strong" if r >= Fraction(3, 2) else "adequate" if r >= 1 else "tight" if r >= Fraction(3, 4) else "strained"
def model(as_of, trailing=365, months=12, limit=None):
    bal, cus = position(as_of); fig = figures(bal, cus); oblig = obligations(as_of); start = as_of - timedelta(days=trailing)
    trail = [(at, amount) for _, _, _, charges, _ in RENTALS for at, amount in charges if start < at <= as_of]
    gross = sum(max(a, 0) for _, a in trail); credits = sum(max(-a, 0) for _, a in trail); net = gross - credits
    rows = [{"customer_code": c, "customer_name": f"Customer {c}", "blocked": bool(b), "credit_limit_cents": lim, "balance_cents": bal[c],
        "receivable_cents": max(bal[c], 0), "customer_credit_cents": max(-bal[c], 0), "deposit_custody_cents": cus[c],
        "custody_held_cents": max(cus[c], 0), "over_refunded_cents": max(-cus[c], 0), "net_position_cents": bal[c] - cus[c],
        "receivable_share_percent": pct(max(bal[c], 0), fig["receivables_cents"])} for c, b, lim in CUSTS]
    rows.sort(key=lambda e: (-e["receivable_cents"], e["customer_code"]))
    for rank, entry in enumerate(rows, 1): entry["rank"] = rank
    top1 = sum(e["receivable_cents"] for e in rows[:1]); top5 = sum(e["receivable_cents"] for e in rows[:5]); ends = []; year, month = as_of.year, as_of.month
    while len(ends) < months:
        end = datetime(year, month, calendar.monthrange(year, month)[1], 23, 59, 59, tzinfo=UTC)
        if end <= as_of: ends.append(end)
        month -= 1
        if month == 0: month, year = 12, year - 1
    points = list(reversed(ends))
    if not points or points[-1] != as_of: points.append(as_of)
    trend = []; previous = None
    for point in points:
        pf = figures(*position(point)); nwc = pf["net_working_capital_cents"]
        trend.append({"as_of": stamp(point), "receivables_cents": pf["receivables_cents"], "customer_credit_cents": pf["customer_credit_cents"],
            "deposit_custody_held_cents": pf["deposit_custody_held_cents"], "current_assets_cents": pf["current_assets_cents"], "current_liabilities_cents": pf["current_liabilities_cents"],
            "net_working_capital_cents": nwc, "change_cents": None if previous is None else nwc - previous, "current_ratio": ratio(pf["current_assets_cents"], pf["current_liabilities_cents"])}); previous = nwc
    totals = {**fig, "customer_count": len(CUSTS), "owing_customer_count": sum(e["balance_cents"] > 0 for e in rows),
        "credit_customer_count": sum(e["balance_cents"] < 0 for e in rows), "custody_customer_count": sum(e["deposit_custody_cents"] > 0 for e in rows),
        "current_ratio": ratio(fig["current_assets_cents"], fig["current_liabilities_cents"]), "band": band(fig["current_assets_cents"], fig["current_liabilities_cents"]),
        "custody_coverage_ratio": ratio(fig["receivables_cents"], fig["deposit_custody_held_cents"]), "top1_receivable_cents": top1,
        "top1_share_percent": pct(top1, fig["receivables_cents"]), "top5_receivable_cents": top5, "top5_share_percent": pct(top5, fig["receivables_cents"]),
        "trailing_billed_gross_cents": gross, "trailing_billed_credits_cents": credits, "trailing_billed_net_cents": net, "trailing_charge_count": len(trail),
        "days_sales_outstanding": None if net <= 0 else two(Fraction(fig["receivables_cents"] * trailing, net)),
        "receivables_percent_of_trailing_billed": pct(fig["receivables_cents"], net), "net_working_capital_percent_of_trailing_billed": pct(fig["net_working_capital_cents"], net),
        "working_capital_after_received_payables_cents": fig["net_working_capital_cents"] - oblig["received_cents"], "working_capital_after_all_commitments_cents": fig["net_working_capital_cents"] - oblig["total_cents"],
        "current_ratio_after_received_payables": ratio(fig["current_assets_cents"], fig["current_liabilities_cents"] + oblig["received_cents"])}
    return {"as_of": stamp(as_of), "trailing_days": trailing, "trailing_starts_at": stamp(start), "totals": totals, "purchase_obligations": oblig,
        "customers": rows if limit is None else rows[:limit], "customer_count": len(rows), "trend": trend}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227); seen = set()
    cnt = dict.fromkeys(("truncated", "dso_none", "ratio_none", "over", "credit", "custody", "future_po", "negative_nwc"), 0)
    fixed = [D(2025, 1, 1, 0), D(2025, 6, 2), D(2025, 12, 1), D(2026, 2, 12), D(2026, 4, 20), D(2026, 6, 2, 0), D(2026, 6, 16), datetime(2026, 6, 30, 23, 59, 59, tzinfo=UTC), D(2026, 7, 2)]
    cases = [(at, 365, 12, None) for at in fixed]
    for _ in range(160):
        at = D(2025, 5, 1, 0) + timedelta(seconds=rng.randrange(0, 460 * 86400)); cases.append((at, rng.choice((1, 30, 90, 365, 3650)), rng.choice((1, 3, 12, 36)), rng.choice((None, 1, 3, 1000))))
    for at, trailing, months, limit in cases:
        report = wc.working_capital_report(store, as_of=stamp(at), trailing_days=trailing, months=months, limit=limit)
        assert report == model(at, trailing, months, limit); totals = report["totals"]; seen.add(totals["band"])
        cnt["truncated"] += limit is not None and limit < len(CUSTS); cnt["dso_none"] += totals["days_sales_outstanding"] is None
        cnt["ratio_none"] += totals["current_ratio"] is None; cnt["over"] += totals["deposit_over_refunded_cents"] > 0
        cnt["credit"] += totals["customer_credit_cents"] > 0; cnt["custody"] += totals["deposit_custody_held_cents"] > 0
        cnt["future_po"] += at < D(2026, 8, 1); cnt["negative_nwc"] += totals["net_working_capital_cents"] < 0
    assert audit_count(store) == before and seen == {"unrated", "strained", "tight", "adequate", "strong"}
    assert all(value >= 3 for value in cnt.values()), cnt
def test_boundaries_validation_rows_single(store: Store, tmp_path: Any) -> None:
    empty = wc.working_capital_report(store, as_of="2026-07-01T00:00:00Z")
    assert empty["customers"] == [] and empty["customer_count"] == 0 and empty["purchase_obligations"]["by_vendor"] == []
    assert empty["totals"]["band"] == "unrated" and empty["totals"]["current_ratio"] is None and empty["totals"]["days_sales_outstanding"] is None and len(empty["trend"]) == 13
    assert wc.working_capital_rows(empty) == [{"component": name, "side": side, "amount_cents": 0, "signed_cents": 0} for name, side in
        (("receivables", "asset"), ("deposit_over_refunded", "asset"), ("customer_credit", "liability"), ("deposit_custody_held", "liability"),
         ("net_working_capital", "total"), ("purchase_received_memo", "memo"), ("purchase_unreceived_memo", "memo"))]
    tie = Store.open(tmp_path / "tie.db"); depot = insert_depot(tie, "NORTH"); cat = insert_category(tie, "POWER")
    asset = insert_asset(tie, "GEN-1", depot, cat); cust = insert_customer(tie, "CUST-1")  # ratio tie world below
    tie.connection.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (1, ?, '2026-01-01T09:00:00Z', '2026-01-03T09:00:00Z', 'fulfilled', '2026-01-01T09:00:00Z')", (cust,))
    tie.connection.execute("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (1, ?, 10000, 50000)", (asset,))
    tie.connection.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (1, 1, '2026-01-01T09:00:00Z', '2026-01-03T09:00:00Z', '2026-01-03T09:00:00Z', 'returned', 200, '2026-01-01T09:00:00Z')")
    tie.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (1, 'rental', 201, '2026-01-02T09:00:00Z')")
    tie.connection.commit(); tied = wc.working_capital_report(tie, as_of="2026-02-01T00:00:00Z"); tie.close()
    assert tied["totals"]["current_ratio"] == 1.01 and tied["totals"]["band"] == "adequate"  # 201/200 = 1.005 half-up
    seed(store); at = D(2026, 7, 1, 0)
    for spelling in ("2026-07-01T02:00:00+02:00", "2026-07-01t00:00:00z", " 2026-07-01T00:00:00Z ", at):
        assert wc.working_capital_report(store, as_of=spelling) == model(at)  # type: ignore[arg-type]
    for trailing, months, limit in ((1, 1, 1), (3650, 36, 1000), (365, 12, None)):
        assert wc.working_capital_report(store, as_of=stamp(at), trailing_days=trailing, months=months, limit=limit) == model(at, trailing, months, limit)
    now_report = wc.working_capital_report(store); assert now_report == model(datetime.strptime(now_report["as_of"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC))
    report = model(at); rows = wc.working_capital_rows(report)
    assert sum(r["signed_cents"] for r in rows[:4]) == rows[4]["signed_cents"] == report["totals"]["net_working_capital_cents"]
    assert [r["component"] for r in rows] == ["receivables", "deposit_over_refunded", "customer_credit", "deposit_custody_held", "net_working_capital", "purchase_received_memo", "purchase_unreceived_memo"]
    for foreign in ({}, [], {"totals": {}}, {"totals": report["totals"]}, {"purchase_obligations": report["purchase_obligations"]}):
        with raises_code(ValidationError, "bad_report"): wc.working_capital_rows(foreign)  # type: ignore[arg-type]
    for kwargs, code in (({"as_of": "junk", "trailing_days": 0}, "bad_time"), ({"trailing_days": 0, "months": 0}, "bad_int"), ({"months": 0, "limit": 0}, "bad_int")):
        with raises_code(ValidationError, code): wc.working_capital_report(store, **{"as_of": stamp(at), **kwargs})  # type: ignore[arg-type]
    for field in ("trailing_days", "months", "limit"):
        for bad in (0, -1, 3651, True, 1.5, "30", 10**5000):
            with raises_code(ValidationError, "bad_int") as caught: wc.working_capital_report(store, as_of=stamp(at), **{field: bad})  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    for bad in ("2026-07-01T00:00:00.500Z", "2026-07-01T00:00:00", "2026-07-01", "", "x" * 5000, 20260701, datetime(2026, 7, 1),
            datetime(2026, 7, 1, tzinfo=OffsetlessTz()), datetime(2026, 7, 1, tzinfo=BrokenTz()), datetime(2026, 7, 1, tzinfo=WideTz()),
            datetime(2026, 7, 1, 0, 0, 0, 500000, tzinfo=UTC)):
        with raises_code(ValidationError, "bad_time") as caught: wc.working_capital_report(store, as_of=bad)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys); store = Store.open(db)
    asset = store.fetch_one("SELECT id FROM assets WHERE code = 'DRILL-1'")["id"]; cust = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")["id"]; cat = store.fetch_one("SELECT id FROM categories WHERE code = 'TOOLS'")["id"]
    store.connection.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (1, ?, '2026-02-10T09:00:00Z', '2026-02-12T09:00:00Z', 'fulfilled', '2026-02-01T09:00:00Z')", (cust,))
    store.connection.execute("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (1, ?, 2500, 10000)", (asset,))
    store.connection.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (1, 1, '2026-02-10T09:00:00Z', '2026-02-12T09:00:00Z', '2026-02-13T09:00:00Z', 'returned', 10000, '2026-02-01T09:00:00Z')")
    store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (1, 'rental', 30001, '2026-02-10T09:00:00Z'), (1, 'damage', -5000, '2026-02-13T09:00:00Z')")
    store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, 1, 'payment', 20000, '', '2026-02-14T09:00:00Z'), (?, 1, 'refund', 4000, 'deposit refund', '2026-02-14T09:00:00Z')", (cust, cust))
    vendor = insert_vendor(store, "VEND-1", "Vendor One"); store.connection.execute("INSERT INTO purchase_orders(id, vendor_id, status, ordered_at, created_at) VALUES (1, ?, 'placed', '2026-02-01T09:00:00Z', '2026-02-01T09:00:00Z')", (vendor,))
    store.connection.execute("INSERT INTO purchase_order_lines(po_id, category_id, description, quantity, unit_cost_cents, received_quantity) VALUES (1, ?, 'Drill', 4, 2500, 1)", (cat,))
    store.connection.commit(); expected = wc.working_capital_report(store, as_of="2026-03-01T00:00:00Z", trailing_days=90, months=3, limit=1); store.close()
    code, doc = run_cli_json(db, capsys, "report", "working-capital", "--at", "2026-03-01T00:00:00Z", "--trailing-days", "90", "--months", "3", "--limit", "1")
    assert code == 0 and doc == expected and doc["totals"]["receivables_cents"] == 5001
    code, rows = run_cli_json(db, capsys, "report", "working-capital-rows", "--at", "2026-03-01T02:00:00+02:00")
    assert code == 0 and rows[4]["component"] == "net_working_capital" and rows[5]["signed_cents"] == -2500
    for extra in (("--limit", "0"), ("--months", "37"), ("--trailing-days", "0")):
        code, doc = run_cli_json(db, capsys, "report", "working-capital", "--at", "2026-03-01T00:00:00Z", *extra)
        assert code == 2 and doc["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "working-capital", "--at", "junk")
    assert caught.value.code == 2
