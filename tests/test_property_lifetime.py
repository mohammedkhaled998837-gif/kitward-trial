"""Property customer lifetime: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702, SIM905 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from statistics import median; from typing import Any; import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_customer, raises_code,
    run_cli_json, seed_cli)
from kitward import customer_lifetime as lt
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(y, m, d, h=9): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rc(fr):  # exact fraction of cents to whole cents, half away from zero
    mag = abs(fr); return (-1 if fr < 0 else 1) * ((2 * mag.numerator + mag.denominator) // (2 * mag.denominator))
def pct(part, total): return None if total <= 0 else rc(Fraction(part * 10000, total)) / 100
def growth(trail, prior):
    return None if prior == 0 else rc(Fraction((trail - prior) * 10000, abs(prior))) / 100
def avg(total, n): return None if n <= 0 else rc(Fraction(total, n))
# code, registered, credit limit, blocked
CUSTOMERS = [("ALPHA-1", D(2023, 6, 1), 100000, 0), ("BRAVO-1", D(2024, 1, 15), 0, 1),
    ("CHARLIE-1", D(2025, 3, 1), 5000, 0), ("DELTA-1", D(2026, 6, 1), 0, 0),
    ("ECHO-1", D(2024, 5, 1), 20000, 0), ("FOXTROT-1", D(2027, 1, 1), 0, 0),
    ("golf-1", D(2025, 1, 1), 0, 0)]
# customer index, checked out, returned (None = still out), deposit held, charges (kind, cents, at)
RENTALS = [(0, D(2023, 7, 1), D(2023, 7, 3), 10000, [("rental", 40001, D(2023, 7, 1))]),
    (0, D(2024, 7, 1), D(2024, 7, 3), 10000, [("rental", 60000, D(2024, 7, 1)), ("late", 999, D(2024, 7, 3))]),
    (0, D(2025, 7, 1), D(2025, 7, 3), 10000, [("rental", 90000, D(2025, 7, 1)), ("damage", -10001, D(2025, 7, 3))]),
    (0, D(2026, 6, 15), None, 5000, [("rental", 12345, D(2026, 6, 15)), ("cleaning", 0, D(2026, 6, 16))]),
    (1, D(2024, 2, 1), D(2024, 2, 3), 0, [("rental", 30000, D(2024, 2, 1))]),
    (1, D(2026, 1, 1), D(2026, 1, 3), 0, [("rental", 30001, D(2026, 1, 1)), ("delivery", 1500, D(2026, 1, 2))]),
    (2, D(2025, 4, 1), D(2025, 4, 2), 7000, [("rental", 8000, D(2025, 4, 1)), ("other", -8000, D(2025, 4, 2))]),
    (2, D(2026, 5, 1), D(2026, 5, 20), 0, [("rental", 3333, D(2026, 5, 1))]),
    (4, D(2024, 6, 1), D(2024, 6, 3), 0, [("rental", 5000, D(2024, 6, 1)), ("damage", -15000, D(2024, 6, 3))]),
    (4, D(2026, 2, 1), D(2026, 2, 3), 0, [("rental", 10**12, D(2026, 2, 1))]),
    (5, D(2027, 2, 1), D(2027, 2, 3), 9000, [("rental", 77777, D(2027, 2, 1))]),
    (6, D(2025, 2, 1), D(2025, 2, 3), 0, [("rental", 5000, D(2025, 2, 1)), ("other", -5000, D(2025, 2, 3))])]
# customer index, kind, cents, at, note
PAYMENTS = [(0, "payment", 150000, D(2025, 7, 4), ""), (0, "refund", 5000, D(2025, 7, 5), "goodwill"),
    (0, "writeoff", 10000, D(2025, 7, 6), ""), (0, "deposit", 35000, D(2023, 7, 1), ""),
    (0, "refund", 20000, D(2025, 7, 7), "Deposit refund returned"),
    (0, "refund", 3000, D(2026, 6, 20), " deposit refund padded"), (1, "payment", 61501, D(2026, 1, 4), ""),
    (3, "payment", 1000, D(2026, 6, 2), ""), (4, "payment", 1, D(2024, 5, 2), ""),
    (5, "payment", 77777, D(2027, 2, 4), ""), (6, "refund", 250, D(2025, 2, 4), "DEPOSIT REFUNDS")]
KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
def seed(store):
    ids = []
    for code, reg, credit, blocked in CUSTOMERS:
        cid = insert_customer(store, code, credit_limit_cents=credit, blocked=blocked); ids.append(cid)
        store.connection.execute("UPDATE customers SET created_at = ?, contact = ? WHERE id = ?",
            (stamp(reg), f"{code.lower()}@example.test", cid))
    for cust, out, back, held, charges in RENTALS:
        cur = store.connection.execute("INSERT INTO reservations(customer_id, starts_at, ends_at, "
            "status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
            (ids[cust], stamp(out), stamp(back or out + timedelta(days=7)), stamp(out)))
        cur = store.connection.execute("INSERT INTO rentals(reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cur.lastrowid, stamp(out), stamp(back or out + timedelta(days=7)),
             stamp(back) if back else None, "returned" if back else "out", held, stamp(out)))
        for kind, amount, at in charges:
            store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, note, "
                "created_at) VALUES (?, ?, ?, '', ?)", (cur.lastrowid, kind, amount, stamp(at)))
    for cust, kind, amount, at, note in PAYMENTS:
        store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
            "note, created_at) VALUES (?, NULL, ?, ?, ?, ?)", (ids[cust], kind, amount, note, stamp(at)))
def band(net, total, rentals):
    if rentals == 0: return "never_rented"
    if net < 0: return "negative_value"
    if net == 0: return "zero_value"
    if total <= 0: return "unranked_value"
    share = Fraction(net, total)
    return ("champion" if share >= Fraction(1, 10) else "core" if share >= Fraction(1, 20)
            else "regular" if share >= Fraction(1, 100) else "occasional")
def model(as_of, customer=None, limit=None):
    trail_start, prior_start = as_of - timedelta(days=365), as_of - timedelta(days=730)
    rows = []
    for idx, (code, reg, credit, blocked) in enumerate(CUSTOMERS):
        if reg > as_of: continue
        rentals = [r for r in RENTALS if r[0] == idx and r[1] <= as_of]
        charges = [(k, a, at) for r in rentals for k, a, at in r[4] if at <= as_of]
        pays = [p for p in PAYMENTS if p[0] == idx and p[3] <= as_of]
        net = sum(a for _, a, _ in charges)
        trail = sum(a for _, a, at in charges if at > trail_start)
        prior = sum(a for _, a, at in charges if prior_start < at <= trail_start)
        payments = sum(a for _, k, a, _, _ in pays if k == "payment")
        dep_ref = sum(a for _, k, a, _, n in pays if k == "refund" and n.lower().startswith("deposit refund"))
        refunds = sum(a for _, k, a, _, n in pays if k == "refund") - dep_ref
        writeoffs = sum(a for _, k, a, _, _ in pays if k == "writeoff")
        cash, settle = payments - refunds, payments - refunds + writeoffs
        completed = sum(1 for r in rentals if r[2] is not None and r[2] <= as_of)
        out_n = len(rentals) - completed
        first = min((r[1] for r in rentals), default=None)
        last_out = max((r[1] for r in rentals), default=None)
        last_back = max((r[2] for r in rentals if r[2] is not None and r[2] <= as_of), default=None)
        tenure = int((as_of - first).total_seconds()) if first else None
        held = sum(r[3] for r in rentals)
        row = {"customer_code": code, "name": f"Customer {code}", "contact": f"{code.lower()}@example.test",
            "blocked": bool(blocked), "credit_limit_cents": credit, "registered_at": stamp(reg),
            "rental_count": len(rentals), "completed_rentals": completed, "rentals_out": out_n,
            "charged_rental_count": len({i for i, r in enumerate(rentals)
                if any(at <= as_of for _, _, at in r[4])}),
            "charge_count": len(charges), "first_checkout_at": stamp(first) if first else None,
            "last_checkout_at": stamp(last_out) if last_out else None,
            "last_returned_at": stamp(last_back) if last_back else None, "tenure_seconds": tenure,
            "recency_days": int((as_of - last_back).total_seconds()) // 86400 if last_back else None,
            "retained_trailing_365_days": bool(rentals) and (out_n > 0 or
                any(r[1] > trail_start for r in rentals)),
            "gross_cents": sum(a for _, a, _ in charges if a > 0),
            "credits_cents": sum(-a for _, a, _ in charges if a < 0), "historical_value_cents": net,
            **{f"{k}_cents": sum(a for kind, a, _ in charges if kind == k) for k in KINDS},
            "value_share_percent": None, "value_band": None,
            "average_value_per_rental_cents": avg(net, len(rentals)),
            "average_value_per_completed_rental_cents": avg(net, completed),
            "annualized_historical_value_cents": rc(Fraction(net * 365 * 86400, tenure)) if tenure else None,
            "trailing_365_days_cents": trail, "prior_365_days_cents": prior,
            "growth_percent": growth(trail, prior), "monthly_run_rate_cents": rc(Fraction(trail, 12)),
            "projected_next_365_days_cents": trail, "projected_total_value_cents": net + trail,
            "payments_cents": payments, "ordinary_refunds_cents": refunds, "cash_collected_cents": cash,
            "writeoff_cents": writeoffs, "settlement_cents": settle, "balance_cents": net - settle,
            "collection_percent": pct(cash, net), "settlement_percent": pct(settle, net),
            "deposit_held_cents": held,
            "deposit_payments_cents": sum(a for _, k, a, _, _ in pays if k == "deposit"),
            "deposit_refunds_cents": dep_ref, "deposit_custody_cents": held - dep_ref}
        rows.append(row)
    total_net = sum(r["historical_value_cents"] for r in rows)
    for r in rows:
        r["value_share_percent"] = pct(r["historical_value_cents"], total_net)
        r["value_band"] = band(r["historical_value_cents"], total_net, r["rental_count"])
    ranked = sorted(rows, key=lambda r: (-r["historical_value_cents"], -r["gross_cents"], r["customer_code"]))
    for pos, r in enumerate(ranked, 1): r["rank"] = pos
    rented = [r for r in rows if r["rental_count"] > 0]
    repeat = [r for r in rented if r["completed_rentals"] >= 2]
    retained = [r for r in rented if r["retained_trailing_365_days"]]
    def tot(field, pool=rows): return sum(r[field] for r in pool)
    bands = "champion core regular occasional zero_value negative_value unranked_value never_rented".split()
    totals = {"customer_count": len(rows), "rented_customer_count": len(rented),
        "never_rented_customer_count": len(rows) - len(rented),
        "excluded_future_customer_count": sum(1 for _, reg, _, _ in CUSTOMERS if reg > as_of),
        "blocked_customer_count": sum(1 for r in rows if r["blocked"]),
        "repeat_customer_count": len(repeat), "repeat_customer_percent": pct(len(repeat), len(rented)),
        "retained_customer_count": len(retained), "retention_percent": pct(len(retained), len(rented)),
        "rental_count": tot("rental_count"), "completed_rentals": tot("completed_rentals"),
        "rentals_out": tot("rentals_out"), "charge_count": tot("charge_count"),
        "gross_cents": tot("gross_cents"), "credits_cents": tot("credits_cents"),
        "historical_value_cents": total_net, "average_historical_value_cents": avg(total_net, len(rented)),
        "median_historical_value_cents": rc(Fraction(median(
            [r["historical_value_cents"] for r in rented]))) if rented else None,
        "top_customer_share_percent": pct(ranked[0]["historical_value_cents"], total_net) if ranked else None,
        "top_five_share_percent": pct(tot("historical_value_cents", ranked[:5]), total_net),
        "trailing_365_days_cents": tot("trailing_365_days_cents"),
        "prior_365_days_cents": tot("prior_365_days_cents"),
        "projected_next_365_days_cents": tot("projected_next_365_days_cents"),
        "projected_total_value_cents": tot("projected_total_value_cents"),
        "payments_cents": tot("payments_cents"), "ordinary_refunds_cents": tot("ordinary_refunds_cents"),
        "cash_collected_cents": tot("cash_collected_cents"), "writeoff_cents": tot("writeoff_cents"),
        "settlement_cents": tot("settlement_cents"), "balance_cents": tot("balance_cents"),
        "deposit_held_cents": tot("deposit_held_cents"), "deposit_refunds_cents": tot("deposit_refunds_cents"),
        "deposit_custody_cents": tot("deposit_custody_cents"),
        "band_counts": {b: sum(1 for r in rows if r["value_band"] == b) for b in bands},
        "growth_percent": growth(tot("trailing_365_days_cents"), tot("prior_365_days_cents")),
        "collection_percent": pct(tot("cash_collected_cents"), total_net),
        "settlement_percent": pct(tot("settlement_cents"), total_net)}
    cohorts = []
    for year in sorted({int(r["first_checkout_at"][:4]) for r in rows if r["first_checkout_at"]}):
        members = [r for r in rows if r["first_checkout_at"] and int(r["first_checkout_at"][:4]) == year]
        kept = sum(1 for r in members if r["retained_trailing_365_days"])
        cohorts.append({"cohort_year": year, "customer_count": len(members),
            "retained_customer_count": kept, "retention_percent": pct(kept, len(members)),
            "rental_count": tot("rental_count", members), "completed_rentals": tot("completed_rentals", members),
            "historical_value_cents": tot("historical_value_cents", members),
            "average_historical_value_cents": avg(tot("historical_value_cents", members), len(members)),
            "trailing_365_days_cents": tot("trailing_365_days_cents", members),
            "projected_next_365_days_cents": tot("projected_next_365_days_cents", members),
            "cash_collected_cents": tot("cash_collected_cents", members),
            "balance_cents": tot("balance_cents", members)})
    selected = [r for r in ranked if customer is None or r["customer_code"] == customer]
    truncated = limit is not None and len(selected) > limit
    return {"as_of": stamp(as_of), "trailing_365_days_starts_after": stamp(trail_start),
        "prior_365_days_starts_after": stamp(prior_start),
        "customers": selected[:limit] if truncated else selected,
        "customer_count": min(len(selected), limit) if limit else len(selected),
        "truncated": truncated, "cohorts": cohorts, "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227); seen = set(); cnt: dict[str, int] = {}
    cases = [(D(2026, 7, 1), None, None), (D(2023, 7, 1), None, None), (D(2027, 3, 1), None, 2),
             (D(2026, 7, 1), "ALPHA-1", None), (D(2024, 1, 1), None, 1)]
    for _ in range(160):
        as_of = D(2024, 1, 1) + timedelta(days=rng.randrange(0, 1250), seconds=rng.choice((0, 1, 86399)))
        cases.append((as_of, rng.choice((None, None, "ALPHA-1", "golf-1", "DELTA-1")),
                      rng.choice((None, 1, 2, 3, 1000))))
    for as_of, customer, limit in cases:
        if customer and dict((c, reg) for c, reg, _, _ in CUSTOMERS)[customer] > as_of: continue
        report = lt.lifetime_report(store, as_of=stamp(as_of), customer_code=customer, limit=limit)
        assert report == model(as_of, customer, limit), (as_of, customer, limit)
        seen.update(r["value_band"] for r in report["customers"])
        for key, hit in (("truncated", report["truncated"]), ("excluded", report["totals"]["excluded_future_customer_count"] > 0),
                ("negative_total", report["totals"]["historical_value_cents"] < 0),
                ("out", report["totals"]["rentals_out"] > 0), ("filtered", customer is not None)):
            cnt[key] = cnt.get(key, 0) + bool(hit)
    assert audit_count(store) == before
    assert {"champion", "never_rented", "negative_value", "zero_value"} <= seen
    assert all(cnt.get(k, 0) >= 3 for k in ("truncated", "excluded", "out", "filtered")), cnt
def test_boundaries_validation_rows_single(store: Store) -> None:
    seed(store)
    # Charge exactly at as_of counts; trailing boundary charge is prior-year, prior boundary neither.
    edge = lt.customer_lifetime(store, "ALPHA-1", as_of="2026-07-01T09:00:00Z")
    assert edge == {**model(D(2026, 7, 1), "ALPHA-1")["customers"][0], "as_of": "2026-07-01T09:00:00Z"}
    assert lt.lifetime_report(store, as_of="2026-07-01T11:00:00+02:00") == model(D(2026, 7, 1))
    assert lt.lifetime_report(store, as_of="2026-07-01T09:00:00z") == model(D(2026, 7, 1))
    padded = lt.customer_lifetime(store, " ALPHA-1 ", as_of=D(2026, 7, 1))
    assert padded["customer_code"] == "ALPHA-1" and padded["rank"] == edge["rank"]
    rows = lt.lifetime_rows(lt.lifetime_report(store, as_of=D(2026, 7, 1), limit=2))
    assert rows == model(D(2026, 7, 1), limit=2)["customers"]
    for foreign in ({}, {"customers": "x"}, {"customers": [{"customer_code": "X-1"}]}, []):
        with raises_code(ValidationError, "bad_report"): lt.lifetime_rows(foreign)  # type: ignore[arg-type]
    # Precedence: as_of, then limit, then customer shape, then existence.
    for kwargs, code in (({"as_of": "junk", "limit": 0}, "bad_time"), ({"limit": 0, "customer_code": "NOPE"}, "bad_int"),
            ({"customer_code": "not a code!"}, "bad_code"), ({"customer_code": "NOPE-1"}, "customer_not_found"),
            ({"as_of": D(2026, 7, 1), "customer_code": "FOXTROT-1"}, "customer_not_found")):
        error = NotFoundError if code.endswith("not_found") else ValidationError
        with raises_code(error, code): lt.lifetime_report(store, **kwargs)  # type: ignore[arg-type]
    for bad_limit in (0, -1, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            lt.lifetime_report(store, as_of=D(2026, 7, 1), limit=bad_limit)  # type: ignore[arg-type]
    for bad in ("2026-07-01T09:00:00.500Z", "2026-07-01T09:00:00", "2026-07-01", "", "x" * 5000, 20260701,
            datetime(2026, 7, 1, 9), datetime(2026, 7, 1, 9, tzinfo=OffsetlessTz()),
            datetime(2026, 7, 1, 9, tzinfo=BrokenTz()), datetime(2026, 7, 1, 9, tzinfo=WideTz()),
            datetime(2026, 7, 1, 9, 0, 0, 500000, tzinfo=UTC)):
        with raises_code(ValidationError, "bad_time") as caught:
            lt.lifetime_report(store, as_of=bad)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    assert lt.lifetime_report(store, as_of=D(2026, 7, 1), limit=1000) == model(D(2026, 7, 1), limit=1000)
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    code, doc = run_cli_json(db, capsys, "report", "customer-lifetime", "--at", "2028-01-01T09:00:00Z")
    assert code == 0 and doc["customer_count"] == 1 and doc["truncated"] is False
    assert doc["customers"][0]["customer_code"] == "CUST-1"
    assert doc["customers"][0]["value_band"] == "never_rented"
    assert doc["totals"]["historical_value_cents"] == 0 and doc["cohorts"] == []
    code, rows = run_cli_json(db, capsys, "report", "customer-lifetime-rows",
        "--at", "2028-01-01T11:00:00+02:00", "--customer", "CUST-1", "--limit", "1")
    assert code == 0 and rows == doc["customers"]
    code, doc = run_cli_json(db, capsys, "report", "customer-lifetime", "--customer", "NOPE-1")
    assert code == 1 and doc["error"] == "customer_not_found"
    code, doc = run_cli_json(db, capsys, "report", "customer-lifetime", "--limit", "0")
    assert code == 2 and doc["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "customer-lifetime", "--at", "garbage")
    assert caught.value.code == 2
