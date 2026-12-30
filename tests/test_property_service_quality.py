"""Property customer service quality: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (OffsetlessTz, audit_count, ensure_depot_category, insert_asset,
    insert_customer, raises_code, run_cli_json, seed_cli)
from kitward import customer_service_quality as sq; from kitward import customer_surveys
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(y, m, d, h=9): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def pts(fr):  # exact fraction presented half-up at 2dp
    n = fr * 100; return ((2 * n.numerator + n.denominator) // (2 * n.denominator)) / 100
CUSTOMERS = [("ALPHA-1", 0), ("BRAVO-1", 1), ("CHARLIE-1", 0), ("DELTA-1", 0), ("echo-1", 0), ("FOXTROT-1", 0)]
# customer, returned (None = still out), quoted, charges, survey, deliveries, claims
# deliveries: (status, completed-minus-scheduled seconds or None); claims: (status, claimed)
RENTALS = [(0, D(2026, 1, 15), 20000, (("rental", 20000),), 5, (("done", 3600),), ()),
    (0, D(2026, 2, 10), 10000, (("rental", 9000), ("damage", 1000), ("cleaning", 500)), 4, (("done", 7200),), (("settled", 3000),)),
    (1, D(2026, 2, 20), 10000, (("rental", 13000), ("damage", 6000)), 1, (("failed", None),), (("open", 5000), ("assessed", 2000))),
    (2, D(2026, 3, 5), 0, (("cleaning", -500),), None, (), ()),
    (2, D(2026, 3, 20), 8000, (("rental", 8000), ("late", 2000), ("other", -1000), ("delivery", 1500)), 2,
        (("done", 7201), ("scheduled", None), ("cancelled", None)), ()),
    (4, D(2026, 4, 1), 5000, (("rental", 15000), ("damage", 9000)), 3, (("done", -3600), ("done", None)),
        (("rejected", 1000), ("approved", 4000), ("open", 500))),
    (5, D(2026, 4, 15), 30000, (("rental", 30000),), None, (("done", 0),), ()),
    (5, D(2026, 5, 1), 10000, (("rental", 10001), ("damage", -20000)), 5, (), ()),
    (0, D(2026, 6, 1), 7000, (("rental", 7000),), 5, (), ()), (3, None, 6000, (("rental", 6000),), None, (), ()),
    (1, D(2025, 12, 31), 4000, (("rental", 4000),), 5, (), ()),
    (4, D(2026, 2, 14), 1, (("rental", 2), ("damage", 1)), None, (), ()),
    (2, D(2026, 5, 20), 16000, (("rental", 16000),), 4, (("done", 7199),), (("settled", 0),))]
MAXIMA = {"satisfaction": 40, "condition_friction": 20, "billing_fairness": 15, "delivery_reliability": 15, "dispute_free": 10}
def seed(store):
    depot, category = ensure_depot_category(store); ids = []; surveys = []
    asset = insert_asset(store, "GEN-1", depot, category)
    for code, blocked in CUSTOMERS:
        cid = insert_customer(store, code, name=f"{code} Ltd", blocked=blocked); ids.append(cid)
        store.connection.execute("UPDATE customers SET contact = ? WHERE id = ?", (f"{code.lower()}@example.test", cid))
    for cust, returned, quoted, charges, survey, deliveries, claims in RENTALS:
        out = (returned or D(2026, 5, 3)) - timedelta(days=2); ex = store.connection.execute
        cur = ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, "
            "created_at) VALUES (?, ?, ?, 'fulfilled', ?, 0, ?)",
            (ids[cust], stamp(out), stamp(out + timedelta(days=2)), quoted, stamp(out)))
        cur = ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
            "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)", (cur.lastrowid, stamp(out),
            stamp(out + timedelta(days=2)), stamp(returned) if returned else None,
            "returned" if returned else "out", stamp(out))); rid = int(cur.lastrowid)
        for kind, amount in charges: ex("INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (?, ?, ?, '', ?)", (rid, kind, amount, stamp(out)))
        for status, offset in deliveries: ex("INSERT INTO deliveries(rental_id, kind, address, scheduled_at, "
            "status, created_at, completed_at) VALUES (?, 'delivery', '1 Site Road', ?, ?, ?, ?)",
            (rid, stamp(out), status, stamp(out), stamp(out + timedelta(seconds=offset)) if offset is not None else None))
        for status, claimed in claims: ex("INSERT INTO claims(rental_id, asset_id, status, claimed_cents, "
            "created_at) VALUES (?, ?, ?, ?, ?)", (rid, asset, status, claimed, stamp(out)))
        if survey is not None: surveys.append((rid, survey, returned))
    store.connection.commit()
    for rid, score, returned in surveys: customer_surveys.record_survey(store, "tester", rid, score, at=returned + timedelta(days=1))
    return store
def entry_model(code, blocked, rentals):
    quoted = sum(r[2] for r in rentals); scores = [r[4] for r in rentals if r[4] is not None]
    rental_charges = sum(a for r in rentals for k, a in r[3] if k == "rental")
    friction = max(0, sum(a for r in rentals for k, a in r[3] if k in ("damage", "cleaning")))
    billed = sum(a for r in rentals for _, a in r[3]); claims = [c for r in rentals for c in r[6]]
    terminal = [d for r in rentals for d in r[5] if d[0] in ("done", "failed")]
    failed = sum(1 for d in terminal if d[0] == "failed")
    on_time = sum(1 for d in terminal if d[0] == "done" and d[1] is not None and d[1] <= 7200)
    open_claims = sum(1 for c in claims if c[0] == "open"); earned = dict.fromkeys(MAXIMA)
    if scores: earned["satisfaction"] = 40 * Fraction(sum(scores) - len(scores), 4 * len(scores))
    if quoted > 0:
        earned["condition_friction"] = 20 * max(Fraction(0), 1 - Fraction(friction, quoted))
        earned["billing_fairness"] = 15 * max(Fraction(0), 1 - Fraction(max(0, rental_charges - quoted), quoted))
    else:  # zero-quote branch applies even to unrated customers
        earned["condition_friction"] = Fraction(20 if friction == 0 else 0)
        earned["billing_fairness"] = Fraction(15 if rental_charges <= 0 else 0)
    if terminal: earned["delivery_reliability"] = 15 * Fraction(on_time, len(terminal))
    if rentals: earned["dispute_free"] = 10 * max(Fraction(0), 1 - Fraction(len(claims), len(rentals)))
    applicable = [n for n in MAXIMA if earned[n] is not None]; score = None
    if rentals and applicable: score = 100 * sum((earned[n] for n in applicable), Fraction(0)) / sum(MAXIMA[n] for n in applicable)
    band = "unrated" if score is None else next((b for floor, b in ((85, "excellent"), (70, "good"), (50, "fair"), (35, "poor")) if score >= floor), "critical")
    low = sum(1 for s in scores if s <= 2)
    flags = [(not rentals, "no_completed_rentals"), (bool(rentals) and not scores, "no_surveys"), (low > 0, "low_satisfaction"),
        (quoted > 0 and friction * 4 > quoted, "high_friction"), (rental_charges > quoted, "overcharged_vs_quote"),
        (failed > 0, "delivery_failures"), (bool(terminal) and on_time < len(terminal) - failed, "late_deliveries"),
        (open_claims > 0, "open_claims"), (bool(blocked), "blocked_customer")]
    entry = {"customer_code": code, "customer_name": f"{code} Ltd", "blocked": bool(blocked), "rank": None, "band": band,
        "customer_contact": f"{code.lower()}@example.test", "score": pts(score) if score is not None else None,
        "component_maxima": dict(MAXIMA), "components": {n: pts(v) if v is not None else None for n, v in earned.items()},
        "completed_rentals": len(rentals), "surveys": len(scores), "low_satisfaction_surveys": low,
        "survey_coverage_percent": pts(Fraction(100 * len(scores), len(rentals))) if rentals else None,
        "average_survey_score": pts(Fraction(sum(scores), len(scores))) if scores else None,
        "quoted_cents": quoted, "rental_charges_cents": rental_charges, "friction_cents": friction, "billed_cents": billed,
        "deliveries_terminal": len(terminal), "deliveries_failed": failed, "deliveries_on_time": on_time,
        "claims": len(claims), "open_claims": open_claims, "claimed_cents": sum(c[1] for c in claims),
        "reasons": [name for applies, name in flags if applies]}
    return entry, score
def model(starts, ends, limit=None):
    cohort = [r for r in RENTALS if r[1] is not None and starts <= r[1] < ends]
    pairs = [entry_model(code, blocked, [r for r in cohort if CUSTOMERS[r[0]][0] == code]) for code, blocked in CUSTOMERS]
    rated = sorted((p for p in pairs if p[1] is not None), key=lambda p: (p[1], -p[0]["completed_rentals"], p[0]["customer_code"]))
    for position, (entry, _) in enumerate(rated, start=1): entry["rank"] = position
    entries = [e for e, _ in rated + sorted((p for p in pairs if p[1] is None), key=lambda p: p[0]["customer_code"])]
    band_counts = {b: 0 for b in ("excellent", "good", "fair", "poor", "critical", "unrated")}
    for entry in entries: band_counts[entry["band"]] += 1
    watchlist = [{"customer_code": e["customer_code"], "customer_contact": e["customer_contact"], "score": e["score"],
        "band": e["band"], "reasons": e["reasons"]} for e, _ in rated if e["band"] in ("poor", "critical")]
    listed = entries[:limit] if limit is not None else entries
    totals = {"customers": len(entries), "rated_customers": len(rated), "completed_rentals": len(cohort),
        "unrated_customers": len(entries) - len(rated), "surveys": sum(e["surveys"] for e in entries),
        "survey_coverage_percent": pts(Fraction(100 * sum(e["surveys"] for e in entries), len(cohort))) if cohort else None,
        "low_satisfaction_surveys": sum(e["low_satisfaction_surveys"] for e in entries),
        "average_score": pts(sum((s for _, s in rated), Fraction(0)) / len(rated)) if rated else None,
        "worst_customer": rated[0][0]["customer_code"] if rated else None,
        "quoted_cents": sum(e["quoted_cents"] for e in entries), "claims": sum(e["claims"] for e in entries),
        "friction_cents": sum(e["friction_cents"] for e in entries),
        "deliveries_terminal": sum(e["deliveries_terminal"] for e in entries),
        "deliveries_failed": sum(e["deliveries_failed"] for e in entries),
        "open_claims": sum(e["open_claims"] for e in entries), "watchlist_count": len(watchlist)}
    return {"starts_at": stamp(starts), "ends_at": stamp(ends), "customers": listed, "listed_customers": len(listed),
        "band_counts": band_counts, "watchlist": watchlist, "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227)
    cases = [(D(2025, 12, 1), D(2026, 7, 1), None), (D(2026, 2, 1), D(2026, 3, 1), 1), (D(2026, 3, 1), D(2026, 4, 1), None),
        (D(2026, 4, 1), D(2026, 5, 1), 2), (D(2025, 12, 1), D(2026, 3, 1), None), (D(2026, 7, 1), D(2026, 8, 1), None),
        (D(2026, 1, 1), D(2026, 2, 1), 3), (D(2026, 5, 1), D(2026, 6, 2), None)]
    for _ in range(160):
        starts = D(2025, 12, 15, rng.choice((0, 9, 10))) + timedelta(days=rng.randrange(190))
        cases.append((starts, starts + timedelta(days=rng.randrange(1, 181)), rng.choice((None, 1, 2, 3, 1000))))
    cnt = dict.fromkeys(("truncated", "unrated", "watchlist", "no_surveys", "renorm", "empty"), 0); bands, reasons = set(), set()
    for starts, ends, limit in cases:
        expected = model(starts, ends, limit)
        assert sq.service_quality_report(store, stamp(starts), stamp(ends), limit=limit) == expected
        cnt["truncated"] += expected["listed_customers"] < expected["totals"]["customers"]
        cnt["unrated"] += expected["totals"]["unrated_customers"] > 0; cnt["watchlist"] += bool(expected["watchlist"])
        cnt["empty"] += expected["totals"]["completed_rentals"] == 0
        for entry in model(starts, ends)["customers"]:
            bands.add(entry["band"]); reasons.update(entry["reasons"]); cnt["no_surveys"] += "no_surveys" in entry["reasons"]
            cnt["renorm"] += entry["score"] is not None and None in entry["components"].values()
    assert audit_count(store) == before  # reads write nothing
    assert all(value >= 3 for value in cnt.values()), cnt
    assert bands == {"excellent", "good", "fair", "poor", "critical", "unrated"}
    assert reasons == {"no_completed_rentals", "no_surveys", "low_satisfaction", "high_friction", "overcharged_vs_quote",
        "delivery_failures", "late_deliveries", "open_claims", "blocked_customer"}
def test_boundaries_validation_rows_single(store: Store, tmp_path: Any) -> None:
    empty = sq.service_quality_report(store, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
    assert empty["customers"] == [] and empty["watchlist"] == []
    assert empty["band_counts"] == dict.fromkeys(("excellent", "good", "fair", "poor", "critical", "unrated"), 0)
    assert empty["totals"]["average_score"] is None and empty["totals"]["worst_customer"] is None
    assert empty["totals"]["survey_coverage_percent"] is None; seed(store)
    # Half-open cohort: return exactly at start counts, exactly at end does not.
    assert sq.service_quality_report(store, stamp(D(2026, 6, 1)), stamp(D(2026, 6, 2))) == model(D(2026, 6, 1), D(2026, 6, 2))
    assert sq.service_quality_report(store, stamp(D(2026, 5, 2)), stamp(D(2026, 6, 1))) == model(D(2026, 5, 2), D(2026, 6, 1))
    # Offset and lowercase-z spellings reproduce the report exactly.
    assert sq.service_quality_report(store, "2026-02-01T02:00:00+02:00", "2026-03-01t00:00:00z", limit=1000) == \
        model(D(2026, 2, 1, 0), D(2026, 3, 1, 0), 1000)
    # Delivery edge: exactly two hours is on time, one second later is late.
    alpha = sq.customer_service_quality(store, " ALPHA-1 ", stamp(D(2026, 2, 1)), stamp(D(2026, 3, 1)))
    assert alpha["deliveries_on_time"] == 1 and alpha["rank"] == next(e["rank"] for e in
        model(D(2026, 2, 1), D(2026, 3, 1))["customers"] if e["customer_code"] == "ALPHA-1")
    charlie = sq.customer_service_quality(store, "CHARLIE-1", stamp(D(2026, 3, 1)), stamp(D(2026, 4, 1)))
    assert (charlie["deliveries_terminal"], charlie["deliveries_on_time"]) == (1, 0)
    assert "late_deliveries" in charlie["reasons"]
    # Zero-quote branch: friction credit floors at zero, nothing judgeable is punished.
    zero = sq.customer_service_quality(store, "CHARLIE-1", stamp(D(2026, 3, 1)), stamp(D(2026, 3, 10)))
    assert zero["score"] == 100.0 and zero["friction_cents"] == 0 and zero["components"]["condition_friction"] == 20.0
    delta = sq.customer_service_quality(store, "DELTA-1", stamp(D(2026, 1, 1)), stamp(D(2026, 7, 1)))
    assert delta["score"] is None and delta["band"] == "unrated" and delta["rank"] is None
    # Rows flatten exactly; foreign shapes refuse typed.
    report = sq.service_quality_report(store, stamp(D(2025, 12, 1)), stamp(D(2026, 7, 1)))
    assert sq.service_quality_rows(report) == [{"rank": e["rank"], "customer_code": e["customer_code"], "score": e["score"],
        "band": e["band"], **e["components"], "completed_rentals": e["completed_rentals"], "surveys": e["surveys"],
        "average_survey_score": e["average_survey_score"], "quoted_cents": e["quoted_cents"],
        "friction_cents": e["friction_cents"], "deliveries_failed": e["deliveries_failed"], "open_claims": e["open_claims"],
        "reasons": ",".join(e["reasons"])} for e in report["customers"]]
    for foreign in ({}, {"customers": "x"}, {"customers": [{"nope": 1}]}, [], None):
        with raises_code(ValidationError, "bad_report"): sq.service_quality_rows(foreign)  # type: ignore[arg-type]
    # Precedence: start, end, window, limit; single judges window before code.
    starts, ends = stamp(D(2026, 2, 1)), stamp(D(2026, 3, 1))
    for args, kwargs, code in ((("junk", "junk"), {"limit": 0}, "bad_time"), ((starts, "junk"), {"limit": 0}, "bad_time"),
            ((ends, starts), {"limit": 0}, "bad_window"), ((starts, starts), {}, "bad_window")):
        with raises_code(ValidationError, code): sq.service_quality_report(store, *args, **kwargs)  # type: ignore[arg-type]
    for bad_limit in (0, 1001, -1, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"): sq.service_quality_report(store, starts, ends, limit=bad_limit)  # type: ignore[arg-type]
    for bad in ("2026-02-01T09:00:00.500Z", "2026-02-01T09:00:00", "2026-02-01", "", "x" * 5000, None, 7, b"2026-02-01",
            datetime(2026, 2, 1), D(2026, 2, 1).replace(microsecond=1), datetime(2026, 2, 1, tzinfo=OffsetlessTz())):
        for args in ((bad, ends), (starts, bad)):
            with raises_code(ValidationError, "bad_time") as caught: sq.service_quality_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    # Exactly 3660 days admitted model-exact; one second more refused.
    wide = (D(2026, 1, 1, 0), D(2026, 1, 1, 0) + timedelta(days=3660))
    assert sq.service_quality_report(store, stamp(wide[0]), stamp(wide[1])) == model(*wide)
    with raises_code(ValidationError, "bad_window"): sq.service_quality_report(store, stamp(wide[0]), stamp(wide[1] + timedelta(seconds=1)))
    with raises_code(ValidationError, "bad_window"): sq.customer_service_quality(store, "NOPE", ends, starts)
    with raises_code(ValidationError, "bad_code"): sq.customer_service_quality(store, "not a code!", starts, ends)
    for code in ("NOPE", "alpha-1"):
        with raises_code(NotFoundError, "customer_not_found"): sq.customer_service_quality(store, code, starts, ends)
    # Tie-break: equal exact scores rank more completed first, then code.
    tie = Store.open(str(tmp_path / "tie.db"))
    for code, hires in (("TIE-A", 1), ("TIE-B", 2), ("TIE-C", 1)):
        cid = insert_customer(tie, code)
        for day in range(hires):
            out = D(2026, 2, 2 + day); ex = tie.connection.execute
            cur = ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, "
                "created_at) VALUES (?, ?, ?, 'fulfilled', 10000, 0, ?)", (cid, stamp(out), stamp(out + timedelta(days=1)), stamp(out)))
            cur = ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
                "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
                (cur.lastrowid, stamp(out), stamp(out + timedelta(days=1)), stamp(out + timedelta(days=1)), stamp(out)))
            ex("INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) VALUES (?, 'rental', 10000, '', ?)",
                (cur.lastrowid, stamp(out)))
    tie.connection.commit(); tied = sq.service_quality_report(tie, starts, ends)["customers"]; tie.close()
    assert [(e["customer_code"], e["rank"], e["score"]) for e in tied] == [("TIE-B", 1, 100.0), ("TIE-A", 2, 100.0), ("TIE-C", 3, 100.0)]
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys); store = Store.open(db)
    cid = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")["id"]
    asset = store.fetch_one("SELECT id FROM assets WHERE code = 'DRILL-1'")["id"]; ex = store.connection.execute
    cur = ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) "
        "VALUES (?, '2026-02-02T09:00:00Z', '2026-02-04T09:00:00Z', 'fulfilled', 10000, 0, '2026-02-02T09:00:00Z')", (cid,))
    cur = ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, "
        "created_at) VALUES (?, '2026-02-02T09:00:00Z', '2026-02-04T09:00:00Z', '2026-02-04T09:00:00Z', 'returned', 0, "
        "'2026-02-02T09:00:00Z')", (cur.lastrowid,)); rid = int(cur.lastrowid)
    ex("INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) VALUES (?, 'rental', 12000, '', '2026-02-04T10:00:00Z')", (rid,))
    ex("INSERT INTO claims(rental_id, asset_id, status, claimed_cents, created_at) VALUES (?, ?, 'open', 5000, '2026-02-04T10:00:00Z')", (rid, asset))
    store.connection.commit(); customer_surveys.record_survey(store, "tester", rid, 1, at=D(2026, 2, 5))
    expected = sq.service_quality_report(store, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z"); store.close()
    code, doc = run_cli_json(db, capsys, "report", "customer-service-quality", "--from", "2026-02-01T00:00:00Z", "--to", "2026-03-01T00:00:00Z")
    assert code == 0 and doc == expected
    assert doc["customers"][0]["band"] == "poor" and doc["totals"]["watchlist_count"] == 1
    code, rows = run_cli_json(db, capsys, "report", "customer-service-quality-rows",
        "--from", "2026-02-01T02:00:00+02:00", "--to", "2026-03-01T02:00:00+02:00", "--limit", "1")
    assert code == 0 and len(rows) == 1 and rows[0]["customer_code"] == "CUST-1"
    assert rows[0]["satisfaction"] == 0.0 and "open_claims" in rows[0]["reasons"]
    code, doc = run_cli_json(db, capsys, "report", "customer-service-quality", "--from", "2026-03-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and doc["error"] == "bad_window"
    code, doc = run_cli_json(db, capsys, "report", "customer-service-quality",
        "--from", "2026-02-01T00:00:00Z", "--to", "2026-03-01T00:00:00Z", "--limit", "0")
    assert code == 2 and doc["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "customer-service-quality",
        "--from", "junk", "--to", "2026-03-01T00:00:00Z")
    assert caught.value.code == 2
