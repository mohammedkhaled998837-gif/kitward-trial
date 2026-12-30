"""Property segments: exact RFM model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702, SIM905, B905 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_charge,
    insert_customer, raises_code, run_cli_json, seed_cli)
from kitward import customer_segments as seg
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def M(m, d, h=9): return datetime(2026, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rnd(fr):  # exact fraction to 2dp, half away from zero
    scaled = abs(fr * 100)
    return (-1 if fr < 0 else 1) * ((2 * scaled.numerator + scaled.denominator)
                                    // (2 * scaled.denominator)) / 100
CUSTOMERS = [("ALPHA-1", 0), ("BRAVO-1", 0), ("CHARLIE-1", 1), ("DELTA-1", 0),
             ("ECHO-1", 0), ("FOXTROT-1", 0), ("golf-1", 0), ("HOTEL-1", 0), ("INDIA-1", 0)]
# rid, customer index, checked out, returned (None = still out), (kind, amount, recorded) charges
RENTALS = [(1, 0, M(1, 5), M(1, 7), [("rental", 50001, M(1, 5))]),
    (2, 0, M(2, 3), M(2, 5), [("rental", 40000, M(2, 3))]),
    (3, 0, M(3, 3), M(3, 5), [("rental", 40000, M(3, 3)), ("damage", -1, M(3, 6))]),
    (4, 0, M(4, 3), M(4, 5), [("rental", 40000, M(4, 3))]),
    (5, 0, M(5, 3), M(5, 5), [("rental", 40000, M(5, 3))]),
    (6, 0, M(6, 23), M(6, 25), [("rental", 60000, M(6, 23)), ("late", 12345, M(7, 5))]),
    (7, 1, M(3, 10), M(3, 12), [("rental", 30000, M(3, 10))]),
    (8, 1, M(4, 10), M(4, 12), [("rental", 30000, M(4, 10))]),
    (9, 1, M(5, 10), M(5, 12), [("rental", 30000, M(5, 10))]),
    (10, 1, M(6, 18), M(6, 20), [("rental", 30001, M(6, 18))]),
    (11, 2, M(1, 10), M(1, 12), [("rental", 90000, M(1, 10))]),
    (12, 2, M(2, 10), M(2, 12), [("rental", 90000, M(2, 10))]),
    (13, 2, M(3, 13), M(3, 15), [("rental", 20000, M(3, 13)), ("cleaning", 0, M(3, 15))]),
    (14, 3, M(6, 1), M(6, 3), [("rental", 10000, M(6, 1))]),
    (15, 3, M(6, 26), M(6, 28), [("rental", 5000, M(6, 26)), ("damage", -20001, M(6, 28))]),
    (16, 5, M(6, 29), None, [("rental", 7000, M(6, 29))]),
    (17, 6, M(4, 13), M(4, 15), [("rental", 10000, M(4, 13))]),
    (18, 6, M(5, 13), M(5, 15), [("rental", 10000, M(5, 13))]),
    (19, 7, M(4, 13), M(4, 15), [("rental", 10000, M(4, 13))]),
    (20, 7, M(5, 13), M(5, 15), [("rental", 10000, M(5, 13))]),
    (21, 8, M(7, 10), M(7, 12), [("rental", 99999, M(7, 10))])]
SEGMENTS = ("champions loyal potential_loyalists new_customers need_attention promising "
            "at_risk cant_lose about_to_sleep lost never_rented").split()
def world(store):
    from conftest import insert_returned_rental
    ids = [insert_customer(store, code, blocked=blocked) for code, blocked in CUSTOMERS]
    for rid, cust, out, back, charges in RENTALS:
        if back is not None:
            insert_returned_rental(store, rid, ids[cust], [], checked_out_at=stamp(out),
                                   due_at=stamp(back), deposit_held_cents=0)
        else:
            store.connection.execute(
                "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
                "quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, 'fulfilled', "
                "7000, 0, ?)", (rid, ids[cust], stamp(out), stamp(out + timedelta(days=7)),
                                stamp(out)))
            store.connection.execute(
                "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
                "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, NULL, 'out', 0, ?)",
                (rid, rid, stamp(out), stamp(out + timedelta(days=7)), stamp(out)))
        for kind, amount, at in charges: insert_charge(store, rid, kind, amount, stamp(at))
def scores(values, lower):
    if len(values) == 1: return [3]
    out = []
    for value in values:
        worse = sum(1 for o in values if o > value) if lower else sum(1 for o in values if o < value)
        ties = sum(1 for o in values if o == value)
        scaled = 4 * (Fraction(worse) + Fraction(ties - 1, 2)) / (len(values) - 1)
        out.append(1 + min(4, scaled.numerator // scaled.denominator))
    return out
def segment_name(r, f, m):
    if r >= 4 and f >= 4: return "champions"
    if r == 3 and f >= 4: return "loyal"
    if r >= 4 and f >= 2: return "potential_loyalists"
    if r >= 4: return "new_customers"
    if r == 3 and f == 3: return "need_attention"
    if r == 3: return "promising"
    if r == 1 and f >= 4 and m >= 4: return "cant_lose"
    if f >= 3: return "at_risk"
    if r == 2: return "about_to_sleep"
    return "lost"
def percent(part, total): return None if total <= 0 else rnd(Fraction(part * 100, total))
def model(moment, limit=None):
    raw = []
    for index, (code, blocked) in enumerate(CUSTOMERS):
        rentals = [r for r in RENTALS if r[1] == index and r[2] <= moment]
        done = [r for r in rentals if r[3] is not None and r[3] <= moment]
        raw.append({"customer_code": code, "name": f"Customer {code}", "contact": "",
                    "blocked": bool(blocked), "completed_rentals": len(done),
                    "last_returned_at": stamp(max(r[3] for r in done)) if done else None,
                    "monetary_cents": sum(a for r in rentals for _k, a, at in r[4] if at <= moment),
                    "_days": (int((moment - max(r[3] for r in done)).total_seconds()) // 86400
                              if done else None)})
    rated = [r for r in raw if r["completed_rentals"] > 0]
    axes = [scores([r["_days"] for r in rated], True),
            scores([r["completed_rentals"] for r in rated], False),
            scores([r["monetary_cents"] for r in rated], False)] if rated else [[], [], []]
    for row, r_s, f_s, m_s in zip(rated, *axes):
        row.update(recency_days=row["_days"], recency_score=r_s, frequency_score=f_s,
                   monetary_score=m_s, rfm_cell=f"{r_s}{f_s}{m_s}", rfm_total=r_s + f_s + m_s,
                   segment=segment_name(r_s, f_s, m_s), high_value=m_s >= 4,
                   average_rental_cents=rnd(Fraction(row["monetary_cents"],
                                                     row["completed_rentals"])))
    for row in raw:
        if row["completed_rentals"] == 0:
            row.update(recency_days=None, recency_score=None, frequency_score=None,
                       monetary_score=None, rfm_cell=None, rfm_total=None,
                       segment="never_rented", high_value=False, average_rental_cents=None)
        del row["_days"]
    raw.sort(key=lambda r: (r["rfm_total"] is None, -(r["rfm_total"] or 0),
                            -r["monetary_cents"], r["customer_code"]))
    for rank, row in enumerate(raw, 1): row["rank"] = rank if row["rfm_total"] is not None else None
    rated = [r for r in raw if r["segment"] != "never_rented"]
    rated_money = sum(r["monetary_cents"] for r in rated); summary = []
    for name in SEGMENTS:
        members = [r for r in raw if r["segment"] == name]
        money = sum(r["monetary_cents"] for r in members); never = name == "never_rented"
        summary.append({"segment": name, "customer_count": len(members),
            "customer_share_percent": None if never else percent(len(members), len(rated)),
            "monetary_cents": money,
            "monetary_share_percent": None if never else percent(money, rated_money),
            "completed_rentals": sum(r["completed_rentals"] for r in members),
            "average_recency_days": (rnd(Fraction(sum(r["recency_days"] for r in members),
                len(members))) if members and not never else None),
            "average_frequency": (rnd(Fraction(sum(r["completed_rentals"] for r in members),
                len(members))) if members and not never else None),
            "customer_codes": [r["customer_code"] for r in members]})
    counts = {name: sum(1 for r in raw if r["segment"] == name) for name in SEGMENTS}
    return {"as_of": stamp(moment), "customers": raw[:limit] if limit else raw,
            "segments": summary,
            "totals": {"customer_count": len(raw), "rated_customer_count": len(rated),
                "never_rented_count": counts["never_rented"],
                "completed_rentals": sum(r["completed_rentals"] for r in raw),
                "monetary_cents": sum(r["monetary_cents"] for r in raw),
                "rated_monetary_cents": rated_money, "champions_count": counts["champions"],
                "at_risk_count": counts["at_risk"], "cant_lose_count": counts["cant_lose"],
                "high_value_count": sum(1 for r in rated if r["high_value"]),
                "segment_counts": counts}}
def test_seeded_sweep_exact_model(store: Store) -> None:
    world(store); before = audit_count(store); rng = random.Random(20261227)
    fixed = [M(1, 1), M(1, 7), M(1, 7, 8), M(6, 25), M(6, 30), M(7, 1), M(7, 12), M(7, 15)]
    moments = fixed + [M(1, 1) + timedelta(days=rng.randrange(0, 196),
                                            hours=rng.randrange(0, 24)) for _ in range(160)]
    seen = {"segments": set(), "truncated": 0, "never": 0, "negative": 0, "high": 0,
            "champions": 0, "empty_rated": 0, "tie_cell": 0}
    for index, moment in enumerate(moments):
        limit = (None, 1, 2, 3, 1000)[index % 5]
        report = seg.segment_report(store, as_of=moment, limit=limit)
        assert report == model(moment, limit), (moment, limit)
        full = model(moment); rows = full["customers"]
        seen["segments"].update(r["segment"] for r in rows)
        seen["truncated"] += limit is not None and len(rows) > limit
        seen["never"] += full["totals"]["never_rented_count"] > 0
        seen["negative"] += any(r["monetary_cents"] < 0 and r["rfm_total"] is not None for r in rows)
        seen["high"] += full["totals"]["high_value_count"] > 0
        seen["champions"] += full["totals"]["champions_count"] > 0
        seen["empty_rated"] += full["totals"]["rated_customer_count"] == 0
        cells = [r["rfm_cell"] for r in rows if r["rfm_cell"]]
        seen["tie_cell"] += len(cells) != len(set(cells))
    assert len(seen["segments"]) >= 6, seen
    for key in ("truncated", "never", "negative", "high", "champions", "tie_cell"):
        assert seen[key] >= 3, (key, seen)
    assert seen["empty_rated"] >= 1 and audit_count(store) == before
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = seg.segment_report(store, as_of=M(7, 1))
    assert empty["customers"] == [] and seg.segment_rows(empty) == []
    assert empty["totals"]["customer_count"] == 0
    assert empty["totals"]["rated_monetary_cents"] == 0
    assert all(s["customer_count"] == 0 and s["customer_share_percent"] is None
               and s["monetary_share_percent"] is None for s in empty["segments"])
    world(store); moment = M(7, 1); report = seg.segment_report(store, as_of=moment)
    assert report == model(moment)
    assert seg.segment_report(store, as_of="2026-07-01T11:00:00+02:00") == report
    assert seg.segment_report(store, as_of="2026-07-01t09:00:00z") == report
    for limit in (1, 1000): assert seg.segment_report(store, as_of=moment, limit=limit) == model(moment, limit)
    # Recency floors whole days: 23:59:59 after the last return is still day 5 for ALPHA-1.
    for probe in (M(6, 25), M(6, 26, 8) + timedelta(minutes=59, seconds=59), M(6, 26)):
        assert seg.segment_report(store, as_of=probe) == model(probe)
    rows = {r["customer_code"]: r for r in report["customers"]}
    assert rows["golf-1"]["rfm_cell"] == rows["HOTEL-1"]["rfm_cell"]  # identical axes tie
    assert rows["HOTEL-1"]["rank"] + 1 == rows["golf-1"]["rank"]  # code breaks the tie
    assert rows["DELTA-1"]["monetary_cents"] == -5001 and rows["DELTA-1"]["monetary_score"] == 1
    assert rows["FOXTROT-1"]["segment"] == "never_rented" and rows["FOXTROT-1"]["monetary_cents"] == 7000
    single = seg.customer_segment(store, " ALPHA-1 ", as_of=moment)
    assert single == {"as_of": report["as_of"], **model(moment)["customers"][0]}
    now_report = seg.segment_report(store)  # as_of=None defaults to now, stated exactly
    stated = datetime.strptime(now_report["as_of"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert now_report == model(stated)
    keys = ("rank customer_code name blocked segment rfm_cell rfm_total recency_days "
            "recency_score completed_rentals frequency_score monetary_cents monetary_score "
            "high_value").split()
    assert seg.segment_rows(report) == [{k: r[k] for k in keys} for r in report["customers"]]
    for foreign in ({}, {"customers": "x"}, [], None, {"customers": [{"customer_code": "X-1"}]},
                    {"customers": [{"segment": "lost"}]}):
        with raises_code(ValidationError, "bad_report"): seg.segment_rows(foreign)  # type: ignore
    for bad_limit in (0, 1001, -1, True, 1.5, "3", 10**5000):
        with raises_code(ValidationError, "bad_int") as caught:  # limit judged before as_of
            seg.segment_report(store, as_of="junk", limit=bad_limit)  # type: ignore
        assert len(str(caught.value)) < 300
    for bad in ("2026-07-01T09:00:00.500Z", "2026-07-01T09:00:00", "2026-07-01", "", "x" * 5000,
                20260701, datetime(2026, 7, 1),
                *(datetime(2026, 7, 1, tzinfo=t()) for t in (OffsetlessTz, BrokenTz, WideTz)),
                datetime(2026, 7, 1, 9, 0, 0, 500000, tzinfo=UTC)):
        with raises_code(ValidationError, "bad_time") as caught:
            seg.segment_report(store, as_of=bad)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    with raises_code(ValidationError, "bad_code"):  # code shape before as_of
        seg.customer_segment(store, "not a code", as_of="junk")
    with raises_code(NotFoundError, "customer_not_found"):
        seg.customer_segment(store, "GHOST-1", as_of=moment)
    with raises_code(NotFoundError, "customer_not_found"):  # codes are case-sensitive
        seg.customer_segment(store, "GOLF-1", as_of=moment)
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    from conftest import insert_returned_rental
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    opened = Store.open(db); cust = int(opened.fetch_one("SELECT id FROM customers", ())["id"])  # type: ignore
    insert_returned_rental(opened, 900, cust, [], checked_out_at="2026-06-23T09:00:00Z",
                           due_at="2026-06-25T09:00:00Z", deposit_held_cents=0)
    insert_charge(opened, 900, "rental", 20001, "2026-06-23T09:00:00Z")
    expected = seg.segment_report(opened, as_of=M(7, 1)); opened.close()
    code, payload = run_cli_json(db, capsys, "report", "customer-segments",
                                 "--at", "2026-07-01T09:00:00Z")
    assert code == 0 and payload == expected
    assert payload["customers"][0]["rfm_cell"] == "333"  # lone rated customer
    code, rows = run_cli_json(db, capsys, "report", "customer-segment-rows",
                              "--at", "2026-07-01T11:00:00+02:00", "--limit", "1")
    assert code == 0 and rows == seg.segment_rows(expected)
    for extra in (("--limit", "0"), ("--limit", "1001")):
        code, payload = run_cli_json(db, capsys, "report", "customer-segments",
                                     "--at", "2026-07-01T09:00:00Z", *extra)
        assert code == 2 and payload["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "customer-segments", "--at", "junk")
    assert caught.value.code == 2
