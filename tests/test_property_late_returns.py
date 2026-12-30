"""Property late returns: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702, SIM905 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_asset,
    insert_category, insert_charge, insert_customer, insert_depot, raises_code,
    run_cli_json, seed_cli)
from kitward import late_return_analytics as late; from kitward.store import Store
from kitward.errors import NotFoundError, ValidationError
UTC = timezone.utc; BASE = datetime(2026, 1, 1, tzinfo=UTC); GRACE = 7200
def M(m, d, h=9, mi=0, s=0): return datetime(2026, m, d, h, mi, s, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rnd(fr):  # exact fraction to 2dp, half away from zero
    scaled = abs(fr * 100)
    return (-1 if fr < 0 else 1) * ((2 * scaled.numerator + scaled.denominator)
                                    // (2 * scaled.denominator)) / 100
def pct(part, total): return None if total <= 0 else rnd(Fraction(part * 100, total))
ASSETS = {"GEN-1": ("NORTH", "POWER"), "DRILL-1": ("NORTH", "LIFT"), "SAW-1": ("SOUTH", "LIFT"),
          "VAN-1": ("SOUTH", "POWER"), "OLD-1": ("EAST", "POWER")}
# customer, lines (asset, rate), due, returned (None = still out), charges
RENTALS = [  # early, inside grace, 1 day, part waived, grace end exact
    (1, [("GEN-1", 10000)], M(1, 5), M(1, 5, 8), []), (1, [("GEN-1", 10000)], M(1, 10), M(1, 10, 10, 30), []),
    (1, [("GEN-1", 10000)], M(1, 15), M(1, 16, 11), [("late", 10000)]),
    (1, [("SAW-1", 5000)], M(1, 20), M(1, 23, 12), [("late", 15000)]),
    (2, [("GEN-1", 10000), ("DRILL-1", 3000)], M(2, 2), M(2, 2, 11), []),
    (2, [("SAW-1", 5000)], M(2, 10), M(2, 11, 11, 0, 1),
     [("late", 12000), ("rental", 5000)]),  # extra by hand; rental charge ignored
    (3, [("SAW-1", 5000)], M(2, 15), M(3, 5), [("late", 99999)]),  # 18 days
    (2, [("GEN-1", 10000)], datetime(2025, 12, 31, 9, tzinfo=UTC), M(1, 1, 0),
     [("late", 10000)]),  # returned exactly at a window start
    (3, [("GEN-1", 10000)], M(2, 25), None, []), (1, [("GEN-1", 10000)], M(3, 5), None, []),
    (1, [("GEN-1", 10000)], M(2, 27), M(3, 1, 0), [("late", 20000)]),  # at window end
    (4, [], M(2, 5), M(2, 9), [("late", 7000)]),  # line-less: unattributed
    (4, [("VAN-1", 7000), ("OLD-1", 1000)], M(3, 10), M(3, 20, 10),
     [("late", 80000), ("late", -5000)]),  # credit against the late fee
    (2, [("DRILL-1", 3000)], M(3, 12), M(3, 12), [("late", 500)]),  # on time, charged
    (4, [("GEN-1", 10000)], M(4, 1), M(4, 8, 11, 0, 1), [("late", 80000)]),  # 8 days
    (3, [("DRILL-1", 3000)], M(4, 2), None, []), (4, [("SAW-1", 5000)], M(1, 25), M(1, 28), []),
    (2, [("VAN-1", 7000)], M(3, 1, 0), None, []),  # due exactly at a window end
    (3, [("DRILL-1", 3000)], M(2, 20), M(2, 20, 11, 0, 1), [("late", 3000)]),  # grace + 1s
    (4, [("OLD-1", 1000)], M(3, 15), M(3, 15, 9, 0, 1), [])]  # one second late
def rental(store, rid, cust, lines, due, returned):
    out = stamp(due - timedelta(days=7)); status = "returned" if returned else "out"
    with store.transaction() as conn:
        conn.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, "
            "status, created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?)",
            (rid, cust, out, stamp(due), stamp(due)))
        conn.executemany("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, ?, 50000)", [(rid, asset, rate) for asset, rate in lines])
        conn.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 50000, ?)", (rid, rid, out, stamp(due),
            stamp(returned) if returned else None, status, stamp(due)))
def world(store):
    depots = {c: insert_depot(store, c, active=c != "EAST") for c in "NORTH SOUTH EAST".split()}
    cats = {c: insert_category(store, c) for c in "POWER LIFT EMPTYCAT".split()}  # EAST inactive
    assets = {code: insert_asset(store, code, depots[d], cats[c]) for code, (d, c) in ASSETS.items()}
    customers = {i: insert_customer(store, f"CUST-{i}", blocked=int(i == 3)) for i in range(1, 6)}
    for rid, (cust, lines, due, returned, charges) in enumerate(RENTALS, 1):
        rental(store, rid, customers[cust], [(assets[c], r) for c, r in lines], due, returned)
        for kind, amount in charges: insert_charge(store, rid, kind, amount, stamp(returned or due))
    return store
def days_over(due, at):  # billable days past due plus grace, rounded up
    over = int((at - due).total_seconds()) - GRACE; return 0 if over <= 0 else (over + 86399) // 86400
def entry(rid, cust, lines, due, returned, charges):
    ordered = sorted(lines, key=lambda line: (ASSETS[line[0]][0], line[0])); days = days_over(due, returned)
    return {"rental_id": rid, "customer_code": f"CUST-{cust}", "due_at": due, "returned_at": returned,
        "late_seconds": max(0, int((returned - due).total_seconds())), "late_days": days,
        "early_seconds": max(0, int((due - returned).total_seconds())), "late": days > 0,
        "within_grace": days == 0 and returned > due,
        "late_expected_cents": days * sum(rate for _, rate in lines),
        "late_charged_cents": sum(a for kind, a in charges if kind == "late"),
        "depot_code": ASSETS[ordered[0][0]][0] if ordered else None, "asset_codes": [c for c, _ in ordered],
        "category_code": ASSETS[ordered[0][0]][1] if ordered else None}
def summarise(entries):
    late_ = [e for e in entries if e["late"]]; seconds = sorted(e["late_seconds"] for e in late_)
    middle = len(seconds) // 2
    median = None if not seconds else float(seconds[middle]) if len(seconds) % 2 else \
        float(Fraction(seconds[middle - 1] + seconds[middle], 2))
    return {"returned_count": len(entries), "late_count": len(late_),
        "on_time_count": len(entries) - len(late_), "late_rate_percent": pct(len(late_), len(entries)),
        "within_grace_count": sum(e["within_grace"] for e in entries),
        "total_late_days": sum(e["late_days"] for e in entries),
        "total_late_seconds": sum(e["late_seconds"] for e in entries), "median_late_seconds": median,
        "mean_late_seconds": None if not late_ else rnd(Fraction(sum(seconds), len(late_))),
        "max_late_seconds": max(seconds, default=None),
        "max_late_days": max((e["late_days"] for e in late_), default=None),
        "late_charged_cents": sum(e["late_charged_cents"] for e in entries),
        "late_expected_cents": sum(e["late_expected_cents"] for e in entries),
        "late_variance_cents": sum(e["late_charged_cents"] - e["late_expected_cents"] for e in entries)}
def grouped(entries, key):
    groups: dict[str, list] = {}
    for e in entries: groups.setdefault(e[key] or "unattributed", []).append(e)
    return [{key: name, **summarise(groups[name])} for name in sorted(groups)]
BUCKETS = [("on_time", 0, 1), ("days_1", 1, 2), ("days_2_to_3", 2, 4), ("days_4_to_7", 4, 8),
           ("days_8_to_14", 8, 15), ("days_15_plus", 15, None)]
def model(start, end, customer=None, depot=None, category=None, limit=None):
    entries = [entry(rid, *rest) for rid, rest in enumerate(RENTALS, 1)
               if rest[3] is not None and start <= rest[3] < end]
    for value, key in ((customer, "customer_code"), (depot, "depot_code"), (category, "category_code")):
        if value: entries = [e for e in entries if e[key] == value]
    totals = {**summarise(entries), "early_count": sum(e["early_seconds"] > 0 for e in entries),
        "unattributed_rentals": sum(e["depot_code"] is None for e in entries),
        "total_early_seconds": sum(e["early_seconds"] for e in entries)}
    buckets = []
    for name, low, high in BUCKETS:
        members = [e for e in entries if low <= e["late_days"] and (high is None or e["late_days"] < high)]
        buckets.append({"bucket": name, "returned_count": len(members),
            "share_percent": pct(len(members), len(entries)),
            "total_late_days": sum(e["late_days"] for e in members),
            "late_charged_cents": sum(e["late_charged_cents"] for e in members)})
    by_customer = [{"customer_code": code, "customer_name": f"Customer {code}", "customer_contact": "",
        "blocked": code == "CUST-3", **summarise([e for e in entries if e["customer_code"] == code])}
        for code in sorted({e["customer_code"] for e in entries})]
    by_customer.sort(key=lambda r: (-r["late_count"], -r["total_late_days"], r["customer_code"]))
    repeat = [{"customer_code": r["customer_code"], "late_count": r["late_count"],
        "total_late_days": r["total_late_days"], "late_charged_cents": r["late_charged_cents"]}
        for r in by_customer if r["late_count"] >= 2]
    months, cursor = [], start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cursor < end:
        following = cursor.replace(year=cursor.year + 1, month=1) if cursor.month == 12 else cursor.replace(month=cursor.month + 1)
        low, high = max(cursor, start), min(following, end)
        months.append({"month": cursor.strftime("%Y-%m"), "starts_at": stamp(low), "ends_at": stamp(high),
            **summarise([e for e in entries if low <= e["returned_at"] < high])}); cursor = following
    weekdays = "monday tuesday wednesday thursday friday saturday sunday".split()
    worst = sorted((e for e in entries if e["late"]), key=lambda e: (-e["late_seconds"], e["rental_id"]))[:10]
    overdue = [{"rental_id": rid, "customer_code": f"CUST-{cust}", "due_at": stamp(due),
        "overdue_seconds": int((end - due).total_seconds()), "late_days": days_over(due, end)}
        for rid, (cust, _, due, returned, _) in enumerate(RENTALS, 1) if returned is None and due < end]
    overdue.sort(key=lambda r: (r["due_at"], r["rental_id"]))
    return {"starts_at": stamp(start), "ends_at": stamp(end), "grace_seconds": GRACE,
        "filters": {"customer_code": customer, "depot_code": depot, "category_code": category},
        "totals": totals, "buckets": buckets, "customer_count": len(by_customer),
        "by_customer": by_customer[:limit] if limit else by_customer, "repeat_offenders": repeat,
        "repeat_offender_count": len(repeat), "by_depot": grouped(entries, "depot_code"),
        "by_category": grouped(entries, "category_code"), "by_month": months,
        "by_weekday": [{"weekday": name, **summarise([e for e in entries
            if e["returned_at"].weekday() == i])} for i, name in enumerate(weekdays)],
        "worst_returns": [{"rental_id": e["rental_id"], "customer_code": e["customer_code"],
            "asset_codes": e["asset_codes"], "due_at": stamp(e["due_at"]),
            "returned_at": stamp(e["returned_at"]), "late_seconds": e["late_seconds"],
            "late_days": e["late_days"], "late_charged_cents": e["late_charged_cents"],
            "late_expected_cents": e["late_expected_cents"]} for e in worst],
        "still_out_overdue": {"as_of": stamp(end), "count": len(overdue), "rentals": overdue,
            "billable_count": sum(r["late_days"] > 0 for r in overdue),
            "total_overdue_seconds": sum(r["overdue_seconds"] for r in overdue),
            "max_overdue_seconds": max((r["overdue_seconds"] for r in overdue), default=None)}}
def test_seeded_sweep_exact_model(store: Store) -> None:
    world(store); before = audit_count(store); rng = random.Random(20260214)
    windows = [(M(1, 1, 0), M(3, 1, 0)), (M(2, 1, 0), M(3, 1, 0)), (BASE, M(5, 1, 0)),
               (M(4, 1, 0), M(4, 3, 0)), (M(3, 20, 0), M(3, 21, 0)), (M(4, 1, 0), M(4, 2, 10)),
               (M(2, 24, 0), M(2, 25, 10)), (M(3, 4, 0), M(3, 5, 10))]
    for _ in range(160):
        start = BASE + timedelta(days=rng.randrange(110), hours=rng.choice((0, 9)))
        windows.append((start, start + timedelta(days=rng.randrange(1, 61))))
    seen: dict[str, Any] = {key: 0 for key in ("truncated", "unattributed", "repeat",
        "billable", "grace_out", "early", "within_grace", "waived", "extra", "empty")}; seen["buckets"] = set()
    for index, (start, end) in enumerate(windows):
        customer = rng.choice((None, None, "CUST-1", "CUST-3", "CUST-5"))
        depot = rng.choice((None, None, "NORTH", "SOUTH", "EAST"))
        category = rng.choice((None, None, "POWER", "LIFT", "EMPTYCAT"))
        limit = rng.choice((None, 1, 2, 1000))
        if index < 8: customer = depot = category = None; limit = 1  # fixed: every state
        report = late.late_return_report(store, start, end, customer_code=customer,
            depot_code=depot, category_code=category, limit=limit)
        assert report == model(start, end, customer, depot, category, limit), \
            (start, end, customer, depot, category, limit)
        t, o = report["totals"], report["still_out_overdue"]
        for key, hit in (("truncated", len(report["by_customer"]) < report["customer_count"]),
                ("unattributed", t["unattributed_rentals"] > 0), ("early", t["early_count"] > 0),
                ("repeat", report["repeat_offender_count"] > 0), ("billable", o["billable_count"]),
                ("grace_out", o["count"] > o["billable_count"]), ("empty", not t["returned_count"]),
                ("within_grace", t["within_grace_count"] > 0), ("waived", t["late_variance_cents"] < 0),
                ("extra", t["late_variance_cents"] > 0)): seen[key] += bool(hit)
        seen["buckets"].update(b["bucket"] for b in report["buckets"] if b["returned_count"])
    for key, count in seen.items():
        if key != "buckets": assert count >= 3, (key, seen)  # sweep reached every state
    assert seen["buckets"] == {name for name, _, _ in BUCKETS}; assert audit_count(store) == before
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = late.late_return_report(store, M(2, 1, 0), M(3, 1, 0))
    assert empty["totals"]["returned_count"] == 0 and empty["by_customer"] == []
    assert empty["totals"]["late_rate_percent"] is None and late.late_return_rows(empty) == []
    assert empty["still_out_overdue"]["count"] == 0  # empty store: honest zeroes, no percent
    world(store); start, end = M(1, 1, 0), M(3, 1, 0); report = late.late_return_report(store, start, end)
    assert report == model(start, end)  # start return in, end return out (half-open)
    assert late.late_return_report(store, "2026-01-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00") == report
    assert late.late_return_report(store, start, end, limit=1000) == model(start, end, limit=1000)
    assert late.late_return_report(store, start, end, customer_code=" CUST-1 ") == \
        model(start, end, customer="CUST-1")  # padded filter cleaned and echoed cleaned
    keys = ("customer_code returned_count late_count late_rate_percent total_late_days "
            "max_late_seconds late_charged_cents late_expected_cents late_variance_cents").split()
    assert late.late_return_rows(report) == [{k: r[k] for k in keys} for r in report["by_customer"]]
    for foreign in ({}, [], None, {"by_customer": "x"}, {"by_customer": [{"nope": 1}]}):
        with raises_code(ValidationError, "bad_report"): late.late_return_rows(foreign)  # type: ignore
    single = late.customer_late_returns(store, " CUST-1 ", start, end)
    assert single == {"starts_at": stamp(start), "ends_at": stamp(end),
        **model(start, end, customer="CUST-1")["by_customer"][0]}
    quiet = late.customer_late_returns(store, "CUST-5", start, end)  # known, no returns
    assert quiet["returned_count"] == 0 and quiet["late_rate_percent"] is None
    assert quiet["customer_name"] == "Customer CUST-5" and quiet["blocked"] is False
    blocked = late.customer_late_returns(store, "CUST-3", start, M(5, 1, 0)); assert blocked["blocked"] is True and blocked["late_count"] == 2
    # precedence: start, end, window order, month cap, limit, customer, depot, category
    for args, kwargs, error, code in ((("junk", end), {"limit": 0}, ValidationError, "bad_time"),
            ((start, "junk"), {"limit": 0}, ValidationError, "bad_time"),
            ((end, start), {"limit": 0}, ValidationError, "bad_window"),
            ((start, datetime(2080, 1, 1, tzinfo=UTC)), {"limit": 0}, ValidationError, "bad_window"),
            ((start, end), {"limit": 0, "customer_code": "NOPE"}, ValidationError, "bad_int"),
            ((start, end), {"customer_code": "NOPE", "depot_code": "NOPE"}, NotFoundError, "customer_not_found"),
            ((start, end), {"depot_code": "NOPE", "category_code": "NOPE"}, NotFoundError, "depot_not_found"),
            ((start, end), {"category_code": "NOPE"}, NotFoundError, "category_not_found"),
            ((start, end), {"customer_code": "not a code!"}, ValidationError, "bad_code")):
        with raises_code(error, code): late.late_return_report(store, *args, **kwargs)  # type: ignore
    for bad_limit in (0, -1, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            late.late_return_report(store, start, end, limit=bad_limit)  # type: ignore
    for bad in ("2026-02-01T09:00:00.500Z", "2026-02-01T09:00:00", "2026-02-01", "", "x" * 5000,
                20260201, datetime(2026, 2, 1), datetime(2026, 2, 1, 9, 0, 0, 500000, tzinfo=UTC),
                *(datetime(2026, 2, 1, tzinfo=t()) for t in (OffsetlessTz, BrokenTz, WideTz))):
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught:
                late.late_return_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    with raises_code(NotFoundError, "customer_not_found"): late.customer_late_returns(store, "NOPE", start, end)
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys); opened = Store.open(db)
    cust = int(opened.fetch_one("SELECT id FROM customers", ())["id"])  # type: ignore
    asset = int(opened.fetch_one("SELECT id FROM assets", ())["id"])  # type: ignore
    rental(opened, 900, cust, [(asset, 10000)], M(2, 9), M(2, 12, 12))
    insert_charge(opened, 900, "late", 25000, stamp(M(2, 12, 12)))
    rental(opened, 901, cust, [], M(2, 20), M(2, 24)); rental(opened, 902, cust, [(asset, 10000)], M(2, 25), None)
    expected = late.late_return_report(opened, M(2, 1, 0), M(3, 1, 0)); opened.close()
    assert expected["totals"]["returned_count"] == 2 and expected["totals"]["unattributed_rentals"] == 1
    window = "--from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z".split()
    code, payload = run_cli_json(db, capsys, "report", "late-returns", *window)
    assert code == 0 and payload == expected
    code, rows = run_cli_json(db, capsys, "report", "late-return-rows", *window, "--customer", "CUST-1", "--limit", "1")
    assert code == 0 and rows == late.late_return_rows(expected)
    for extra, error, status in ((("--limit", "0"), "bad_int", 2), (("--depot", "NOPE"), "depot_not_found", 1),
            (("--customer", "NOPE"), "customer_not_found", 1)):
        code, payload = run_cli_json(db, capsys, "report", "late-returns", *window, *extra)
        assert code == status and payload["error"] == error
    code, payload = run_cli_json(db, capsys, "report", "late-returns", "--from", "2026-03-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and payload["error"] == "bad_window"  # reversed window
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "late-returns", "--from", "junk", "--to", "2026-03-01T00:00:00Z")
    assert caught.value.code == 2
