"""Property asset (rental cohort) profitability: exact model, boundaries, CLI."""

# ruff: noqa: I001, E501, E701, E702 -- packed size cap
# fmt: off
from datetime import timedelta
import pytest
from conftest import (insert_asset, insert_category, insert_customer, insert_depot, raises_code, run_cli_json,
    stamp, ymd_h as D,
)
from cli_law_helpers import assert_cli_law_tail, assert_foreign_rows_refused, bad_instants, profitability_entry, profitability_model, profitability_cases, profitability_sweep, seed_cli_rental, seed_fulfilled_rental, assert_bad_instants_refused, assert_profitability_precedence, insert_reservation_lines
from kitward import rental_profitability as rp
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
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
        reservation, rental = seed_fulfilled_rental(store, custs[cust], out, due,
            returned, [(kind, amount, out) for kind, amount in charges],
            deposit_held_cents=held, ends=max(due, out + timedelta(days=1)),
            status=status)
        assert (reservation, rental) == (rid, rid)
        insert_reservation_lines(ex, rid, [(ids[code], 10000, 50000) for code in lines])
        for kind, amount, note in payments: ex("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, ?, ?, ?, ?, ?)", (custs[cust], rid, kind, amount, note, stamp(out)))
        for code, damage in inspections: ex("INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) VALUES (?, ?, 'fail', ?, ?)", (ids[code], rid, damage, stamp(out)))
    ex("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) VALUES (?, NULL, 'payment', 424242, ?)", (custs["CUST-1"], stamp(D(2026, 2, 10))))
    ex("INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) VALUES (?, NULL, 'fail', 654321, ?)", (ids["GEN-1"], stamp(D(2026, 2, 10))))
    store.connection.commit(); return store
def entry(rid, life): return profitability_entry(rid, RENTALS[rid - 1], ASSETS, life)
def model(start, end, life=10, customer=None, depot=None, status=None, limit=None):
    return profitability_model(RENTALS, ASSETS, start, end, life, customer, depot, status, limit)
def test_seeded_sweep_exact_model(store: Store) -> None:
    seen = dict.fromkeys(("profitable", "loss_making", "break_even", "truncated", "filtered", "provisional", "unrecovered", "over_refunded", "negative_hire", "outstanding", "empty", "lineless"), 0)
    fixed = [(D(2026, 2, 1, 0), D(2026, 4, 1, 0)), (D(2026, 2, 2), D(2026, 2, 3)), (D(2025, 12, 1, 0), D(2026, 5, 1, 0)), (D(2024, 1, 1, 0), D(2024, 4, 1, 0)), (D(2026, 3, 1, 0), D(2026, 4, 1, 0))]
    cases = profitability_cases(fixed, ((10, None, None, None, None), (1, "CUST-1", None, "returned", 1), (100, None, "SOUTH", None, 1000), (5, None, None, "out", 2)), (None, None, "CUST-2", "cust-3"), (None, 1, 3, 1000), 180)
    seen = profitability_sweep(store, seed, model, cases, seen)
    assert all(seen[k] >= 3 for k in seen), seen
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
    assert_foreign_rows_refused(rp.profitability_rows, {}, {"rentals": "x"}, {"rentals": [{"rental_id": 1}]}, [])
    with raises_code(NotFoundError, "rental_not_found"): rp.rental_profitability(store, 999)
    for field, code in (("customer_code", "customer_not_found"), ("depot_code", "depot_not_found")):
        with raises_code(NotFoundError, code): rp.rental_profitability_report(store, stamp(start), stamp(end), **{field: "NOPE"})  # type: ignore[arg-type]
    assert_profitability_precedence(store, start, end, "gone", "NOPE")
    for field in ("life_years", "limit", "rental_id"):
        for bad in (0, -1, 101 if field == "life_years" else 1001 if field == "limit" else 2**63, True, 1.5, "3", None, 10**5000):
            if field == "limit" and bad is None: continue
            with raises_code(ValidationError, "bad_int"):
                rp.rental_profitability(store, bad) if field == "rental_id" else rp.rental_profitability_report(store, stamp(start), stamp(end), **{field: bad})  # type: ignore[arg-type]
    assert rp.rental_profitability_report(store, stamp(start), stamp(end), life_years=100, limit=1000, status="out") == model(start, end, 100, status="out", limit=1000)
    assert rp.rental_profitability_report(store, stamp(start), stamp(start + timedelta(days=3660))) == model(start, start + timedelta(days=3660))
    with raises_code(ValidationError, "bad_window"): rp.rental_profitability_report(store, stamp(start), stamp(start + timedelta(days=3660, seconds=1)))
    assert_bad_instants_refused(lambda s, e: rp.rental_profitability_report(store, s, e), bad_instants(start), (stamp(start), stamp(end)))
def test_cli_law(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    store, _asset, cust = seed_cli_rental(db, capsys, due="2026-02-13T09:00:00Z",
        deposit_held_cents=10000, ends="2026-02-12T09:00:00Z")
    store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, 1, 'refund', 10000, 'deposit refund', '2026-02-12T09:00:00Z')", (cust,))
    store.connection.commit(); expected = rp.rental_profitability_report(store, "2026-02-01T00:00:00Z", "2026-04-01T00:00:00Z", life_years=5); store.close()
    code, doc = run_cli_json(db, capsys, "report", "rental-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", "--life-years", "5")
    assert code == 0 and doc == expected and doc["rentals"][0]["net_revenue_cents"] == 30001
    code, rows = run_cli_json(db, capsys, "report", "rental-profitability-rows", "--from", "2026-02-01T02:00:00+02:00", "--to", "2026-04-01T00:00:00Z", "--limit", "1", "--status", "returned")
    assert code == 0 and len(rows) == 1 and rows[0]["asset_codes"] == "DRILL-1"
    assert_cli_law_tail(db, capsys,
        ("report", "rental-profitability", "--from", "2026-02-01T00:00:00Z",
         "--to", "2026-04-01T00:00:00Z"),
        not_found=((("--customer", "NOPE"), "customer_not_found"),),
        bad_int=(("--limit", "0"), ("--life-years", "0")),
        bad_choice=(("--status", "gone"),),
        window_refusals=(("report", "rental-profitability"),
                         "2026-02-01T00:00:00Z", "2026-04-01T00:00:00Z"))
