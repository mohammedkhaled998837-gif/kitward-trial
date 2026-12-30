"""Property payment behaviour: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702, SIM905 -- packed size cap
# fmt: off
import random; from collections import Counter
from datetime import datetime, timedelta, timezone
from fractions import Fraction; from itertools import pairwise; from typing import Any
import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_asset,
    insert_category, insert_customer, insert_depot, raises_code, run_cli_json, seed_cli)
from kitward import payment_behaviour as pb; from kitward.store import Store
from kitward.errors import NotFoundError, ValidationError
UTC = timezone.utc; BASE = datetime(2026, 1, 1, tzinfo=UTC); DAY = 86400
def M(m, d, h=9, mi=0, s=0): return datetime(2026, m, d, h, mi, s, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rnd(fr):  # exact fraction to 2dp, half away from zero
    scaled = abs(fr * 100)
    return (-1 if fr < 0 else 1) * ((2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)) / 100
def pct(part, total): return None if total <= 0 else rnd(Fraction(part * 100, total))
def mean(total, count): return None if count <= 0 else rnd(Fraction(total, count))
CUSTOMERS = [("CUST-1", 0), ("CUST-2", 0), ("CUST-3", 1), ("CUST-4", 0), ("CUST-5", 0), ("CUST-6", 0), ("cust-7", 0), ("CUST-8", 0)]  # 3 blocked, 6 quiet
RENTALS = {1: (1, M(1, 5)), 2: (1, M(2, 16)), 3: (2, M(1, 12)), 4: (4, M(2, 10)), 5: (7, M(3, 10)), 6: (3, M(1, 3))}  # rental -> (customer, returned_at)
# customer, rental, kind, cents, instant, method, note
EVENTS = [(1, 1, "deposit", 50000, M(1, 2), "", ""), (1, 1, "payment", 10000, M(1, 5), "Card", ""), (1, 1, "refund", 50000, M(1, 12), "", "Deposit refund on return"),
    (1, 1, "payment", 20000, M(1, 19), "card", ""), (1, None, "payment", 30000, M(2, 2), " Bank Transfer ", ""), (1, 2, "refund", 40000, M(2, 10), "", "deposit refund early"),  # negative lag
    (1, 2, "payment", 40000, M(2, 16), "card", ""), (1, 2, "refund", 5000, M(2, 20), "", "goodwill"), (2, 3, "payment", 999999, datetime(2025, 12, 31, 9, tzinfo=UTC), "cash", ""),
    (2, None, "payment", 1111, M(1, 1, 0), "cash", ""), (2, 3, "payment", 150000, M(1, 12), "cash", ""), (2, None, "refund", 10000, M(1, 20), "", "deposit refund"),  # start in; untied lag unmeasured
    (2, 3, "refund", 3000, M(2, 5), "", " deposit refund"), (2, 3, "writeoff", 25000, M(3, 1), "", ""), (2, 3, "payment", 10**12, M(3, 15), "cash", ""),  # leading space: ordinary refund
    (2, 3, "payment", 2222, M(4, 1, 0), "cash", ""), (3, 6, "deposit", 20000, M(1, 2), "", ""), (3, None, "payment", 4000, M(1, 3), "card", ""),  # exactly at a window end
    (3, 6, "refund", 20000, M(1, 20), "", "deposit refund"), (3, None, "payment", 6000, M(3, 29), "card", ""), (3, None, "payment", 8000, M(5, 30), "CARD ", ""),
    (4, 4, "deposit", 20000, M(2, 1), "", ""), (4, 4, "payment", 4999, M(2, 7), "visa", ""), (4, 4, "payment", 5000, M(2, 14), "amex", ""),
    (4, 4, "refund", 2000, M(2, 21), "", "Deposit refunds plural"), (4, 4, "refund", 15000, M(3, 20), "", "DEPOSIT REFUND late"),  # marker prefix still matches
    (5, None, "payment", 19999, M(1, 10), "", ""), (5, None, "payment", 20000, M(2, 24), "  ", ""), (5, None, "payment", 99999, M(4, 10), "cash", ""), (5, None, "payment", 100000, M(4, 11), "Cash", ""),
    (7, 5, "payment", 7000, M(2, 10), "card", ""), (7, 5, "payment", 7000, M(2, 10), "card", ""), (7, 5, "payment", 7000, M(3, 10), "card", ""), (7, 5, "writeoff", 7000, M(3, 11), "", ""),
    (8, None, "payment", 1000, M(1, 1), "card", ""), (8, None, "payment", 1000, M(2, 15, 9, 5, 46), "card", ""), (8, None, "payment", 1000, M(4, 1, 9, 11, 32), "card", "")]  # gaps 45d + 346s
def world(store):
    depot = insert_depot(store, "NORTH"); asset = insert_asset(store, "GEN-1", depot, insert_category(store, "POWER"))
    customers = {i: insert_customer(store, code, blocked=blocked) for i, (code, blocked) in enumerate(CUSTOMERS, 1)}
    for rid, (cust, returned) in RENTALS.items():
        out = stamp(returned - timedelta(days=3))
        with store.transaction() as conn:
            conn.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?)", (rid, customers[cust], out, stamp(returned), out))
            conn.execute("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)", (rid, asset))
            conn.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 'returned', 50000, ?)", (rid, rid, out, stamp(returned), stamp(returned), out))
    for cust, rental, kind, cents, at, method, note in EVENTS:
        store.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", (customers[cust], rental, kind, cents, method, note, stamp(at)))
    return store
def classify(kind, note):
    if kind == "refund" and note.lower().startswith("deposit refund"): return "deposit_refund"
    return "deposit_received" if kind == "deposit" else kind
def median(values):
    if not values: return None
    ordered = sorted(values); middle = len(ordered) // 2
    return float(ordered[middle]) if len(ordered) % 2 else float(Fraction(ordered[middle - 1] + ordered[middle], 2))
def median_days(seconds):
    if not seconds: return None
    ordered = sorted(seconds); middle = len(ordered) // 2
    return rnd(Fraction(ordered[middle], DAY) if len(ordered) % 2 else Fraction(ordered[middle - 1] + ordered[middle], 2 * DAY))
def lag(events):
    lags = [int((e[4] - RENTALS[e[1]][1]).total_seconds()) for e in events if classify(e[2], e[6]) == "deposit_refund" and e[1] is not None]
    unmeasured = sum(1 for e in events if classify(e[2], e[6]) == "deposit_refund" and e[1] is None)
    return {"measured_count": len(lags), "unmeasured_count": unmeasured, "mean_days": mean(sum(lags), len(lags) * DAY) if lags else None,
        "median_days": median_days(lags), "max_days": rnd(Fraction(max(lags), DAY)) if lags else None}, (Fraction(sum(lags), len(lags)) if lags else None)
def methods(payments, paid):
    counts, cents = Counter(), Counter()
    for e in payments:
        name = e[5].strip().lower() or "unspecified"; counts[name] += 1; cents[name] += e[3]
    return [{"method": name, "count": counts[name], "cents": cents[name], "share_percent": pct(cents[name], paid)} for name in sorted(cents, key=lambda n: (-cents[n], n))]
BUCKETS = [("under_50", 0, 5000), ("50_to_200", 5000, 20000), ("200_to_1000", 20000, 100000), ("over_1000", 100000, None)]
WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
def row(index, events):
    code, blocked = CUSTOMERS[index - 1]
    by_class = {name: [e for e in events if classify(e[2], e[6]) == name] for name in ("payment", "refund", "writeoff", "deposit_received", "deposit_refund")}
    payments = by_class["payment"]; amounts = [e[3] for e in payments]; paid = sum(amounts)
    total = {name: sum(e[3] for e in own) for name, own in by_class.items()}; instants = [e[4] for e in payments]
    gaps = [int((later - earlier).total_seconds()) for earlier, later in pairwise(instants)]; median_gap = median_days(gaps)
    active = len({t.strftime("%Y-%m") for t in instants}); weekday = Counter(t.weekday() for t in instants); weekend = weekday[5] + weekday[6]
    tied = [e for e in payments if e[1] is not None]; per_rental = Counter(e[1] for e in tied)
    instalments = sum(1 for count in per_rental.values() if count >= 2); lag_summary, mean_lag = lag(by_class["deposit_refund"])
    band = ("no_payments", "one_off", "occasional")[len(payments)] if len(payments) < 3 else "regular" if median_gap is not None and median_gap <= 45 else "sporadic"
    reasons = (["uses_writeoffs"] if by_class["writeoff"] else []) + (["refunded"] if by_class["refund"] else []) + (["untied_payments"] if len(tied) < len(payments) else []) + \
        (["instalment_payer"] if instalments else []) + (["weekend_payer"] if len(payments) >= 2 and weekend * 2 >= len(payments) else []) + \
        (["slow_deposit_refund"] if mean_lag is not None and mean_lag > 14 * DAY else []) + (["blocked"] if blocked else [])
    return {"customer_code": code, "customer_name": f"Customer {code}", "contact": "", "blocked": bool(blocked), "band": band, "reasons": reasons,
        "payment_count": len(payments), "paid_cents": paid, "mean_payment_cents": mean(paid, len(amounts)), "median_payment_cents": median(amounts),
        "smallest_payment_cents": min(amounts) if amounts else None, "largest_payment_cents": max(amounts) if amounts else None,
        "size_buckets": [{"bucket": name, "count": len(inside), "cents": sum(inside), "share_percent": pct(len(inside), len(amounts))}
            for name, low, high in BUCKETS for inside in [[a for a in amounts if a >= low and (high is None or a < high)]]],
        "methods": methods(payments, paid), "tied_payment_count": len(tied), "tied_cents": sum(e[3] for e in tied),
        "untied_payment_count": len(payments) - len(tied), "untied_cents": paid - sum(e[3] for e in tied), "rentals_paid": len(per_rental),
        "instalment_rentals": instalments, "max_payments_on_one_rental": max(per_rental.values(), default=0),
        "first_payment_at": stamp(instants[0]) if instants else None, "last_payment_at": stamp(instants[-1]) if instants else None,
        "mean_gap_days": mean(sum(gaps), len(gaps) * DAY) if gaps else None, "median_gap_days": median_gap, "active_months": active,
        "payments_per_active_month": mean(len(payments), active), "by_weekday": [{"weekday": n, "count": weekday[i]} for i, n in enumerate(WEEKDAYS)],
        "weekend_share_percent": pct(weekend, len(payments)), "refund_count": len(by_class["refund"]), "refunded_cents": total["refund"],
        "writeoff_count": len(by_class["writeoff"]), "writeoff_cents": total["writeoff"], "deposit_received_count": len(by_class["deposit_received"]),
        "deposit_received_cents": total["deposit_received"], "deposit_refund_count": len(by_class["deposit_refund"]), "deposit_refunded_cents": total["deposit_refund"],
        "deposit_refund_lag": lag_summary, "net_cash_cents": paid + total["deposit_received"] - total["refund"] - total["deposit_refund"],
        "net_settlement_cents": paid - total["refund"] + total["writeoff"]}
def model(start, end, customer=None, limit=None):
    selected = [i for i, (code, _) in enumerate(CUSTOMERS, 1) if customer is None or code == customer]
    events = {i: [e for _, e in sorted(enumerate(EVENTS), key=lambda p: (p[1][4], p[0])) if e[0] == i and start <= e[4] < end] for i in selected}
    rows = [row(i, events[i]) for i in selected]; rows.sort(key=lambda r: (-r["paid_cents"], r["customer_code"]))
    for rank, r in enumerate(rows, 1): r["rank"] = rank
    own = [e for i in selected for e in events[i]]; payments = [e for e in own if classify(e[2], e[6]) == "payment"]
    amounts = [e[3] for e in payments]; paid = sum(amounts)
    def class_total(name):
        members = [e for e in own if classify(e[2], e[6]) == name]; return len(members), sum(e[3] for e in members)
    refund_count, refunded = class_total("refund"); writeoff_count, written = class_total("writeoff")
    in_count, received = class_total("deposit_received"); out_count, returned = class_total("deposit_refund")
    weekday = Counter(e[4].weekday() for e in payments); weekend = weekday[5] + weekday[6]
    months, cursor = [], start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cursor < end:
        following = cursor.replace(year=cursor.year + 1, month=1) if cursor.month == 12 else cursor.replace(month=cursor.month + 1)
        low, high = max(cursor, start), min(following, end); inside = [e for e in own if low <= e[4] < high]
        def month_total(name, inside=inside): return sum(e[3] for e in inside if classify(e[2], e[6]) == name)
        months.append({"month": cursor.strftime("%Y-%m"), "starts_at": stamp(low), "ends_at": stamp(high),
            "payment_count": sum(1 for e in inside if classify(e[2], e[6]) == "payment"), "paid_cents": month_total("payment"),
            "refunded_cents": month_total("refund"), "writeoff_cents": month_total("writeoff"), "deposit_received_cents": month_total("deposit_received"),
            "deposit_refunded_cents": month_total("deposit_refund"), "net_cash_cents": month_total("payment") + month_total("deposit_received") - month_total("refund") - month_total("deposit_refund")})
        cursor = following
    bands = Counter(r["band"] for r in rows)
    return {"starts_at": stamp(start), "ends_at": stamp(end), "customers": rows[:limit] if limit is not None else rows,
        "totals": {"customer_count": len(rows), "customers_with_payments": sum(1 for r in rows if r["payment_count"]), "payment_count": len(payments),
            "paid_cents": paid, "mean_payment_cents": mean(paid, len(amounts)), "median_payment_cents": median(amounts),
            "refund_count": refund_count, "refunded_cents": refunded, "writeoff_count": writeoff_count, "writeoff_cents": written,
            "deposit_received_count": in_count, "deposit_received_cents": received, "deposit_refund_count": out_count, "deposit_refunded_cents": returned,
            "net_cash_cents": paid + received - refunded - returned, "net_settlement_cents": paid - refunded + written,
            "weekend_share_percent": pct(weekend, len(payments)), "deposit_refund_lag": lag(own)[0]},
        "by_band": [{"band": band, "count": bands[band]} for band in ("regular", "sporadic", "occasional", "one_off", "no_payments")],
        "by_method": methods(payments, paid), "by_weekday": [{"weekday": n, "count": weekday[i]} for i, n in enumerate(WEEKDAYS)], "by_month": months}
def test_seeded_sweep_exact_model(store: Store) -> None:
    world(store); before = audit_count(store); rng = random.Random(20260214)
    windows = [(M(1, 1, 0), M(4, 1, 0)), (BASE, M(6, 1, 0)), (M(2, 1, 0), M(3, 1, 0)), (M(3, 15, 0), M(3, 16, 0)), (M(4, 1, 0), M(4, 12, 0)),
               (M(1, 1, 0), M(1, 2, 0)), (datetime(2025, 12, 1, tzinfo=UTC), M(2, 1, 0)), (M(5, 1, 0), M(6, 1, 0))]
    for _ in range(160):
        start = BASE + timedelta(days=rng.randrange(150), hours=rng.choice((0, 9))); windows.append((start, start + timedelta(days=rng.randrange(1, 91))))
    seen: dict[str, Any] = {key: 0 for key in ("truncated", "filtered", "quiet", "slow", "weekend", "unmeasured", "writeoff", "custody", "empty", "instalment")}
    seen["bands"] = set(); seen["reasons"] = set()
    for index, (start, end) in enumerate(windows):
        customer = rng.choice((None, None, "CUST-1", "CUST-3", "CUST-6", "cust-7")); limit = rng.choice((None, 1, 3, 1000))
        if index < 8: customer = None; limit = 1  # fixed windows reach every state
        report = pb.payment_behaviour_report(store, start, end, customer_code=customer, limit=limit)
        assert report == model(start, end, customer, limit), (start, end, customer, limit)
        full = model(start, end, customer); t = report["totals"]
        for key, hit in (("truncated", len(report["customers"]) < len(full["customers"])), ("filtered", customer is not None),
                ("empty", not t["payment_count"]), ("quiet", any(r["band"] == "no_payments" for r in full["customers"])),
                ("slow", any("slow_deposit_refund" in r["reasons"] for r in full["customers"])),
                ("weekend", any("weekend_payer" in r["reasons"] for r in full["customers"])),
                ("instalment", any(r["instalment_rentals"] for r in full["customers"])), ("unmeasured", t["deposit_refund_lag"]["unmeasured_count"] > 0),
                ("writeoff", t["writeoff_count"] > 0), ("custody", t["deposit_received_count"] + t["deposit_refund_count"] > 0)): seen[key] += bool(hit)
        seen["bands"].update(b["band"] for b in report["by_band"] if b["count"])
        seen["reasons"].update(reason for r in full["customers"] for reason in r["reasons"])
    for key, count in seen.items():
        if key not in ("bands", "reasons"): assert count >= 3, (key, seen)
    assert seen["bands"] == {"regular", "sporadic", "occasional", "one_off", "no_payments"}
    assert seen["reasons"] == {"uses_writeoffs", "refunded", "untied_payments", "instalment_payer", "weekend_payer", "slow_deposit_refund", "blocked"}
    assert audit_count(store) == before  # reads write nothing
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = pb.payment_behaviour_report(store, M(1, 1, 0), M(4, 1, 0))
    assert empty["customers"] == [] and empty["totals"]["payment_count"] == 0 and empty["totals"]["mean_payment_cents"] is None
    assert empty["totals"]["weekend_share_percent"] is None and empty["totals"]["deposit_refund_lag"]["measured_count"] == 0
    assert all(b["count"] == 0 for b in empty["by_band"]) and pb.payment_behaviour_rows(empty) == []
    assert [m["paid_cents"] for m in empty["by_month"]] == [0, 0, 0]  # honest zeroes, no invented percent
    world(store); start, end = M(1, 1, 0), M(4, 1, 0); report = pb.payment_behaviour_report(store, start, end)
    assert report == model(start, end)
    assert next(r for r in report["customers"] if r["customer_code"] == "CUST-2")["paid_cents"] == 1111 + 150000 + 10**12  # start in, end/December out
    assert pb.payment_behaviour_report(store, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00") == report  # offset reproduces
    assert pb.payment_behaviour_report(store, start, end, limit=1000) == model(start, end, limit=1000)
    limited = pb.payment_behaviour_report(store, start, end, limit=1)
    assert len(limited["customers"]) == 1 and limited["totals"] == report["totals"]  # limit caps list, totals cover all
    filtered = pb.payment_behaviour_report(store, start, end, customer_code=" CUST-1 ")
    assert filtered == model(start, end, customer="CUST-1") and filtered["customers"][0]["rank"] == 1
    single = pb.customer_payment_behaviour(store, " CUST-1 ", start, end)
    assert single == {"starts_at": stamp(start), "ends_at": stamp(end), "customer": next(r for r in report["customers"] if r["customer_code"] == "CUST-1")}
    assert single["customer"]["rank"] == 2  # single keeps fleet rank, filter re-ranks
    quiet = pb.customer_payment_behaviour(store, "CUST-6", start, end)["customer"]
    assert quiet["band"] == "no_payments" and quiet["paid_cents"] == 0 and quiet["rank"] == 8
    wide = pb.payment_behaviour_report(store, BASE, M(6, 1, 0)); by_code = {r["customer_code"]: r for r in wide["customers"]}
    assert by_code["CUST-5"]["band"] == "regular" and by_code["CUST-5"]["median_gap_days"] == 45.0  # exact 45-day median
    assert by_code["CUST-8"]["band"] == "regular" and by_code["CUST-8"]["median_gap_days"] == 45.0  # exact gap over 45, rounded
    assert by_code["CUST-3"]["band"] == "sporadic" and by_code["CUST-3"]["median_gap_days"] == 73.5
    keys = ("rank customer_code band payment_count paid_cents mean_payment_cents median_payment_cents median_gap_days "
            "weekend_share_percent refunded_cents writeoff_cents deposit_refunded_cents net_cash_cents net_settlement_cents").split()
    assert pb.payment_behaviour_rows(report) == [{**{k: r[k] for k in keys}, "reasons": ",".join(r["reasons"])} for r in report["customers"]]
    for foreign in ({}, [], None, {"customers": "x"}, {"customers": [{"nope": 1}]}, {"customers": [[]]}):
        with raises_code(ValidationError, "bad_report"): pb.payment_behaviour_rows(foreign)  # type: ignore
    # precedence: start, end, window order, limit, month cap, customer shape, existence
    for args, kwargs, error, code in ((("junk", end), {"limit": 0}, ValidationError, "bad_time"), ((start, "junk"), {"limit": 0}, ValidationError, "bad_time"),
            ((end, start), {"limit": 0}, ValidationError, "bad_window"), ((start, datetime(2080, 1, 1, tzinfo=UTC)), {"limit": 0}, ValidationError, "bad_int"),
            ((start, datetime(2080, 1, 1, tzinfo=UTC)), {"customer_code": "NOPE"}, ValidationError, "bad_window"),
            ((start, end), {"limit": 0, "customer_code": "NOPE"}, ValidationError, "bad_int"), ((start, end), {"customer_code": "not a code!"}, ValidationError, "bad_code"),
            ((start, end), {"customer_code": "CUST-7"}, NotFoundError, "customer_not_found")):
        with raises_code(error, code): pb.payment_behaviour_report(store, *args, **kwargs)  # type: ignore
    with raises_code(ValidationError, "bad_code"): pb.customer_payment_behaviour(store, "not a code!", end, start)  # single: code before window
    with raises_code(NotFoundError, "customer_not_found"): pb.customer_payment_behaviour(store, "NOPE", start, end)
    for bad_limit in (0, -1, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"): pb.payment_behaviour_report(store, start, end, limit=bad_limit)  # type: ignore
    for bad in ("2026-02-01T09:00:00.500Z", "2026-02-01T09:00:00", "2026-02-01", "", "x" * 5000, "2026.02.04", 20260201,
                datetime(2026, 2, 1), datetime(2026, 2, 1, 9, 0, 0, 500000, tzinfo=UTC),
                *(datetime(2026, 2, 1, tzinfo=t()) for t in (OffsetlessTz, BrokenTz, WideTz))):
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught: pb.payment_behaviour_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys); opened = Store.open(db)
    cust = int(opened.fetch_one("SELECT id FROM customers", ())["id"])  # type: ignore
    for kind, cents, at, method, note in (("deposit", 50000, M(2, 2), "", ""), ("payment", 12345, M(2, 5), "Card", ""),
            ("payment", 7655, M(2, 12), "cash", ""), ("refund", 50000, M(2, 20), "", "deposit refund")):
        opened.connection.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, note, created_at) VALUES (?, NULL, ?, ?, ?, ?, ?)", (cust, kind, cents, method, note, stamp(at)))
    expected = pb.payment_behaviour_report(opened, M(2, 1, 0), M(3, 1, 0)); opened.close()
    assert expected["totals"]["paid_cents"] == 20000 and expected["totals"]["deposit_refund_lag"]["unmeasured_count"] == 1
    window = "--from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z".split()
    code, payload = run_cli_json(db, capsys, "report", "payment-behaviour", *window); assert code == 0 and payload == expected
    code, rows = run_cli_json(db, capsys, "report", "payment-behaviour-rows", *window, "--customer", "CUST-1", "--limit", "1")
    assert code == 0 and rows == pb.payment_behaviour_rows(expected)
    for extra, error, status in ((("--limit", "0"), "bad_int", 2), (("--customer", "NOPE"), "customer_not_found", 1)):
        code, payload = run_cli_json(db, capsys, "report", "payment-behaviour", *window, *extra)
        assert code == status and payload["error"] == error
    code, payload = run_cli_json(db, capsys, "report", "payment-behaviour", "--from", "2026-03-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and payload["error"] == "bad_window"  # reversed window
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "payment-behaviour", "--from", "junk", "--to", "2026-03-01T00:00:00Z")
    assert caught.value.code == 2
