"""Property credit score: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702, SIM905 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_charge, insert_customer,
    insert_payment, insert_returned_rental, raises_code, run_cli_json, seed_cli)
from kitward import customer_credit_score as cs
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc; BASE = datetime(2026, 1, 1, tzinfo=UTC)
def M(m, d, h=9): return datetime(2026, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rnd(fr):  # exact fraction to 2dp, half away from zero
    scaled = abs(fr * 100)
    return (-1 if fr < 0 else 1) * ((2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)) / 100
CUSTOMERS = [("ALPHA-1", 100000, 0), ("BRAVO-1", 0, 0), ("CHARLIE-1", 10000, 1),
             ("DELTA-1", 0, 0), ("ECHO-1", 5000, 0), ("FOXTROT-1", 0, 0), ("GOLF-1", 20000, 0)]
# rid, customer index, checked out, due, deposit held, (amount, recorded) charges
RENTALS = [(1, 0, M(1, 1), M(1, 3), 50000, [(10001, M(1, 1))]),
    (2, 0, M(2, 1), M(2, 3), 0, [(9999, M(2, 1)), (555, M(2, 20))]),
    (3, 0, M(3, 1), M(3, 3), 0, [(12345, M(3, 1))]), (4, 0, M(4, 1), M(4, 3), 0, [(8000, M(4, 1))]),
    (5, 0, M(5, 1), M(5, 3), 0, [(15000, M(5, 1))]), (6, 0, M(6, 1), M(6, 3), 0, [(7777, M(6, 1))]),
    (20, 0, M(8, 1), M(8, 3), 0, [(99999, M(8, 1))]), (7, 1, M(4, 29), M(5, 1), 0, [(10000, M(4, 29))]),
    (8, 1, M(5, 30), M(6, 1), 0, [(20000, M(5, 30))]),
    (9, 1, M(6, 18), M(6, 20), 0, [(-5000, M(6, 18)), (3000, M(7, 5))]),
    (10, 2, M(5, 30), M(6, 1), 0, [(20000, M(5, 30))]), (11, 2, M(6, 23), M(6, 25), 0, [(9000, M(6, 23))]),
    (12, 4, M(3, 1), M(3, 3), 0, [(0, M(3, 1)), (-2000, M(3, 2))]),
    (13, 4, M(6, 28), M(7, 10), 30000, [(6000, M(6, 28))]),
    (14, 5, M(6, 18), M(6, 20), 0, [(10000, M(6, 18))]), (15, 5, M(7, 3), M(7, 5), 0, [(10000, M(7, 3))]),
    (16, 5, M(5, 18), M(5, 20), 0, [(10000, M(5, 18))]), (17, 6, M(2, 27), M(3, 1), 0, [(30000, M(2, 27))]),
    (18, 6, M(3, 30), M(4, 1), 0, [(30000, M(3, 30))]), (19, 6, M(6, 13), M(6, 15), 0, [(5000, M(6, 13))])]
# customer index, rental id or None, kind, amount, note, recorded (insert order)
PAYMENTS = [(0, 1, "payment", 12001, "", M(1, 10)), (0, 1, "refund", 50000, "Deposit Refund", M(1, 15)),
    (0, 2, "payment", 8554, "", M(2, 10)), (0, 3, "payment", 12345, "", M(3, 10)),
    (0, None, "refund", 3000, "goodwill", M(3, 15)), (0, None, "payment", 3000, "", M(3, 20)),
    (0, 4, "payment", 8000, "", M(4, 10)), (0, 5, "payment", 15000, "", M(5, 10)),
    (0, 6, "payment", 7777, "", M(6, 10)), (0, 20, "payment", 5000, "", M(7, 15)),
    (1, 7, "payment", 10000, "", M(6, 14)), (1, 8, "writeoff", 12000, "", M(6, 10)),
    (1, 8, "payment", 8000, "", M(6, 12)), (1, 9, "payment", 1000, "", M(6, 25)), (2, 10, "payment", 5000, "", M(6, 10)),
    (3, None, "payment", 4000, "", M(2, 1)), (3, None, "refund", 1500, "goodwill", M(2, 2)),
    (4, 13, "refund", 10000, "deposit refunds", M(7, 1)), (5, 14, "payment", 10000, "", M(6, 10)),
    (5, 16, "payment", 10000, "", M(6, 3)), (6, 18, "payment", 10000, "", M(5, 1)),
    (6, 19, "writeoff", 5000, "", M(6, 20))]
def world(store):
    ids = [insert_customer(store, code, credit_limit_cents=limit, blocked=blocked)
           for code, limit, blocked in CUSTOMERS]
    for rid, cust, out, due, held, charges in RENTALS:
        insert_returned_rental(store, rid, ids[cust], [], checked_out_at=stamp(out),
                               due_at=stamp(due), deposit_held_cents=held)
        for amount, at in charges: insert_charge(store, rid, "rental", amount, stamp(at))
    for cust, rid, kind, amount, note, at in PAYMENTS:
        insert_payment(store, ids[cust], rid, kind, amount, stamp(at), note)  # type: ignore
def allocate(episodes, events):
    credit = refunds = 0; by_rental = {e["rid"]: e for e in episodes}
    for rid, kind, signed, at in events:
        tied = by_rental.get(rid) if rid else None
        if signed > 0:
            rest = signed; order = ([tied] if tied else []) + [e for e in episodes if e is not tied]
            for e in order:
                taken = min(rest, e["owed"] - e["allocated"])
                if taken <= 0: continue
                was = e["allocated"] == e["owed"]; e["allocated"] += taken; rest -= taken
                if kind == "writeoff": e["writeoff"] += taken
                if not was and e["allocated"] == e["owed"]: e["settled_at"] = at
                if rest == 0: break
            credit += rest
        elif signed < 0:
            rest = -signed; order = ([tied] if tied else []) + [e for e in reversed(episodes) if e is not tied]
            for e in order:
                reopened = min(rest, e["allocated"])
                if reopened <= 0: continue
                e["allocated"] -= reopened; rest -= reopened
                e["writeoff"] = min(e["writeoff"], e["allocated"])
                if e["allocated"] < e["owed"]: e["settled_at"] = None
                if rest == 0: break
            refunds += rest
    return credit, refunds
def score_row(index, moment, terms):
    code, limit, blocked = CUSTOMERS[index]
    rentals = [r for r in RENTALS if r[1] == index and r[2] <= moment]
    net = {r[0]: sum(a for a, at in r[5] if at <= moment) for r in rentals}
    episodes = [{"rid": r[0], "owed": net[r[0]], "deadline": r[3] + timedelta(days=terms),
                 "allocated": 0, "writeoff": 0, "settled_at": None} for r in rentals if net[r[0]] > 0]
    episodes.sort(key=lambda e: (e["deadline"], e["rid"])); events, deposit_refunded = [], 0
    for cust, rid, kind, amount, note, at in PAYMENTS:
        if cust != index or at > moment: continue
        if kind == "refund" and note.lower().startswith("deposit refund"): deposit_refunded += amount
        elif kind in ("payment", "writeoff") or kind == "refund":
            events.append((rid, kind, -amount if kind == "refund" else amount, at))
    events.sort(key=lambda e: e[3])  # stable: insertion order breaks ties
    credit, unalloc_refunds = allocate(episodes, events)
    charges = sum(net.values()); settlements = sum(e[2] for e in events)
    balance = charges - settlements; held = sum(r[4] for r in rentals) - deposit_refunded
    owed = sum(e["owed"] for e in episodes); allocated = sum(e["allocated"] for e in episodes)
    writeoff = sum(e["writeoff"] for e in episodes); due = [e for e in episodes if e["deadline"] <= moment]
    settled = [e for e in episodes if e["settled_at"] is not None]
    overdue = [e for e in due if e["allocated"] < e["owed"]]
    overdue_cents = sum(e["owed"] - e["allocated"] for e in overdue)
    judged = [e for e in episodes if e["settled_at"] or e["deadline"] <= moment]
    judged_cents = sum(e["owed"] for e in judged); on_time = max_late = 0
    late_weighted = late_days_weighted = Fraction(0)
    for e in judged:
        end = e["settled_at"] if e["settled_at"] is not None else moment
        late_seconds = max(0, int((end - e["deadline"]).total_seconds()))
        late_days = Fraction(late_seconds, 86400); on_time += late_seconds == 0
        max_late = max(max_late, late_seconds // 86400)
        late_weighted += max(Fraction(0), 1 - late_days / 60) * e["owed"]
        late_days_weighted += late_days * e["owed"]
    timeliness = Fraction(40) * late_weighted / judged_cents if judged_cents else Fraction(40)
    base = due + [e for e in settled if e["deadline"] > moment]; base_cents = sum(e["owed"] for e in base)
    completeness = Fraction(25 * sum(e["allocated"] for e in base), base_cents) if base_cents else Fraction(25)
    exposed = max(balance, 0) if limit else overdue_cents; denominator = limit or owed
    utilisation = (Fraction(20) * (1 - Fraction(min(exposed, denominator), denominator))
                   if denominator else Fraction(20))
    conduct = Fraction(15) * (1 - min(Fraction(1), Fraction(2 * writeoff, owed))) if owed else Fraction(15)
    exact = timeliness + completeness + utilisation + conduct if episodes else None
    band = ("unrated" if exact is None else "excellent" if exact >= 85 else "good" if exact >= 70
            else "fair" if exact >= 55 else "poor" if exact >= 40 else "critical")
    confidence = "high" if len(episodes) >= 6 else "medium" if len(episodes) >= 3 else "low"
    if not episodes: reasons = ["no_payment_history"]
    else:
        reasons = [name for applies, name in ((max_late >= 30, "severe_lateness"),
            (0 < max_late < 30, "late_payments"), (overdue_cents > 0, "currently_overdue"),
            (writeoff > 0, "writeoffs"), (limit > 0 and balance > limit, "over_credit_limit"),
            (confidence == "low", "thin_history")) if applies] or ["clean_record"]
    if blocked: reasons.append("blocked")
    monthly = Fraction(0)
    if rentals and owed:
        active = max(1, int((moment - min(r[2] for r in rentals)).total_seconds()) // 86400)
        monthly = Fraction(owed * 30, active)
    factor = {"excellent": Fraction(2), "good": Fraction(3, 2), "fair": Fraction(1), "poor": Fraction(1, 2)}.get(band, Fraction(0))
    row = {"customer_code": code, "name": f"Customer {code}", "contact": "",
        "blocked": bool(blocked), "credit_limit_cents": limit,
        "score": None if exact is None else rnd(exact), "band": band,
        "confidence": confidence, "reasons": reasons,
        "components": {"timeliness": rnd(timeliness), "completeness": rnd(completeness),
                       "utilisation": rnd(utilisation), "writeoff_conduct": rnd(conduct)},
        "obligations": len(episodes), "obligations_cents": owed,
        "settled_obligations": len(settled), "due_obligations": len(due), "on_time_obligations": on_time,
        "on_time_rate_percent": rnd(Fraction(on_time * 100, len(judged))) if judged else None,
        "average_late_days": rnd(late_days_weighted / judged_cents) if judged_cents else None,
        "max_late_days": max_late if judged else None, "allocated_cents": allocated,
        "unallocated_credit_cents": credit, "unallocated_refunds_cents": unalloc_refunds,
        "writeoff_cents": writeoff, "charges_cents": charges, "settlements_cents": settlements,
        "balance_cents": balance, "deposit_held_cents": held, "overdue_cents": overdue_cents,
        "overdue_obligations": len(overdue),
        "oldest_overdue_days": max((int((moment - e["deadline"]).total_seconds()) // 86400
                                    for e in overdue), default=None),
        "utilisation_percent": rnd(Fraction(balance * 100, limit)) if limit else None,
        "average_monthly_obligations_cents": int(monthly), "recommended_limit_cents": int(monthly * factor)}
    return row, exact
def model(moment, terms=14):
    pairs = [score_row(i, moment, terms) for i in range(len(CUSTOMERS))]
    rows = [row for row, _ in pairs]; rated = [s for _, s in pairs if s is not None]
    bands = ("excellent", "good", "fair", "poor", "critical", "unrated")
    watch = [r for r in rows if r["band"] in ("poor", "critical") or r["overdue_cents"] > 0]
    watch.sort(key=lambda r: (r["score"] if r["score"] is not None else -1.0, -r["overdue_cents"], r["customer_code"]))
    keys = ("customer_code name contact blocked score band confidence balance_cents overdue_cents oldest_overdue_days reasons").split()
    return {"as_of": stamp(moment), "payment_terms_days": terms, "customers": rows,
        "watchlist": [{k: r[k] for k in keys} for r in watch],
        "totals": {"customer_count": len(rows), "rated_count": len(rated),
            **{f"{b}_count": sum(r["band"] == b for r in rows) for b in bands},
            "average_score": rnd(sum(rated, Fraction(0)) / len(rated)) if rated else None,
            "obligations_cents": sum(r["obligations_cents"] for r in rows),
            "balance_cents": sum(r["balance_cents"] for r in rows),
            "overdue_cents": sum(r["overdue_cents"] for r in rows),
            "overdue_customer_count": sum(r["overdue_cents"] > 0 for r in rows),
            "writeoff_cents": sum(r["writeoff_cents"] for r in rows), "blocked_count": sum(r["blocked"] for r in rows)}}
def test_seeded_sweep_exact_model(store: Store) -> None:
    world(store); before = audit_count(store); rng = random.Random(20260701)
    cases = [(M(1, 1), 14), (M(2, 1, 0), 0), (M(7, 1), 14), (M(9, 1), 365), (BASE, 90)]
    for _ in range(160):
        moment = BASE + timedelta(days=rng.randrange(245), hours=rng.choice((0, 9)))
        cases.append((moment, rng.choice((0, 7, 14, 30, 90, 365))))
    seen: dict[str, Any] = {"bands": set(), "confidence": set(), "reasons": set(),
        "watch": 0, "overdue": 0, "writeoff": 0, "credit": 0, "refunds": 0, "unrated": 0}
    for moment, terms in cases:
        report = cs.credit_score_report(store, as_of=moment, payment_terms_days=terms)
        assert report == model(moment, terms), (moment, terms)
        seen["watch"] += bool(report["watchlist"])
        seen["unrated"] += any(r["band"] == "unrated" for r in report["customers"])
        for row in report["customers"]:
            seen["bands"].add(row["band"]); seen["confidence"].add(row["confidence"])
            seen["reasons"].update(row["reasons"]); seen["overdue"] += row["overdue_cents"] > 0
            seen["writeoff"] += row["writeoff_cents"] > 0; seen["credit"] += row["unallocated_credit_cents"] > 0
            seen["refunds"] += row["unallocated_refunds_cents"] > 0
    for key in ("watch", "overdue", "writeoff", "credit", "refunds", "unrated"):
        assert seen[key] >= 3, (key, seen)  # sweep really reached every state
    assert len(seen["bands"]) >= 4 and seen["confidence"] == {"low", "medium", "high"}
    assert {"clean_record", "severe_lateness", "currently_overdue", "writeoffs", "over_credit_limit",
            "thin_history", "blocked", "no_payment_history"} <= seen["reasons"]; assert audit_count(store) == before
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = cs.credit_score_report(store, as_of=M(7, 1))
    assert empty["customers"] == [] and empty["watchlist"] == []
    assert empty["totals"]["average_score"] is None and cs.credit_score_rows(empty) == []
    world(store); moment = M(7, 1); report = cs.credit_score_report(store, as_of=moment)
    assert report == model(moment)
    assert cs.credit_score_report(store, as_of="2026-07-01T11:00:00+02:00") == report
    assert cs.credit_score_report(store, as_of="2026-07-01t09:00:00z") == report
    for terms in (0, 365):
        assert cs.credit_score_report(store, as_of=moment, payment_terms_days=terms) == model(moment, terms)
    single = cs.customer_credit_score(store, " BRAVO-1 ", as_of=moment)
    assert single == {"as_of": report["as_of"], "payment_terms_days": 14, **model(moment)["customers"][1]}
    keys = ("customer_code name blocked score band confidence obligations on_time_rate_percent "
            "average_late_days balance_cents overdue_cents oldest_overdue_days "
            "credit_limit_cents recommended_limit_cents").split()
    assert cs.credit_score_rows(report) == [{k: r[k] for k in keys} for r in report["customers"]]
    for foreign in ({}, {"customers": "x"}, [], None, {"customers": [{"band": "good"}]},
                    {"customers": [{"customer_code": "X-1"}]}):
        with raises_code(ValidationError, "bad_report"): cs.credit_score_rows(foreign)  # type: ignore[arg-type]
    for bad_terms in (-1, 366, True, 1.5, "14", None, 10**5000):
        with raises_code(ValidationError, "bad_int") as caught:  # terms before as_of
            cs.credit_score_report(store, as_of="junk", payment_terms_days=bad_terms)  # type: ignore
        assert len(str(caught.value)) < 300
    for bad in ("2026-07-01T09:00:00.500Z", "2026-07-01T09:00:00", "2026-07-01", "", "x" * 5000,
                20260701, datetime(2026, 7, 1),
                *(datetime(2026, 7, 1, tzinfo=t()) for t in (OffsetlessTz, BrokenTz, WideTz)),
                datetime(2026, 7, 1, 9, 0, 0, 500000, tzinfo=UTC)):
        with raises_code(ValidationError, "bad_time") as caught:
            cs.credit_score_report(store, as_of=bad)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    with raises_code(ValidationError, "bad_code"):  # code shape before terms/as_of
        cs.customer_credit_score(store, "not a code", as_of="junk", payment_terms_days=-1)
    with raises_code(ValidationError, "bad_int"):  # unknown judged after terms
        cs.customer_credit_score(store, "GHOST-1", as_of=moment, payment_terms_days=366)
    with raises_code(NotFoundError, "customer_not_found"): cs.customer_credit_score(store, "GHOST-1", as_of=moment)
    with raises_code(NotFoundError, "customer_not_found"):  # codes are case-sensitive
        cs.customer_credit_score(store, "bravo-1", as_of=moment)
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys, credit_limit="1000.00")
    opened = Store.open(db); cust = int(opened.fetch_one("SELECT id FROM customers", ())["id"])  # type: ignore
    insert_returned_rental(opened, 900, cust, [], checked_out_at="2026-05-30T09:00:00Z",
                           due_at="2026-06-01T09:00:00Z", deposit_held_cents=50000)
    insert_charge(opened, 900, "rental", 20001, "2026-05-30T09:00:00Z")
    insert_payment(opened, cust, 900, "payment", 5000, "2026-06-10T09:00:00Z")
    expected = cs.credit_score_report(opened, as_of=M(7, 1)); opened.close()
    code, payload = run_cli_json(db, capsys, "report", "credit-score", "--at", "2026-07-01T09:00:00Z")
    assert code == 0 and payload == expected
    code, rows = run_cli_json(db, capsys, "report", "credit-score-rows",
                              "--at", "2026-07-01T11:00:00+02:00", "--payment-terms-days", "0")
    opened = Store.open(db)
    assert code == 0 and rows == cs.credit_score_rows(
        cs.credit_score_report(opened, as_of=M(7, 1), payment_terms_days=0)); opened.close()
    for extra in (("--payment-terms-days", "366"), ("--payment-terms-days", "-1")):
        code, payload = run_cli_json(db, capsys, "report", "credit-score", "--at", "2026-07-01T09:00:00Z", *extra)
        assert code == 2 and payload["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "credit-score", "--at", "junk")
    assert caught.value.code == 2
