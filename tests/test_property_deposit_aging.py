"""Property deposit aging: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702, SIM905 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone; from typing import Any
import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_customer,
    insert_payment, raises_code, run_cli_json, seed_cli)
from kitward import deposit_aging as aging, reports
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(y, m, d, h=9, s=0): return datetime(y, m, d, h, 0, s, tzinfo=UTC)
def stamp(t): return None if t is None else t.strftime("%Y-%m-%dT%H:%M:%SZ")
CUSTS = [("ACME", 0), ("BETA", 1), ("GAMMA", 0), ("QUIET", 0), ("delta", 0)]
# customer, checkout, due, returned, status, held, payments
# payment: payer, kind, amount, note, recorded at
RENTALS = [
    (1, D(2025, 10, 1), D(2025, 10, 5), D(2025, 10, 5), "returned", 90000, ()),
    (1, D(2025, 12, 10), D(2025, 12, 14), D(2025, 12, 14), "returned", 50000,
     ((1, "refund", 12000, "deposit refund", D(2025, 12, 15)),
      (1, "refund", 8000, "Deposit Refund: after inspection", D(2025, 12, 20)),
      (1, "refund", 5000, "goodwill", D(2025, 12, 21)),
      (1, "payment", 3000, "deposit refund applied", D(2025, 12, 22)))),
    (2, D(2026, 1, 10), D(2026, 1, 14), D(2026, 1, 14), "returned", 10000,
     ((2, "refund", 10000, "deposit refunds issued", D(2026, 1, 15)),)),
    (2, D(2026, 2, 8), D(2026, 2, 12), D(2026, 2, 12), "returned", 8000,
     ((2, "refund", 8000, " deposit refund", D(2026, 2, 13)),
      (2, "deposit", 2000, "deposit refund", D(2026, 2, 14)))),
    (3, D(2026, 3, 1), D(2026, 3, 20), None, "out", 75000,
     ((3, "refund", 5000, "deposit refund part", D(2026, 3, 2)),)),
    (3, D(2026, 3, 10), D(2026, 3, 20), D(2026, 3, 20), "returned", 40000, ()),
    (5, D(2026, 3, 12), D(2026, 3, 14), D(2026, 3, 14), "returned", 10000,
     ((5, "refund", 12000, "deposit refund", D(2026, 3, 15)),)),
    (5, D(2026, 2, 20), D(2026, 2, 24), None, "returned", 5000, ()),
    (1, D(2026, 3, 1), D(2026, 3, 3), D(2026, 3, 3), "returned", 0, ()),
    (1, D(2026, 4, 1), D(2026, 4, 5), None, "out", 60000,
     ((1, "refund", 10000, "deposit refund", D(2026, 4, 2)),)),
    (2, D(2026, 3, 5), D(2026, 3, 8), D(2026, 3, 8), "returned", 10001,
     ((3, "refund", 1, "DEPOSIT REFUND", D(2026, 3, 9)),)),  # payer mismatch
    (3, D(2025, 9, 1), D(2025, 9, 3), None, "out", 33333, ()),
    (5, D(2026, 1, 25), D(2026, 1, 29), D(2026, 1, 29), "returned", 20000,
     ((5, "refund", 19999, "deposit refund", D(2026, 1, 30)),)),
    (1, D(2025, 12, 11), D(2025, 12, 15), D(2025, 12, 15), "returned", 70000, ())]
BUCKETS = "days_0_7 days_8_30 days_31_60 days_61_90 days_over_90 unknown".split()
def world(store):
    customers = [insert_customer(store, code, blocked=blocked) for code, blocked in CUSTS]
    with store.transaction() as conn:
        for rid, (cust, out, due, back, status, held, _pays) in enumerate(RENTALS, 1):
            conn.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at,"
                " status, quoted_cents, created_at) VALUES (?, ?, ?, ?, 'fulfilled',"
                " 10000, '2025-01-01T00:00:00Z')", (rid, customers[cust - 1], stamp(out), stamp(due)))
            conn.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at,"
                " returned_at, status, deposit_held_cents, created_at) VALUES"
                " (?, ?, ?, ?, ?, ?, ?, '2025-01-01T00:00:00Z')",
                (rid, rid, stamp(out), stamp(due), stamp(back), status, held))
    for rid, (_c, _o, _d, _b, _s, _h, pays) in enumerate(RENTALS, 1):
        for payer, kind, amount, note, at in pays:
            insert_payment(store, customers[payer - 1], rid, kind, amount, stamp(at), note)
    return store
def bucket_of(days):
    if days is None: return "unknown"
    for limit, name in ((7, "days_0_7"), (30, "days_8_30"), (60, "days_31_60"), (90, "days_61_90")):
        if days <= limit: return name
    return "days_over_90"
def model(moment, code=None):
    entries, by_cust = [], {}
    totals = dict.fromkeys(("rental_count deposit_held_cents refunded_cents applied_cents"
        " remaining_cents fully_refunded_count over_refunded_count over_refunded_cents still_out_count"
        " still_out_cents awaiting_refund_count awaiting_refund_cents"
        " not_yet_held_count not_yet_held_cents").split(), 0)
    buckets = {name: {"count": 0, "remaining_cents": 0} for name in BUCKETS}
    for rid, (cust, out, due, back, status, held, pays) in enumerate(RENTALS, 1):
        cust_code, blocked = CUSTS[cust - 1]
        if held == 0 or (code is not None and cust_code != code): continue
        refunds = [p for p in pays if p[1] == "refund" and p[3].lower().startswith("deposit refund")]
        refunded = sum(p[2] for p in refunds)
        # Applied custody not already in the refund-marker total: an
        # applied-custody row already sits in refunded (never subtract
        # twice) and a correction releases applied deposit back into
        # custody. A hand payment with method "deposit" would add to
        # the pool, but this world's payments carry no method
        # (insert_payment leaves it blank) and no such notes either,
        # so the figure computed from the data is 0 for every rental.
        pool = linked = 0
        for _payer, kind, amount, note, _at in pays:
            if kind == "refund" and note.lower().startswith("deposit refund: applied to balance"):
                linked += amount
            elif kind == "refund" and note.strip().lower().startswith("payment correction"):
                pool -= min(pool, amount)
        applied = pool - linked
        # Remaining floors at 0; refunded beyond held is named
        # over-refunded rather than hidden behind that floor.
        remaining = max(held - refunded - applied, 0)
        over = max(refunded + applied - held, 0)
        if out > moment:
            totals["not_yet_held_count"] += 1; totals["not_yet_held_cents"] += remaining
            continue
        totals["rental_count"] += 1; totals["deposit_held_cents"] += held
        totals["refunded_cents"] += refunded; totals["applied_cents"] += applied
        totals["remaining_cents"] += remaining; totals["over_refunded_cents"] += over
        if remaining == 0 and over == 0: totals["fully_refunded_count"] += 1; continue
        if over: totals["over_refunded_count"] += 1
        if back is not None and back <= moment: state, basis = "awaiting_refund", back
        elif back is None and status == "returned": state, basis = "awaiting_refund", None
        else: state, basis = "still_out", out
        seconds = None if basis is None else int((moment - basis).total_seconds())
        days = None if seconds is None else seconds // 86400
        bucket = bucket_of(days) if state == "awaiting_refund" else None
        totals[f"{state}_count"] += 1; totals[f"{state}_cents"] += remaining
        if bucket is not None:
            buckets[bucket]["count"] += 1; buckets[bucket]["remaining_cents"] += remaining
        entries.append({"rental_id": rid, "customer_code": cust_code, "blocked": bool(blocked),
            "customer_name": f"Customer {cust_code}", "state": state,
            "checked_out_at": stamp(out), "due_at": stamp(due), "returned_at": stamp(back),
            "age_basis_at": stamp(basis), "age_days": days, "age_seconds": seconds,
            "bucket": bucket, "deposit_held_cents": held, "refunded_cents": refunded,
            "applied_cents": applied, "remaining_cents": remaining, "over_refunded_cents": over, "refund_count": len(refunds),
            "last_refund_recorded_at": stamp(max((p[4] for p in refunds), default=None))})
        row = by_cust.setdefault(cust_code, {"customer_code": cust_code, "blocked": bool(blocked),
            "customer_name": f"Customer {cust_code}", "remaining_cents": 0, "over_refunded_cents": 0,
            "awaiting_refund_cents": 0, "awaiting_refund_count": 0, "still_out_cents": 0,
            "still_out_count": 0, "oldest_awaiting_returned_at": None})
        row["remaining_cents"] += remaining; row["over_refunded_cents"] += over
        row[f"{state}_cents"] += remaining
        row[f"{state}_count"] += 1
        if state == "awaiting_refund" and back is not None and (
                row["oldest_awaiting_returned_at"] is None or stamp(back) < row["oldest_awaiting_returned_at"]):
            row["oldest_awaiting_returned_at"] = stamp(back)
    entries.sort(key=lambda e: (0, e["age_basis_at"] is None, e["age_basis_at"] or "", e["rental_id"])
        if e["state"] == "awaiting_refund" else (1, False, e["checked_out_at"], e["rental_id"]))
    return {"as_of": stamp(moment), "customer_code": code, "entries": entries,
        "entry_count": len(entries), "buckets": buckets,
        "by_customer": [by_cust[key] for key in sorted(by_cust)], "totals": totals}
def unrefunded_model(moment, min_days, code=None):
    report = model(moment, code)
    listed = [e for e in report["entries"] if e["state"] == "awaiting_refund" and
              (min_days == 0 or (e["age_days"] is not None and e["age_days"] >= min_days))]
    return {"as_of": report["as_of"], "customer_code": code, "min_days": min_days,
        "count": len(listed),
        "total_cents": sum(e["remaining_cents"] for e in listed), "deposits": listed}
def test_seeded_sweep_exact_model(store: Store) -> None:
    world(store); before = audit_count(store); rng = random.Random(20261227)
    fixed = [D(2025, 9, 1), D(2025, 12, 22), D(2026, 1, 20), D(2026, 2, 20),
             D(2026, 3, 15), D(2026, 3, 21), D(2026, 4, 2), D(2026, 6, 1)]
    cases = [(moment, None, 0) for moment in fixed]
    for _ in range(160):
        moment = D(2025, 9, 1, 0) + timedelta(seconds=rng.randrange(275 * 86400))
        cases.append((moment, rng.choice([None] + [c for c, _b in CUSTS]),
                      rng.choice((0, 1, 7, 8, 30, 61, 90, 365))))
    seen: dict[str, int] = {}
    for moment, code, min_days in cases:
        expected = model(moment, code)
        assert aging.deposit_aging(store, moment, customer_code=code) == expected
        assert aging.unrefunded_deposits(store, moment, min_days=min_days,
            customer_code=code) == unrefunded_model(moment, min_days, code)
        totals = expected["totals"]
        for key in ("awaiting_refund_count", "still_out_count", "fully_refunded_count",
                    "over_refunded_count", "not_yet_held_count"):
            seen[key] = seen.get(key, 0) + (totals[key] > 0)
        for name, box in expected["buckets"].items():
            seen[name] = seen.get(name, 0) + (box["count"] > 0)
        seen["filtered"] = seen.get("filtered", 0) + (code is not None)
        seen["quiet"] = seen.get("quiet", 0) + (code == "QUIET")
    assert all(seen[key] >= 3 for key in seen), seen
    assert audit_count(store) == before  # reads write nothing
    fixed_totals = model(D(2026, 3, 15))["totals"]
    custody = sum(row["deposit_held_cents"] for row in reports.customer_balances(store))
    assert custody == (fixed_totals["remaining_cents"] + fixed_totals["not_yet_held_cents"]
        - fixed_totals["over_refunded_cents"])
def test_boundaries_validation_rows_single(store: Store, tmp_path: Any) -> None:
    world(store)
    def entry(moment, rid, code=None):
        rows = aging.deposit_aging(store, moment, customer_code=code)["entries"]
        return next((e for e in rows if e["rental_id"] == rid), None)
    assert entry(D(2026, 3, 1) - timedelta(seconds=1), 5) is None  # not yet held
    born = entry(D(2026, 3, 1), 5)
    assert born is not None and born["state"] == "still_out" and born["age_seconds"] == 0
    assert entry(D(2026, 3, 8) - timedelta(seconds=1), 11)["state"] == "still_out"  # type: ignore[index]
    for moment, days, bucket in ((D(2026, 3, 8), 0, "days_0_7"),
            (D(2026, 3, 15), 7, "days_0_7"), (D(2026, 3, 15, 9, 1), 7, "days_0_7"),
            (D(2026, 3, 16), 8, "days_8_30"), (D(2026, 6, 6), 90, "days_61_90"),
            (D(2026, 6, 7), 91, "days_over_90")):
        got = entry(moment, 11)
        assert got is not None and (got["age_days"], got["bucket"]) == (days, bucket)
    moment = D(2026, 3, 15)
    for spelling in ("2026-03-15T11:00:00+02:00", "2026-03-15t09:00:00z", " 2026-03-15T09:00:00Z ",
                     datetime(2026, 3, 15, 4, tzinfo=timezone(timedelta(hours=-5)))):
        assert aging.deposit_aging(store, spelling) == model(moment)  # type: ignore[arg-type]
    assert aging.deposit_aging(store, moment, customer_code=" ACME ") == model(moment, "ACME")
    assert aging.deposit_aging(store, moment, customer_code="delta") == model(moment, "delta")
    default = aging.deposit_aging(store)
    parsed = datetime.strptime(default["as_of"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert default == model(parsed)  # as_of=None means now, stated in the report
    rows = aging.deposit_aging_rows(model(moment))
    assert rows == [{"rental_id": e["rental_id"], "customer_code": e["customer_code"], "state": e["state"],
        "bucket": e["bucket"], "checked_out_at": e["checked_out_at"], "returned_at": e["returned_at"],
        "age_days": e["age_days"], "deposit_held_cents": e["deposit_held_cents"],
        "refunded_cents": e["refunded_cents"], "applied_cents": e["applied_cents"],
        "remaining_cents": e["remaining_cents"], "over_refunded_cents": e["over_refunded_cents"]}
        for e in model(moment)["entries"]]
    assert aging.deposit_aging_rows({"entries": []}) == []
    for foreign in ({}, {"entries": "nope"}, {"entries": ["nope"]}, {"entries": [{}]}, []):
        with raises_code(ValidationError, "bad_report"):
            aging.deposit_aging_rows(foreign)  # type: ignore[arg-type]
    empty = Store.open(tmp_path / "empty.db")
    try:
        assert aging.deposit_aging(empty, moment)["totals"] == {
            key: 0 for key in model(moment)["totals"]}
        assert aging.unrefunded_deposits(empty, moment)["count"] == 0
    finally: empty.close()
    for bad in ("2026-03-15T09:00:00.500Z", "2026-03-15T09:00:00", "2026-03-15", "",
                "x" * 5000, 20260315, b"2026-03-15T09:00:00Z", ["2026-03-15"],
                datetime(2026, 3, 15, 9), datetime(2026, 3, 15, 9, 0, 0, 500000, tzinfo=UTC),
                datetime(2026, 3, 15, 9, tzinfo=OffsetlessTz()),
                datetime(2026, 3, 15, 9, tzinfo=BrokenTz()),
                datetime(2026, 3, 15, 9, tzinfo=WideTz())):
        with raises_code(ValidationError, "bad_time") as caught:
            aging.deposit_aging(store, bad, customer_code="NOPE")  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300  # as_of judged before the customer
    for code, error, err_code in (("NOPE", NotFoundError, "customer_not_found"),
            ("acme", NotFoundError, "customer_not_found"), ("bad code!", ValidationError, "bad_code"),
            ("", ValidationError, "blank")):
        with raises_code(error, err_code):
            aging.deposit_aging(store, moment, customer_code=code)
    for bad_days in (-1, 36501, True, 1.5, "7", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            aging.unrefunded_deposits(store, "junk", min_days=bad_days,  # type: ignore[arg-type]
                customer_code="NOPE")  # min_days judged before as_of and customer
    for days in (0, 36500):
        assert aging.unrefunded_deposits(store, moment, min_days=days) == \
            unrefunded_model(moment, days)
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    at = ("--at", "2026-03-15T09:00:00Z")
    code, payload = run_cli_json(db, capsys, "report", "deposit-aging", *at)
    assert code == 0 and payload["entries"] == [] and payload["totals"]["rental_count"] == 0
    opened = Store.open(db)
    cust = opened.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")
    assert cust is not None
    with opened.transaction() as conn:
        for rid, out, due, back, status, held in (
                (1, "2026-03-01T09:00:00Z", "2026-03-05T09:00:00Z",
                 "2026-03-05T09:00:00Z", "returned", 10000),
                (2, "2026-03-10T09:00:00Z", "2026-03-20T09:00:00Z", None, "out", 20000)):
            conn.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at,"
                " status, quoted_cents, created_at) VALUES (?, ?, ?, ?, 'fulfilled',"
                " 10000, '2026-01-01T00:00:00Z')", (rid, cust["id"], out, due))
            conn.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at,"
                " returned_at, status, deposit_held_cents, created_at) VALUES"
                " (?, ?, ?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')",
                (rid, rid, out, due, back, status, held))
    insert_payment(opened, int(cust["id"]), 1, "refund", 2500,
                   "2026-03-06T09:00:00Z", "deposit refund")
    expected = aging.deposit_aging(opened, D(2026, 3, 15)); opened.close()
    code, payload = run_cli_json(db, capsys, "report", "deposit-aging", *at)
    assert code == 1 and payload == expected  # awaiting refund is a negative answer
    code, rows = run_cli_json(db, capsys, "report", "deposit-aging-rows", *at, "--customer", "CUST-1")
    assert code == 1 and rows == aging.deposit_aging_rows(expected)
    code, listed = run_cli_json(db, capsys, "report", "unrefunded-deposits", *at, "--min-days", "10")
    assert code == 1 and listed["count"] == 1 and listed["total_cents"] == 7500
    code, listed = run_cli_json(db, capsys, "report", "unrefunded-deposits", *at, "--min-days", "11")
    assert code == 0 and listed["count"] == 0 and listed["total_cents"] == 0
    code, payload = run_cli_json(db, capsys, "report", "deposit-aging", *at, "--customer", "NOPE")
    assert code == 1 and payload["error"] == "customer_not_found"
    code, payload = run_cli_json(db, capsys, "report", "unrefunded-deposits", *at, "--min-days=-1")
    assert code == 2 and payload["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "deposit-aging", "--at", "junk")
    assert caught.value.code == 2
