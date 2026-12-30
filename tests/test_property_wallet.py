"""Property customer wallet: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import OffsetlessTz, audit_count, insert_customer, raises_code, run_cli_json, seed_cli
from kitward import customer_wallet as cw
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(y, m, d, h=9): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rc(fr):
    mag = abs(fr); return (-1 if fr < 0 else 1) * ((2 * mag.numerator + mag.denominator) // (2 * mag.denominator))
# code, registered, credit limit, blocked
CUSTOMERS = [("ALPHA-1", D(2025, 1, 1), 10000, 0), ("BRAVO-1", D(2025, 2, 1), 5000, 1),
    ("CHARLIE-1", D(2025, 3, 1), 0, 0), ("DELTA-1", D(2025, 4, 1), 0, 0),
    ("ECHO-1", D(2025, 5, 1), 20000, 0), ("FOXTROT-1", D(2027, 1, 1), 0, 0),
    ("golf-1", D(2025, 6, 1), 0, 0), ("HOTEL-1", D(2025, 7, 1), 800, 0)]
# customer index, at, charges (cents, at)
RENTALS = [(0, D(2025, 6, 1), [(30001, D(2025, 6, 1)), (-1, D(2025, 6, 2))]),
    (0, D(2026, 6, 1), [(10**12, D(2026, 6, 1))]), (1, D(2025, 7, 1), [(40000, D(2025, 7, 1))]),
    (1, D(2025, 8, 1), [(5000, D(2025, 8, 1))]), (2, D(2025, 9, 1), [(10000, D(2025, 9, 1))]),
    (4, D(2025, 10, 1), [(12000, D(2025, 10, 1))]), (5, D(2027, 2, 1), [(77777, D(2027, 2, 1))]),
    (6, D(2025, 11, 1), [(6000, D(2025, 11, 1))]), (7, D(2025, 12, 1), [(1, D(2025, 12, 1))])]
# customer index, rental index or None, kind, cents, at, note
PAYMENTS = [(0, 0, "deposit", 60000, D(2025, 6, 1), ""), (0, 0, "refund", 10000, D(2025, 6, 3), "deposit refund"),
    (0, 0, "payment", 5000, D(2025, 6, 4), ""), (1, 2, "deposit", 10000, D(2025, 7, 1), ""),
    (1, 2, "refund", 15000, D(2025, 7, 2), "Deposit Refunds"), (1, 0, "refund", 7000, D(2025, 7, 3), "deposit refund x"),
    (2, 4, "payment", 25000, D(2025, 9, 2), ""), (2, 4, "deposit", 8000, D(2025, 9, 1), ""),
    (4, 5, "payment", 11000, D(2025, 10, 2), ""), (4, 5, "refund", 1000, D(2025, 10, 3), "goodwill"),
    (4, 5, "writeoff", 2000, D(2025, 10, 4), ""), (6, None, "deposit", 4000, D(2025, 11, 1), ""),
    (6, None, "refund", 6000, D(2025, 11, 2), "DEPOSIT REFUND"), (6, 7, "refund", 500, D(2025, 11, 3), " deposit refund"),
    (6, 7, "payment", 6500, D(2025, 11, 4), ""), (5, 6, "payment", 77777, D(2027, 2, 2), "")]
BANDS = ("owing_exposed", "owing_covered", "in_credit", "settled", "dormant")
def seed(store):
    ids = []
    for code, reg, limit, blocked in CUSTOMERS:
        cid = insert_customer(store, code, credit_limit_cents=limit, blocked=blocked); ids.append(cid)
        store.connection.execute("UPDATE customers SET created_at = ?, contact = ? WHERE id = ?",
            (stamp(reg), f"{code.lower()}@example.test", cid))
    rentals = []
    for cust, at, charges in RENTALS:
        cur = store.connection.execute("INSERT INTO reservations(customer_id, starts_at, ends_at, "
            "status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
            (ids[cust], stamp(at), stamp(at + timedelta(days=2)), stamp(at)))
        cur = store.connection.execute("INSERT INTO rentals(reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
            (cur.lastrowid, stamp(at), stamp(at + timedelta(days=2)), stamp(at + timedelta(days=2)), stamp(at)))
        rentals.append(int(cur.lastrowid))
        for amount, when in charges:
            store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, note, "
                "created_at) VALUES (?, 'rental', ?, '', ?)", (rentals[-1], amount, stamp(when)))
    for cust, rental, kind, amount, at, note in PAYMENTS:
        store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
            "method, note, created_at) VALUES (?, ?, ?, ?, 'card', ?, ?)",
            (ids[cust], rentals[rental] if rental is not None else None, kind, amount, note, stamp(at)))
    store.connection.commit(); return store
def model(as_of, window_days=90, limit=None):
    start = as_of - timedelta(days=window_days); rows = []; excluded = 0
    for idx, (code, reg, credit, blocked) in enumerate(CUSTOMERS):
        if reg > as_of: excluded += 1; continue
        charges = payments = refunds = writeoffs = 0; dep = {}; dep_ref = {}; last = None
        win = dict.fromkeys(("charges_cents", "payments_cents", "refunds_cents", "writeoffs_cents",
            "deposits_cents", "deposit_refunds_cents"), 0)
        for cust, _at, items in RENTALS:
            if cust != idx: continue
            for amount, when in items:
                if when > as_of: continue
                charges += amount; last = max(last, when) if last else when
                if when > start: win["charges_cents"] += amount
        for cust, rental, kind, amount, when, note in PAYMENTS:
            if cust != idx or when > as_of: continue
            last = max(last, when) if last else when; inside = when > start
            if kind == "deposit":
                dep[rental] = dep.get(rental, 0) + amount
                if inside: win["deposits_cents"] += amount
            elif kind == "refund" and note.lower().startswith("deposit refund"):
                dep_ref[rental] = dep_ref.get(rental, 0) + amount
                if inside: win["deposit_refunds_cents"] += amount
            elif kind == "payment":
                payments += amount
                if inside: win["payments_cents"] += amount
            elif kind == "refund":
                refunds += amount
                if inside: win["refunds_cents"] += amount
            else:
                writeoffs += amount
                if inside: win["writeoffs_cents"] += amount
        balance = charges - payments - writeoffs + refunds; owed = max(balance, 0); held_credit = max(-balance, 0)
        custody = excess = excess_rentals = 0
        for key in set(dep) | set(dep_ref):
            net = dep.get(key, 0) - dep_ref.get(key, 0)
            if net >= 0: custody += net
            else: excess += -net; excess_rentals += 1
        if last is None and balance == 0: band = "dormant"
        elif held_credit > 0: band = "in_credit"
        elif owed == 0: band = "settled"
        elif custody >= owed: band = "owing_covered"
        else: band = "owing_exposed"
        reasons = []
        if blocked: reasons.append("blocked_customer")
        if credit > 0 and owed > credit: reasons.append("over_credit_limit")
        if owed > 0 and custody >= owed: reasons.append("custody_covers_balance")
        if excess > 0: reasons.append("over_refunded_deposits")
        if held_credit > 0 and not any(win.values()): reasons.append("credit_idle")
        if band == "dormant": reasons.append("dormant")
        rows.append({"customer_code": code, "name": f"Customer {code}", "contact": f"{code.lower()}@example.test",
            "blocked": bool(blocked), "band": band, "balance_cents": balance, "owed_cents": owed,
            "wallet_credit_cents": held_credit, "custody_cents": custody,
            "total_customer_funds_cents": held_credit + custody, "net_exposure_cents": owed - custody,
            "charges_cents": charges, "payments_cents": payments, "refunds_cents": refunds,
            "writeoffs_cents": writeoffs, "deposits_taken_cents": sum(dep.values()),
            "deposit_refunds_cents": sum(dep_ref.values()), "over_refunded_cents": excess,
            "over_refunded_rentals": excess_rentals, "credit_limit_cents": credit,
            "credit_headroom_cents": credit - owed if credit > 0 else None,
            "credit_utilisation_percent": rc(Fraction(owed * 10000, credit)) / 100 if credit > 0 else None,
            "window": win, "last_movement_at": stamp(last) if last else None,
            "days_since_movement": (as_of - last).days if last else None, "reasons": reasons})
    rows.sort(key=lambda r: (-r["net_exposure_cents"], -r["owed_cents"], r["customer_code"]))
    for rank, row in enumerate(rows, 1): row["rank"] = rank
    bands = {name: sum(r["band"] == name for r in rows) for name in BANDS}
    watch = [r["customer_code"] for r in rows if r["band"] == "owing_exposed" or "over_credit_limit" in r["reasons"]]
    totals = {"customer_count": len(rows), "excluded_count": excluded,
        **{k: sum(r[k] for r in rows) for k in ("owed_cents", "wallet_credit_cents", "custody_cents",
        "balance_cents", "total_customer_funds_cents", "net_exposure_cents", "over_refunded_cents")},
        "band_counts": bands, "watchlist": watch, "watchlist_count": len(watch)}
    return {"as_of": stamp(as_of), "window_days": window_days, "window_starts_at": stamp(start),
        "customers": rows[:limit] if limit is not None else rows, "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227)
    seen = dict.fromkeys((*BANDS, "watch", "truncated", "excluded", "over", "idle", "covered_reason"), 0)
    fixed = [D(2025, 1, 1), D(2025, 6, 4), D(2026, 1, 1), D(2026, 6, 1), D(2027, 3, 1)]
    cases = [(at, w, lim) for at in fixed for w, lim in ((90, None), (1, 1), (3650, 1000))]
    for _ in range(160):
        at = D(2025, 1, 1) + timedelta(days=rng.randrange(0, 900), hours=rng.randrange(0, 24))
        cases.append((at, rng.choice((1, 30, 90, 365, 3650)), rng.choice((None, 1, 3, 1000))))
    for at, window, limit in cases:
        got = cw.wallet_report(store, as_of=stamp(at), window_days=window, limit=limit)
        assert got == model(at, window, limit)
        full = model(at, window)
        for row in full["customers"]:
            seen[row["band"]] += 1; seen["over"] += row["over_refunded_cents"] > 0
            seen["idle"] += "credit_idle" in row["reasons"]
            seen["covered_reason"] += "custody_covers_balance" in row["reasons"]
        seen["watch"] += bool(full["totals"]["watchlist"]); seen["excluded"] += full["totals"]["excluded_count"] > 0
        seen["truncated"] += limit is not None and len(got["customers"]) < len(full["customers"])
    assert audit_count(store) == before
    assert all(seen[k] >= 3 for k in seen), seen
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = cw.wallet_report(store, as_of="2026-07-01T00:00:00Z")
    assert empty["customers"] == [] and empty["totals"]["customer_count"] == 0
    assert empty["totals"]["band_counts"] == dict.fromkeys(BANDS, 0) and empty["totals"]["watchlist"] == []
    seed(store); at = D(2026, 1, 1, 0)
    assert cw.wallet_report(store, as_of="2026-01-01T02:00:00+02:00") == model(at)
    assert cw.wallet_report(store, as_of="2026-01-01t00:00:00z") == model(at)
    single = cw.customer_wallet(store, " ALPHA-1 ", as_of=stamp(at))
    assert single == next(r for r in model(at)["customers"] if r["customer_code"] == "ALPHA-1")
    hotel = cw.customer_wallet(store, "HOTEL-1", as_of=stamp(at))
    assert hotel["credit_utilisation_percent"] == 0.13 and hotel["credit_headroom_cents"] == 799
    rows = cw.wallet_rows(cw.wallet_report(store, as_of=stamp(at)))
    expected = [{**{k: v for k, v in r.items() if k not in ("window", "reasons")},
        **{f"window_{k}": v for k, v in r["window"].items()}, "reasons": ",".join(r["reasons"])}
        for r in model(at)["customers"]]
    assert rows == expected
    for foreign in ({}, {"customers": []}, [], {"totals": {}}):
        with raises_code(ValidationError, "bad_report"): cw.wallet_rows(foreign)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "customer_not_found"): cw.customer_wallet(store, "NOPE", as_of=stamp(at))
    with raises_code(ValidationError, "bad_time"): cw.customer_wallet(store, "FOXTROT-1", as_of=stamp(at))
    # precedence: as_of, then window, then limit
    for kwargs, code in (({"as_of": "junk", "window_days": 0, "limit": 0}, "bad_time"),
            ({"as_of": stamp(at), "window_days": 0, "limit": 0}, "bad_int"),
            ({"as_of": stamp(at), "window_days": 90, "limit": 0}, "bad_int")):
        with raises_code(ValidationError, code): cw.wallet_report(store, **kwargs)  # type: ignore[arg-type]
    for bad in (0, -1, 3651, True, 1.5, "90", None, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            cw.wallet_report(store, as_of=stamp(at), window_days=bad)  # type: ignore[arg-type]
    for bad in (0, -1, 1001, True, 1.5, "3", 10**5000):
        with raises_code(ValidationError, "bad_int"): cw.wallet_report(store, as_of=stamp(at), limit=bad)  # type: ignore[arg-type]
    assert cw.wallet_report(store, as_of=stamp(at), window_days=1, limit=1) == model(at, 1, 1)
    assert cw.wallet_report(store, as_of=stamp(at), window_days=3650, limit=1000) == model(at, 3650, 1000)
    for bad in ("2026-01-01T00:00:00.500Z", "2026-01-01T00:00:00", "2026-01-01", "", "x" * 5000, 20260101, None,
            datetime(2026, 1, 1), datetime(2026, 1, 1, tzinfo=OffsetlessTz()),
            datetime(2026, 1, 1, 0, 0, 0, 500000, tzinfo=UTC)):
        if bad is None: continue  # as_of=None defaults to now, checked below
        with raises_code(ValidationError, "bad_time") as caught: cw.wallet_report(store, as_of=bad)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    now_report = cw.wallet_report(store)
    assert now_report["window_days"] == 90 and now_report["totals"]["customer_count"] >= 7
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    store = Store.open(db)
    cid = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")["id"]
    store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
        "method, note, created_at) VALUES (?, NULL, 'deposit', 9000, 'card', '', '2026-06-01T09:00:00Z')", (cid,))
    store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
        "method, note, created_at) VALUES (?, NULL, 'payment', 4000, 'card', '', '2026-06-02T09:00:00Z')", (cid,))
    store.connection.commit()
    expected = cw.wallet_report(store, as_of="2027-07-01T00:00:00Z"); store.close()
    code, doc = run_cli_json(db, capsys, "report", "customer-wallet", "--at", "2027-07-01T00:00:00Z")
    assert code == 0 and doc == expected
    assert doc["customers"][0]["band"] == "in_credit" and doc["customers"][0]["custody_cents"] == 9000
    code, rows = run_cli_json(db, capsys, "report", "customer-wallet-rows", "--at",
        "2027-07-01T02:00:00+02:00", "--limit", "1")
    assert code == 0 and len(rows) == 1 and rows[0]["window_deposits_cents"] == 0
    code, doc = run_cli_json(db, capsys, "report", "customer-wallet", "--limit", "0")
    assert code == 2 and doc["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "customer-wallet", "--at", "junk")
    assert caught.value.code == 2
