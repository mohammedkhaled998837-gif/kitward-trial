"""Property rental profitability: exact model sweep, boundaries, CLI law."""

# ruff: noqa: I001, E501, E701, E702 -- packed size cap
# fmt: off
from datetime import timedelta
import pytest
from conftest import (insert_asset, insert_category, insert_customer, insert_depot, raises_code, run_cli_json,
    ymd_h as D, stamp_or_none as stamp,
)
from cli_law_helpers import assert_cli_law_tail, assert_foreign_rows_refused, bad_instants, profitability_entry, profitability_model, profitability_cases, profitability_sweep, profitability_totals, seed_cli_rental, seed_fulfilled_rental, assert_bad_instants_refused, assert_profitability_precedence, insert_reservation_lines
from kitward import rental_profitability as rp
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
# code, depot, category, replacement
ASSETS = [("GEN-1", "NORTH", "POWER", 3650001), ("DRILL-1", "NORTH", "HAND", 730001), ("SAW-1", "SOUTH", "HAND", 0),
    ("PUMP-1", "EAST", "POWER", 333333), ("MIX-1", "SOUTH", "POWER", 1)]
BY_CODE = {code: (depot, cat, repl) for code, depot, cat, repl in ASSETS}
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
        reservation, rental = seed_fulfilled_rental(store, custs[cust], out, due,
            back, [(kind, amount, out) for kind, amount in charges],
            deposit_held_cents=held, ends=out + timedelta(days=30), status=status)
        assert (reservation, rental) == (rid, rid)
        insert_reservation_lines(store.connection.execute, rid, [(ids[code], 10000, 50000) for code in lines])
        for kind, amount, note in payments:
            payer = custs["BETA" if note == "other-payer" else cust]
            store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, ?, ?, ?, ?, ?)", (payer, rid, kind, amount, note, stamp(out)))
        for damage in insp: store.connection.execute("INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) VALUES (?, ?, 'fail', ?, ?)",
            (ids[lines[0] if lines else "GEN-1"], rid, damage, stamp(out)))
    for kind, amount, note in (("payment", 999999, ""), ("writeoff", 8888, ""), ("refund", 7777, "deposit refund")):  # unlinked: never attributed
        store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, NULL, ?, ?, ?, ?)", (custs["ALPHA"], kind, amount, note, stamp(D(2026, 2, 15))))
    store.connection.commit(); return store
def entry(rid, life): return profitability_entry(rid, RENTALS[rid - 1], BY_CODE, life)
def totals(entries): return profitability_totals(entries)
def model(start, end, life=10, cust=None, depot=None, status=None, limit=None):
    return profitability_model(RENTALS, BY_CODE, start, end, life, cust, depot, status, limit)
def test_seeded_sweep_exact_model(store: Store) -> None:
    seen = dict.fromkeys(("profitable", "break_even", "loss_making", "provisional", "writeoff", "unrecovered", "outstanding", "over_refunded", "negative", "line_less", "truncated", "filtered", "empty"), 0)
    fixed = [(D(2026, 2, 1, 0), D(2026, 4, 1, 0)), (D(2025, 12, 1, 0), D(2026, 5, 1, 0)), (D(2026, 2, 1, 0), D(2026, 2, 2, 0)), (D(2024, 1, 1, 0), D(2024, 4, 1, 0))]
    cases = profitability_cases(fixed, ((10, None, None, None, None), (1, "ALPHA", None, None, 1), (100, None, "SOUTH", "out", 1000), (5, "QUIET", "WEST", None, None)), (None, None, "BETA", "cust-3"), (None, 1, 2, 1000), 200)
    seen = profitability_sweep(store, seed, model, cases, seen)
    assert all(seen[k] >= 3 for k in seen), seen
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
    assert_foreign_rows_refused(rp.profitability_rows, {}, {"rentals": "x"}, {"rentals": [{"rental_id": 1}]}, [], {"rentals": ({"rental_id": 1, "profit_cents": 2},)})
    with raises_code(NotFoundError, "rental_not_found"): rp.rental_profitability(store, 999)
    for code, kwargs in (("customer_not_found", {"customer_code": "alpha"}), ("depot_not_found", {"depot_code": "north"})):
        with raises_code(NotFoundError, code): rp.rental_profitability_report(store, stamp(start), stamp(end), **kwargs)
    assert_profitability_precedence(store, start, end, "x")
    with raises_code(NotFoundError, "customer_not_found"): rp.rental_profitability_report(store, stamp(start), stamp(end), customer_code="NOPE", depot_code="NOPE")
    for field in ("life_years", "limit"):
        for bad in (0, -1, 101 if field == "life_years" else 1001, True, 1.5, "3", None, 10**5000):
            if field == "limit" and bad is None: continue
            with raises_code(ValidationError, "bad_int"): rp.rental_profitability_report(store, stamp(start), stamp(end), **{field: bad})  # type: ignore[arg-type]
    for bad_id in (0, -1, True, 1.5, "1", None, 10**5000):
        with raises_code(ValidationError, "bad_int"): rp.rental_profitability(store, bad_id, life_years=0)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"): rp.rental_profitability(store, 1, life_years=101)
    for bad_status in ("cancelled", " out", "", "x" * 5000, 7, ["out"]):
        with raises_code(ValidationError, "bad_choice", short=True): rp.rental_profitability_report(store, stamp(start), stamp(end), status=bad_status)  # type: ignore[arg-type]
    assert rp.rental_profitability_report(store, stamp(start), stamp(start + timedelta(days=3660)), life_years=100, limit=1000) == model(start, start + timedelta(days=3660), 100, limit=1000)
    with raises_code(ValidationError, "bad_window"): rp.rental_profitability_report(store, stamp(start), stamp(start + timedelta(days=3660, seconds=1)))
    assert_bad_instants_refused(lambda s, e: rp.rental_profitability_report(store, s, e), bad_instants(start), (stamp(start), stamp(end)))
def test_cli_law(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    store, asset, cust = seed_cli_rental(db, capsys, returned="2026-02-13T09:00:00Z",
        charges=(("rental", 30001, "2026-02-10T09:00:00Z"),
                 ("damage", 5000, "2026-02-13T09:00:00Z")),
        deposit_held_cents=10000)
    store.connection.execute("INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) VALUES (?, 1, 'fail', 8000, '2026-02-13T09:00:00Z')", (asset,))
    store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) VALUES (?, 1, 'payment', 20000, '', '2026-02-14T09:00:00Z'), (?, 1, 'refund', 10000, 'deposit refund', '2026-02-14T09:00:00Z')", (cust, cust))
    store.connection.commit(); expected = rp.rental_profitability_report(store, "2026-02-01T00:00:00Z", "2026-04-01T00:00:00Z", life_years=5, customer_code="CUST-1", depot_code="MAIN", status="returned"); store.close()
    code, doc = run_cli_json(db, capsys, "report", "rental-profitability", "--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", "--life-years", "5", "--customer", "CUST-1", "--depot", "MAIN", "--status", "returned")
    assert code == 0 and doc == expected and doc["rentals"][0]["unrecovered_damage_cents"] == 3000
    code, rows = run_cli_json(db, capsys, "report", "rental-profitability-rows", "--from", "2026-02-01T02:00:00+02:00", "--to", "2026-04-01T00:00:00Z", "--limit", "1")
    assert code == 0 and len(rows) == 1 and rows[0]["asset_codes"] == "DRILL-1"
    window = ("report", "rental-profitability", "--from", "2026-02-01T00:00:00Z",
              "--to", "2026-04-01T00:00:00Z")
    assert_cli_law_tail(db, capsys, window,
        not_found=((("--customer", "NOPE"), "customer_not_found"),),
        bad_int=(("--limit", "0"), ("--life-years", "0")),
        bad_choice=(("--status", "cancelled"),),
        window_refusals=(("report", "rental-profitability"),
                         "2026-02-01T00:00:00Z", "2026-04-01T00:00:00Z"))
