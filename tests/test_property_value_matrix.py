"""Property value matrix: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import OffsetlessTz, audit_count, insert_customer, raises_code, run_cli_json, seed_cli
from kitward import customer_value_matrix as vm
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc; YEAR = timedelta(days=365)
def D(y, m, d, h=9): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rc(fr):
    mag = abs(fr); return (-1 if fr < 0 else 1) * ((2 * mag.numerator + mag.denominator) // (2 * mag.denominator))
def present(fr): return rc(fr * 100) / 100 if fr is not None else None
def pct(part, total): return present(Fraction(part * 100, total)) if total > 0 else None
# code, registered, blocked
CUSTOMERS = [("ALPHA-1", D(2024, 1, 5), 0), ("BRAVO-1", D(2024, 1, 20), 1), ("CHARLIE-1", D(2024, 2, 1), 0),
    ("DELTA-1", D(2025, 6, 1), 0), ("ECHO-1", D(2026, 6, 1), 0), ("FOXTROT-1", D(2027, 1, 1), 0),
    ("GOLF-1", D(2024, 3, 1), 0), ("hotel-1", D(2024, 3, 15), 0), ("INDIA-1", D(2024, 3, 20), 0),
    ("JULIET-1", D(2026, 6, 25), 0), ("KILO-1", D(2024, 4, 1), 0), ("LIMA-1", D(2024, 5, 1), 0)]
# customer index, checkout, returned or None, charges (kind, cents, at)
RENTALS = [(0, D(2024, 2, 1), D(2024, 2, 3), [("rental", 40000, D(2024, 2, 1)),
        ("damage", 5001, D(2025, 8, 1)), ("rental", 60000, D(2026, 2, 1)),
        ("other", -1, D(2026, 2, 2)), ("rental", 999999, D(2027, 6, 1))]),
    (0, D(2026, 6, 1), None, [("rental", 7000, D(2026, 6, 1))]),
    (1, D(2024, 2, 10), D(2024, 2, 12), [("rental", 80000, D(2024, 9, 1)),
        ("late", 2000, D(2025, 9, 1)), ("rental", 10000, D(2026, 3, 1))]),
    (2, D(2024, 3, 1), D(2024, 3, 3), [("rental", 222, D(2024, 7, 1, 0)),
        ("rental", 15000, D(2024, 10, 1)), ("rental", 111, D(2025, 7, 1, 0)),
        ("rental", 16000, D(2026, 1, 15)), ("other", -1000, D(2026, 1, 16)),
        ("cleaning", 333, D(2026, 1, 17))]),
    (3, D(2025, 6, 10), D(2025, 6, 12), [("rental", 30000, D(2025, 6, 10))]),
    (3, D(2026, 6, 10), D(2026, 6, 12), [("rental", 33000, D(2026, 6, 10))]),
    (4, D(2026, 6, 5), D(2026, 6, 7), [("rental", 25000, D(2026, 6, 5)), ("damage", 999, D(2026, 6, 6))]),
    (5, D(2027, 2, 1), D(2027, 2, 3), [("rental", 7777, D(2027, 2, 1))]),
    (7, D(2024, 4, 1), D(2024, 4, 3), [("rental", 2000, D(2024, 4, 1)), ("rental", 3000, D(2026, 4, 1))]),
    (8, D(2024, 4, 10), D(2024, 4, 12), [("rental", 10**12, D(2024, 4, 10)), ("rental", 50000, D(2026, 5, 1))]),
    (9, D(2026, 6, 27), None, [("rental", 9000, D(2026, 6, 27))]),
    (10, D(2024, 5, 1), D(2024, 5, 3), [("rental", 1000, D(2024, 5, 1)), ("other", -6000, D(2026, 5, 1))]),
    (11, D(2024, 6, 1), D(2024, 6, 3), [("rental", 25000, D(2025, 1, 1))])]
# customer index, kind, cents, note, at
PAYMENTS = [(0, "deposit", 30000, "", D(2026, 1, 1)), (0, "payment", 90000, "", D(2026, 2, 15)),
    (0, "refund", 5000, "", D(2026, 2, 16)), (0, "refund", 20000, "Deposit refund", D(2026, 2, 17)),
    (1, "payment", 50000, "", D(2025, 1, 1)), (1, "writeoff", 10000, "", D(2026, 3, 2)),
    (4, "payment", 10000, "", D(2026, 6, 8)), (6, "payment", 1234, "", D(2026, 1, 1)),
    (10, "refund", 500, "deposit refunds issued", D(2026, 5, 2)), (10, "refund", 700, " deposit refund", D(2026, 5, 3))]
CELLS = {("high", "growing"): "stars", ("high", "stable"): "core", ("high", "declining"): "protect",
    ("high", "new"): "emerging_key", ("medium", "growing"): "rising", ("medium", "stable"): "steady",
    ("medium", "declining"): "slipping", ("medium", "new"): "promising", ("low", "growing"): "nurture",
    ("low", "stable"): "transactional", ("low", "declining"): "dormant", ("low", "new"): "trial"}
def hire(store, cid, out, back, charges):
    cur = store.connection.execute("INSERT INTO reservations(customer_id, starts_at, ends_at, "
        "status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
        (cid, stamp(out), stamp(back or out + timedelta(days=7)), stamp(out)))
    cur = store.connection.execute("INSERT INTO rentals(reservation_id, checked_out_at, due_at, "
        "returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
        (cur.lastrowid, stamp(out), stamp(back or out + timedelta(days=7)),
         stamp(back) if back else None, "returned" if back else "out", stamp(out)))
    for kind, amount, when in charges:
        store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, note, "
            "created_at) VALUES (?, ?, ?, '', ?)", (cur.lastrowid, kind, amount, stamp(when)))
def seed(store):
    ids = []
    for code, reg, blocked in CUSTOMERS:
        cid = insert_customer(store, code, blocked=blocked); ids.append(cid)
        store.connection.execute("UPDATE customers SET created_at = ?, contact = ? WHERE id = ?",
            (stamp(reg), f"{code.lower()}@example.test", cid))
    for cust, out, back, charges in RENTALS: hire(store, ids[cust], out, back, charges)
    for cust, kind, amount, note, when in PAYMENTS:
        store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
            "note, created_at) VALUES (?, NULL, ?, ?, ?, ?)", (ids[cust], kind, amount, note, stamp(when)))
    store.connection.commit(); return store
def model(as_of, limit=None):
    recent_start, prior_start = as_of - YEAR, as_of - 2 * YEAR; rows = []; excluded = 0
    for idx, (code, reg, blocked) in enumerate(CUSTOMERS):
        if reg > as_of: excluded += 1; continue
        mine = [(out, back, charges) for cust, out, back, charges in RENTALS if cust == idx]
        done = [out for out, back, _c in mine if out <= as_of and back is not None and back <= as_of]
        backs = [back for _o, back, _c in mine if back is not None and back <= as_of]
        seen = [(kind, amount, when) for out, _b, charges in mine if out <= as_of
                for kind, amount, when in charges if when <= as_of]
        value = sum(amount for _k, amount, _w in seen)
        recent = sum(amount for _k, amount, when in seen if recent_start < when <= as_of)
        prior = sum(amount for _k, amount, when in seen if prior_start < when <= recent_start)
        gross = sum(amount for _k, amount, _w in seen if amount > 0)
        friction = sum(amount for kind, amount, _w in seen if kind in ("late", "damage", "cleaning"))
        cash = writeoffs = 0
        for cust, kind, amount, note, when in PAYMENTS:
            if cust != idx or when > as_of: continue
            if kind == "payment": cash += amount
            elif kind == "refund" and not note.lower().startswith("deposit refund"): cash -= amount
            elif kind == "writeoff": writeoffs += amount
        rows.append({"customer_code": code, "name": f"Customer {code}", "contact": f"{code.lower()}@example.test",
            "blocked": bool(blocked), "completed_rentals": len(done),
            "first_completed_checkout_at": stamp(min(done)) if done else None,
            "last_returned_at": stamp(max(backs)) if backs else None, "value_cents": value,
            "recent_cents": recent, "prior_cents": prior, "gross_cents": gross,
            "credits_cents": -sum(amount for _k, amount, _w in seen if amount < 0),
            "friction_cents": friction, "friction_percent": pct(friction, gross),
            "cash_collected_cents": cash, "writeoff_cents": writeoffs,
            "balance_cents": value - cash - writeoffs, "_first": min(done) if done else None})
    rated_total = sum(r["value_cents"] for r in rows if r["completed_rentals"] > 0)
    for row in rows:
        if row["completed_rentals"] > 0:
            share = Fraction(row["value_cents"], rated_total) if rated_total > 0 else None
            band = "low" if share is None else "high" if share >= Fraction(1, 10) else \
                "medium" if share >= Fraction(1, 50) else "low"
            if row["_first"] > recent_start: trend = "new"
            elif row["prior_cents"] > 0:
                growth = Fraction(row["recent_cents"] - row["prior_cents"], row["prior_cents"])
                trend = "growing" if growth >= Fraction(1, 10) else \
                    "declining" if growth <= Fraction(-1, 10) else "stable"
            else: trend = "growing" if row["recent_cents"] > 0 else "declining"
            row.update(rated=True, value_band=band, trend=trend, cell=CELLS[(band, trend)],
                value_share_percent=pct(row["value_cents"], rated_total),
                growth_percent=present(Fraction((row["recent_cents"] - row["prior_cents"]) * 100,
                    row["prior_cents"])) if row["prior_cents"] > 0 else None,
                tenure_days=int((as_of - row["_first"]).total_seconds()) // 86400,
                average_rental_cents=present(Fraction(row["value_cents"], row["completed_rentals"])))
        else:
            row.update(rated=False, value_band=None, trend=None, cell=None, value_share_percent=None,
                growth_percent=None, tenure_days=None, average_rental_cents=None)
        del row["_first"]
    rows.sort(key=lambda r: (not r["rated"], -r["value_cents"], r["customer_code"]))
    rank = 0
    for row in rows:
        rank += row["rated"]; row["rank"] = rank if row["rated"] else None
    rated = [r for r in rows if r["rated"]]; cells = []
    for band in ("high", "medium", "low"):
        for trend in ("growing", "stable", "declining", "new"):
            members = [r for r in rated if r["value_band"] == band and r["trend"] == trend]
            value = sum(r["value_cents"] for r in members)
            cells.append({"value_band": band, "trend": trend, "cell": CELLS[(band, trend)],
                "customer_count": len(members), "customer_share_percent": pct(len(members), len(rated)),
                "value_cents": value, "value_share_percent": pct(value, rated_total),
                "recent_cents": sum(r["recent_cents"] for r in members), "prior_cents": sum(r["prior_cents"] for r in members),
                "completed_rentals": sum(r["completed_rentals"] for r in members),
                "balance_cents": sum(r["balance_cents"] for r in members),
                "friction_cents": sum(r["friction_cents"] for r in members), "blocked_count": sum(r["blocked"] for r in members),
                "average_value_cents": present(Fraction(value, len(members))) if members else None,
                "customer_codes": [r["customer_code"] for r in members]})
    by_cell = {c["cell"]: c for c in cells}
    totals = {"customer_count": len(rows), "rated_customer_count": len(rated),
        "unrated_customer_count": len(rows) - len(rated), "excluded_registered_after_count": excluded,
        "completed_rentals": sum(r["completed_rentals"] for r in rows),
        "rated_value_cents": rated_total, "value_cents": sum(r["value_cents"] for r in rows),
        "recent_cents": sum(r["recent_cents"] for r in rated), "prior_cents": sum(r["prior_cents"] for r in rated),
        "balance_cents": sum(r["balance_cents"] for r in rated),
        "friction_cents": sum(r["friction_cents"] for r in rated),
        "stars_value_cents": by_cell["stars"]["value_cents"], "protect_value_cents": by_cell["protect"]["value_cents"],
        "declining_value_cents": sum(c["value_cents"] for c in cells if c["trend"] == "declining"),
        "cell_counts": {c["cell"]: c["customer_count"] for c in cells}}
    return {"as_of": stamp(as_of), "recent_window": {"starts_after": stamp(recent_start), "ends_at": stamp(as_of)},
        "prior_window": {"starts_after": stamp(prior_start), "ends_at": stamp(recent_start)},
        "thresholds": {"high_value_cents": -(-rated_total // 10) if rated_total > 0 else None,
            "medium_value_cents": -(-rated_total // 50) if rated_total > 0 else None},
        "customers": rows[:limit] if limit is not None else rows, "cells": cells,
        "matrix": {band: [c for c in cells if c["value_band"] == band] for band in ("high", "medium", "low")},
        "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227)
    seen = dict.fromkeys(("truncated", "excluded", "unrated", "negative", "growth_none",
        "blocked", "empty"), 0)
    band_seen = dict.fromkeys(("high", "medium", "low"), 0)
    trend_seen = dict.fromkeys(("growing", "stable", "declining", "new"), 0); cells_seen = set()
    fixed = [D(2023, 12, 1), D(2024, 2, 3), D(2025, 7, 1, 0), D(2026, 7, 1, 0), D(2027, 7, 1)]
    cases = [(at, lim) for at in fixed for lim in (None, 1, 1000)]
    for _ in range(160):
        at = D(2024, 1, 1) + timedelta(days=rng.randrange(0, 1400), hours=rng.randrange(0, 24))
        cases.append((at, rng.choice((None, 1, 3, 1000))))
    for at, limit in cases:
        expected = model(at, limit); got = vm.value_matrix_report(store, as_of=stamp(at), limit=limit)
        assert got == expected
        full = model(at); totals = full["totals"]
        seen["truncated"] += limit is not None and len(got["customers"]) < len(full["customers"])
        seen["excluded"] += totals["excluded_registered_after_count"] > 0
        seen["unrated"] += totals["unrated_customer_count"] > 0
        seen["negative"] += any(r["value_cents"] < 0 for r in full["customers"])
        seen["growth_none"] += any(r["growth_percent"] is None and r["rated"] for r in full["customers"])
        seen["blocked"] += any(c["blocked_count"] for c in full["cells"]); seen["empty"] += totals["customer_count"] == 0
        for row in full["customers"]:
            if row["rated"]:
                band_seen[row["value_band"]] += 1; trend_seen[row["trend"]] += 1; cells_seen.add(row["cell"])
    assert audit_count(store) == before; assert all(seen[k] >= 3 for k in seen), seen
    assert all(band_seen[k] >= 3 for k in band_seen), band_seen
    assert all(trend_seen[k] >= 3 for k in trend_seen), trend_seen; assert len(cells_seen) >= 8, cells_seen
def test_boundaries_validation_rows_single(store: Store, tmp_path: Any) -> None:
    empty = vm.value_matrix_report(store, as_of="2026-07-01T00:00:00Z")
    assert empty["customers"] == [] and len(empty["cells"]) == 12
    assert empty["totals"]["rated_value_cents"] == 0 and empty["thresholds"]["high_value_cents"] is None
    assert vm.value_matrix_rows(empty) == []; credit = Store.open(str(tmp_path / "credit.db")); cid = insert_customer(credit, "CREDIT-1")
    credit.connection.execute("UPDATE customers SET created_at = '2024-01-01T09:00:00Z' WHERE id = ?", (cid,))
    hire(credit, cid, D(2024, 2, 1), D(2024, 2, 3),
         [("rental", 1000, D(2026, 1, 15)), ("other", -6000, D(2026, 1, 15))])
    credit.connection.commit()
    report = vm.value_matrix_report(credit, as_of="2026-07-01T00:00:00Z"); credit.close(); row = report["customers"][0]
    assert row["value_cents"] == -5000 and row["value_band"] == "low"
    assert row["value_share_percent"] is None and report["thresholds"]["medium_value_cents"] is None
    seed(store); at = D(2026, 7, 1, 0)
    assert vm.value_matrix_report(store, as_of="2026-07-01T02:00:00+02:00") == model(at)
    assert vm.value_matrix_report(store, as_of="2026-07-01t00:00:00z") == model(at)
    assert vm.value_matrix_report(store, as_of=at) == model(at)
    single = vm.customer_value_cell(store, " ALPHA-1 ", as_of=stamp(at))
    assert single == {"as_of": stamp(at), **next(r for r in model(at)["customers"] if r["customer_code"] == "ALPHA-1")}
    unrated = vm.customer_value_cell(store, "JULIET-1", as_of=stamp(at))
    assert unrated["rated"] is False and unrated["cell"] is None and unrated["rank"] is None
    keys = ("rank", "customer_code", "name", "blocked", "value_band", "trend", "cell", "value_cents",
        "value_share_percent", "recent_cents", "prior_cents", "growth_percent", "completed_rentals",
        "balance_cents", "friction_cents", "friction_percent")
    rows = vm.value_matrix_rows(vm.value_matrix_report(store, as_of=stamp(at)))
    assert rows == [{key: r[key] for key in keys} for r in model(at)["customers"]]
    for foreign in ({}, {"customers": "x"}, [], {"customers": [{"customer_code": "X"}]}):
        with raises_code(ValidationError, "bad_report"): vm.value_matrix_rows(foreign)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "customer_not_found"): vm.customer_value_cell(store, "NOPE", as_of=stamp(at))
    with raises_code(NotFoundError, "customer_not_found"): vm.customer_value_cell(store, "Hotel-1", as_of=stamp(at))
    with raises_code(ValidationError, "bad_time"): vm.customer_value_cell(store, "FOXTROT-1", as_of=stamp(at))
    # precedence: limit before as_of; code shape before as_of; as_of before existence
    with raises_code(ValidationError, "bad_int"): vm.value_matrix_report(store, as_of="junk", limit=0)
    with raises_code(ValidationError, "bad_code"): vm.customer_value_cell(store, "bad code!", as_of="junk")
    with raises_code(ValidationError, "bad_time"): vm.customer_value_cell(store, "NOPE", as_of="junk")
    for bad in (0, -1, 1001, True, 1.5, "3", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            vm.value_matrix_report(store, as_of=stamp(at), limit=bad)  # type: ignore[arg-type]
    assert vm.value_matrix_report(store, as_of=stamp(at), limit=1) == model(at, 1)
    assert vm.value_matrix_report(store, as_of=stamp(at), limit=1000) == model(at, 1000)
    for bad in ("2026-07-01T00:00:00.500Z", "2026-07-01T00:00:00", "2026-07-01", "", "x" * 5000,
            20260701, datetime(2026, 7, 1), datetime(2026, 7, 1, tzinfo=OffsetlessTz()),
            datetime(2026, 7, 1, 0, 0, 0, 500000, tzinfo=UTC)):
        with raises_code(ValidationError, "bad_time") as caught:
            vm.value_matrix_report(store, as_of=bad)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    assert vm.value_matrix_report(store)["totals"]["customer_count"] >= 11
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    store = Store.open(db)
    cid = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")["id"]
    hire(store, cid, D(2026, 6, 1), D(2026, 6, 3), [("rental", 12345, D(2026, 6, 1))]); store.connection.commit()
    expected = vm.value_matrix_report(store, as_of="2027-07-01T09:00:00Z"); store.close()
    code, doc = run_cli_json(db, capsys, "report", "customer-value-matrix", "--at", "2027-07-01T09:00:00Z")
    assert code == 0 and doc == expected
    assert doc["totals"]["rated_customer_count"] == 1 and doc["totals"]["rated_value_cents"] == 12345
    code, rows = run_cli_json(db, capsys, "report", "customer-value-matrix-rows", "--at",
        "2027-07-01T11:00:00+02:00", "--limit", "1")
    assert code == 0 and len(rows) == 1 and rows[0]["customer_code"] == "CUST-1"
    code, doc = run_cli_json(db, capsys, "report", "customer-value-matrix", "--limit", "0")
    assert code == 2 and doc["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "customer-value-matrix", "--at", "junk")
    assert caught.value.code == 2
