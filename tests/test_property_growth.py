"""Property customer growth: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import OffsetlessTz, audit_count, insert_customer, raises_code, run_cli_json, seed_cli
from kitward import customer_growth as cg
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(y, m, d, h=9): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def pct(fr):
    mag = abs(fr); return (-1 if fr < 0 else 1) * ((2 * mag.numerator + mag.denominator) // (2 * mag.denominator)) / 100
# code, blocked
CUSTOMERS = [("ALPHA-1", 0), ("BRAVO-1", 1), ("CHARLIE-1", 0), ("DELTA-1", 0),
    ("ECHO-1", 0), ("FOXTROT-1", 0), ("golf-1", 0), ("HOTEL-1", 0), ("INDIA-1", 0)]
# customer index, charge cents, charge at, checkout at (None = same instant)
EVENTS = [(0, 10000, D(2025, 2, 10), None), (0, 10000, D(2025, 5, 10), None),
    (0, 30001, D(2026, 3, 10), None), (0, -1, D(2026, 3, 11), D(2026, 2, 20)),
    (0, 20000, D(2026, 6, 10), None), (1, 40000, D(2025, 3, 10), None),
    (1, 5000, D(2026, 3, 10), None), (1, 5000, D(2026, 9, 10), None),
    (2, 8000, D(2026, 3, 1, 0), None), (2, 8000, D(2025, 3, 1, 0), None),
    (2, 0, D(2026, 4, 1), D(2026, 3, 15)), (3, -5000, D(2025, 6, 10), None),
    (3, 7000, D(2026, 3, 10), None), (3, -9000, D(2026, 10, 10), None),
    (4, 10**12, D(2026, 3, 10), None), (4, 10**12, D(2025, 3, 10), None),
    (5, 12345, D(2025, 12, 31), None), (5, 12345, D(2026, 12, 31), None),
    (6, 3333, D(2025, 7, 10), None), (6, 3666, D(2026, 7, 10), None),
    (7, 1, D(2025, 3, 10), None), (7, 2, D(2026, 3, 10), None),
    (8, 60000, D(2025, 3, 10), None), (8, 54000, D(2026, 3, 10), None),
    (8, 30000, D(2026, 11, 10), None), (1, 45000, D(2025, 11, 10), None),
    (3, 20000, D(2025, 11, 10), None), (6, 3000, D(2025, 11, 10), None)]
BANDS = ("surging", "growing", "steady", "shrinking", "collapsing", "new", "lost", "dormant")
def seed(store):
    ids = [insert_customer(store, code, blocked=blocked) for code, blocked in CUSTOMERS]
    for cust, amount, at, out in EVENTS:
        out = out or at
        cur = store.connection.execute("INSERT INTO reservations(customer_id, starts_at, ends_at, "
            "status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
            (ids[cust], stamp(out), stamp(out + timedelta(days=2)), stamp(out)))
        cur = store.connection.execute("INSERT INTO rentals(reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
            (cur.lastrowid, stamp(out), stamp(out + timedelta(days=2)), stamp(out + timedelta(days=2)), stamp(out)))
        store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, note, "
            "created_at) VALUES (?, 'rental', ?, '', ?)", (cur.lastrowid, amount, stamp(at)))
    store.connection.commit(); return store
def band(cur, pri):
    if pri <= 0: return "new" if cur > 0 else "dormant"
    if cur <= 0: return "lost"
    g = Fraction(cur - pri, pri)
    return ("surging" if g >= Fraction(1, 2) else "growing" if g >= Fraction(1, 10) else
        "steady" if g > Fraction(-1, 10) else "shrinking" if g > Fraction(-1, 2) else "collapsing")
def model(start, end, limit=None):
    prior_start = start - (end - start); rows = []
    sums = [[0, 0, 0, 0] for _ in CUSTOMERS]  # current, prior, hires, prior hires
    for cust, amount, at, out in EVENTS:
        out = out or at
        if start <= at < end: sums[cust][0] += amount
        elif prior_start <= at < start: sums[cust][1] += amount
        if start <= out < end: sums[cust][2] += 1
        elif prior_start <= out < start: sums[cust][3] += 1
    fleet_cur = sum(s[0] for s in sums); fleet_pri = sum(s[1] for s in sums)
    fleet_change = fleet_cur - fleet_pri
    for (code, blocked), (cur, pri, hires, prior_hires) in zip(CUSTOMERS, sums, strict=True):
        change = cur - pri
        rows.append({"customer_code": code, "name": f"Customer {code}", "blocked": bool(blocked),
            "current_cents": cur, "prior_cents": pri, "change_cents": change,
            "growth_percent": pct(Fraction(change * 10000, pri)) if pri > 0 else None,
            "contribution_percent": pct(Fraction(change * 10000, fleet_change)) if fleet_change else None,
            "current_share_percent": pct(Fraction(cur * 10000, fleet_cur)) if fleet_cur > 0 else None,
            "prior_share_percent": pct(Fraction(pri * 10000, fleet_pri)) if fleet_pri > 0 else None,
            "hires": hires, "prior_hires": prior_hires, "band": band(cur, pri)})
    rows.sort(key=lambda r: (-r["change_cents"], -r["current_cents"], r["customer_code"]))
    for rank, row in enumerate(rows, 1): row["rank"] = rank
    totals = {"customer_count": len(rows), "current_cents": fleet_cur, "prior_cents": fleet_pri,
        "change_cents": fleet_change,
        "growth_percent": pct(Fraction(fleet_change * 10000, fleet_pri)) if fleet_pri > 0 else None,
        "band_counts": {name: sum(r["band"] == name for r in rows) for name in BANDS},
        "fastest_growing": rows[0]["customer_code"] if rows else None}
    return {"starts_at": stamp(start), "ends_at": stamp(end), "prior_starts_at": stamp(prior_start),
        "customers": rows[:limit] if limit is not None else rows, "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227)
    seen = dict.fromkeys((*BANDS, "truncated", "no_contribution", "no_share", "tie"), 0)
    fixed = [(D(2026, 3, 1, 0), D(2026, 4, 1, 0)), (D(2026, 1, 1, 0), D(2027, 1, 1, 0)),
        (D(2025, 1, 1, 0), D(2025, 7, 1, 0)), (D(2026, 10, 1, 0), D(2027, 1, 1, 0)),
        (D(2024, 1, 1, 0), D(2024, 4, 1, 0))]
    cases = [(s, e, lim) for s, e in fixed for lim in (None, 1, 1000)]
    for _ in range(160):
        start = D(2024, 6, 1, 0) + timedelta(days=rng.randrange(0, 900), hours=rng.randrange(0, 24))
        cases.append((start, start + timedelta(days=rng.choice((1, 7, 28, 90, 365, 730))),
            rng.choice((None, 1, 3, 1000))))
    for start, end, limit in cases:
        got = cg.growth_report(store, stamp(start), stamp(end), limit=limit)
        assert got == model(start, end, limit)
        full = model(start, end)
        for row in full["customers"]:
            seen[row["band"]] += 1
            seen["no_contribution"] += row["contribution_percent"] is None
            seen["no_share"] += row["current_share_percent"] is None
        changes = [r["change_cents"] for r in full["customers"]]
        seen["tie"] += len(changes) != len(set(changes))
        seen["truncated"] += limit is not None and len(got["customers"]) < len(full["customers"])
    assert audit_count(store) == before
    assert all(seen[k] >= 3 for k in seen), seen
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = cg.growth_report(store, "2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z")
    assert empty["customers"] == [] and empty["totals"]["fastest_growing"] is None
    assert empty["totals"]["band_counts"] == dict.fromkeys(BANDS, 0)
    assert empty["prior_starts_at"] == "2026-01-29T00:00:00Z"
    seed(store); start, end = D(2026, 3, 1, 0), D(2026, 4, 1, 0)
    assert cg.growth_report(store, "2026-03-01T02:00:00+02:00", "2026-04-01t00:00:00z") == model(start, end)
    single = cg.customer_growth(store, " ALPHA-1 ", stamp(start), stamp(end))
    assert single == next(r for r in model(start, end)["customers"] if r["customer_code"] == "ALPHA-1")
    assert cg.growth_rows(cg.growth_report(store, stamp(start), stamp(end), limit=2)) == model(start, end, 2)["customers"]
    for foreign in ({}, {"customers": []}, {"totals": {}}, []):
        with raises_code(ValidationError, "bad_report"): cg.growth_rows(foreign)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "customer_not_found"): cg.customer_growth(store, "NOPE", stamp(start), stamp(end))
    with raises_code(NotFoundError, "customer_not_found"): cg.customer_growth(store, "alpha-1", stamp(start), stamp(end))
    # precedence: start, end, window, limit; single judges code shape first
    for args, kwargs, code in ((("junk", "junk"), {"limit": 0}, "bad_time"),
            ((stamp(start), "junk"), {"limit": 0}, "bad_time"),
            ((stamp(end), stamp(start)), {"limit": 0}, "bad_window"),
            ((stamp(start), stamp(start)), {}, "bad_window"),
            ((stamp(start), stamp(end)), {"limit": 0}, "bad_int")):
        with raises_code(ValidationError, code): cg.growth_report(store, *args, **kwargs)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_code"): cg.customer_growth(store, "not a code!", "junk", "junk")
    for bad in (0, -1, 1001, True, 1.5, "3", 10**5000):
        with raises_code(ValidationError, "bad_int"): cg.growth_report(store, stamp(start), stamp(end), limit=bad)  # type: ignore[arg-type]
    assert cg.growth_report(store, stamp(start), stamp(start + timedelta(days=3660)), limit=1000) == \
        model(start, start + timedelta(days=3660), 1000)
    with raises_code(ValidationError, "bad_window"):
        cg.growth_report(store, stamp(start), stamp(start + timedelta(days=3660, seconds=1)))
    for bad in ("2026-03-01T00:00:00.500Z", "2026-03-01T00:00:00", "2026-03-01", "", "x" * 5000, 20260301,
            datetime(2026, 3, 1), datetime(2026, 3, 1, tzinfo=OffsetlessTz()),
            datetime(2026, 3, 1, 0, 0, 0, 500000, tzinfo=UTC)):
        for args in ((bad, stamp(end)), (stamp(start), bad)):
            with raises_code(ValidationError, "bad_time") as caught: cg.growth_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    store = Store.open(db)
    cid = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")["id"]
    for at, until, amount in (("2026-02-10T09:00:00Z", "2026-02-12T09:00:00Z", 10000),
            ("2026-03-10T09:00:00Z", "2026-03-12T09:00:00Z", 15000)):
        cur = store.connection.execute("INSERT INTO reservations(customer_id, starts_at, ends_at, "
            "status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
            (cid, at, until, at))
        cur = store.connection.execute("INSERT INTO rentals(reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
            (cur.lastrowid, at, at, at, at))
        store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, note, "
            "created_at) VALUES (?, 'rental', ?, '', ?)", (cur.lastrowid, amount, at))
    store.connection.commit()
    expected = cg.growth_report(store, "2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"); store.close()
    code, doc = run_cli_json(db, capsys, "report", "customer-growth",
        "--from", "2026-03-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z")
    assert code == 0 and doc == expected
    assert doc["customers"][0]["band"] == "surging" and doc["customers"][0]["growth_percent"] == 50.0
    code, rows = run_cli_json(db, capsys, "report", "customer-growth-rows",
        "--from", "2026-03-01T02:00:00+02:00", "--to", "2026-04-01T00:00:00Z", "--limit", "1")
    assert code == 0 and len(rows) == 1 and rows[0]["customer_code"] == "CUST-1"
    code, doc = run_cli_json(db, capsys, "report", "customer-growth",
        "--from", "2026-04-01T00:00:00Z", "--to", "2026-03-01T00:00:00Z")
    assert code == 2 and doc["error"] == "bad_window"
    code, doc = run_cli_json(db, capsys, "report", "customer-growth",
        "--from", "2026-03-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", "--limit", "0")
    assert code == 2 and doc["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "customer-growth", "--from", "junk", "--to", "2026-04-01T00:00:00Z")
    assert caught.value.code == 2
