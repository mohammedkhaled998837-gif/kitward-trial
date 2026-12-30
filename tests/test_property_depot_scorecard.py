"""Property depot scorecard: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_asset,
    insert_category, insert_customer, insert_depot, insert_reservation, raises_code,
    run_cli_json, seed_cli)
from kitward import customer_surveys; from kitward import depot_performance as dp
from kitward.errors import ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(m, d, h=9, y=2026): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def pts(fr):  # exact fraction presented half-up at 2dp
    n = fr * 100; return ((2 * n.numerator + n.denominator) // (2 * n.denominator)) / 100
DEPOTS = [("EAST", "East depot", 0), ("NORTH", "North depot", 1), ("SOUTH", "South depot", 1), ("WEST", "West depot", 1)]
ASSETS = [("GEN-1", "NORTH"), ("GEN-2", "NORTH"), ("DRILL-1", "SOUTH"), ("SAW-1", "SOUTH"), ("OLD-1", "EAST")]
# lines, reservation status/window, rental (due, returned, status) or None,
# charges (kind, cents, at), survey (score, at) or None
ENTRIES = [
    (("GEN-1",), "fulfilled", D(1, 5), D(1, 7), (D(1, 7), D(1, 8), "returned"), (("rental", 20001, D(1, 5)), ("late", 10000, D(1, 8))), (5, D(1, 9))),
    (("GEN-2", "DRILL-1"), "confirmed", D(1, 6), D(1, 9), (D(1, 9), None, "out"), (("rental", 38001, D(1, 6)), ("delivery", 1500, D(1, 6)), ("delivery", -1500, D(1, 7))), None),
    (("DRILL-1",), "fulfilled", D(1, 10), D(1, 11), (D(1, 11), D(1, 11), "returned"), (("rental", 4000, D(1, 10)),), (2, D(1, 12))),
    (("SAW-1", "GEN-1"), "fulfilled", D(1, 12), D(1, 14), (D(1, 14), D(1, 13), "returned"), (("rental", 9999, D(1, 12)), ("damage", -3333, D(1, 13))), (1, D(1, 14))),
    ((), "fulfilled", D(1, 15), D(1, 16), (D(1, 16), D(1, 16), "returned"), (("other", 333, D(1, 15)), ("other", -333, D(2, 1))), (4, D(1, 17))),
    (("OLD-1",), "confirmed", D(1, 20), D(1, 22), (D(1, 22), None, "out"), (("rental", 7000, D(1, 20)),), None),
    (("GEN-1",), "draft", D(1, 5), D(1, 20), None, (), None),
    (("DRILL-1",), "cancelled", D(1, 5), D(1, 20), None, (), None),
    (("SAW-1",), "expired", D(1, 5), D(1, 20), None, (), None),
    (("GEN-1",), "confirmed", D(1, 6), D(1, 8), (D(1, 8), D(1, 8), "returned"), (("rental", 12345, D(1, 6)),), (3, D(1, 9))),
    (("SAW-1",), "fulfilled", D(2, 1), D(3, 1), (D(3, 1), D(2, 20), "returned"), (("rental", 50000, D(2, 1)), ("cleaning", -1, D(2, 2))), (5, D(2, 21))),
    (("GEN-2",), "fulfilled", D(12, 20, y=2025), D(1, 3), (D(1, 3), D(1, 4), "returned"), (("rental", 8888, D(12, 20, y=2025)),), (2, D(1, 5))),
    (("DRILL-1", "SAW-1", "GEN-2"), "fulfilled", D(2, 10), D(2, 12), (D(2, 12), D(2, 15), "returned"), (("rental", 100001, D(2, 10)), ("other", -100, D(2, 11))), (4, D(2, 16))),
    (("GEN-1",), "fulfilled", D(3, 10), D(3, 12), (D(3, 12), None, "out"), (("rental", 10**12, D(3, 10)),), None),
    (("SAW-1",), "confirmed", D(2, 5), D(2, 6), (D(2, 6), None, "returned"), (("rental", 2500, D(2, 5)),), None),
    (("DRILL-1",), "confirmed", D(2, 7), D(2, 8), (D(2, 8), D(2, 9), "out"), (("rental", 2600, D(2, 7)),), None),
    (("GEN-2",), "fulfilled", D(1, 25), D(1, 26), (D(1, 26), D(1, 26), "returned"), (("delivery", -999, D(1, 25)),), (5, D(1, 27)))]
MAINTENANCE = [("GEN-1", "done", D(1, 6), 7500), ("DRILL-1", "scheduled", D(1, 6), 9999), ("SAW-1", "done", D(2, 11), 3333),
    ("OLD-1", "done", D(1, 21), 1111), ("GEN-2", "cancelled", D(1, 6), 5555), ("GEN-1", "in_progress", D(1, 7), 4444), ("DRILL-1", "done", D(3, 1), 2222)]
UNREADABLE = 2
def seed(store):
    depot_ids = {code: insert_depot(store, code, name=name, active=active)
        for code, name, active in DEPOTS}
    category = insert_category(store, "POWER"); customer = insert_customer(store, "CUST-1")
    asset_ids = {code: insert_asset(store, code, depot_ids[depot], category,
        status="retired" if code == "GEN-2" else "lost" if code == "OLD-1" else "available")
        for code, depot in ASSETS}
    surveys = []; ex = store.connection.execute
    for lines, status, starts, ends, rental, charges, survey in ENTRIES:
        cur = ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, 0, 0, ?)",
            (customer, stamp(starts), stamp(ends), status, stamp(starts))); res_id = cur.lastrowid
        for code in lines: ex("INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (res_id, asset_ids[code]))
        if rental is None: continue
        due, returned, rental_status = rental
        cur = ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
            (res_id, stamp(starts), stamp(due), stamp(returned) if returned else None,
             rental_status, stamp(starts))); rental_id = int(cur.lastrowid)
        for kind, amount, at in charges: ex("INSERT INTO charges(rental_id, kind, "
            "amount_cents, note, created_at) VALUES (?, ?, ?, '', ?)",
            (rental_id, kind, amount, stamp(at)))
        if survey is not None: surveys.append((rental_id, survey))
    for code, status, starts, cost in MAINTENANCE:
        ex("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
            "cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, ?, ?)",
            (asset_ids[code], stamp(starts), stamp(starts + timedelta(days=1)), status, cost,
             stamp(starts)))
    store.connection.commit()
    for rental_id, (score, at) in surveys:
        customer_surveys.record_survey(store, "tester", rental_id, score, at=at)
    for entity_id, detail in ((999999, "not json"), (surveys[0][0], '{"score": 9}')):
        ex("INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('tester', 'customer_survey.recorded', 'rental', ?, ?, ?)",
            (entity_id, detail, stamp(D(1, 10))))
    store.connection.commit(); return store
def model(start, end, depots=DEPOTS, assets=ASSETS):
    depot_of = dict(assets); window = int((end - start).total_seconds())
    booked = {code: 0 for code, _, _ in depots}; counts = {code: 0 for code, _, _ in depots}
    for _, depot in assets: counts[depot] += 1
    revenue = {code: 0 for code, _, _ in depots}; revenue["unattributed"] = 0
    maintenance = {code: 0 for code, _, _ in depots}
    due = {code: 0 for code, _, _ in depots}; overdue = {code: 0 for code, _, _ in depots}
    survey_scores = {code: [] for code, _, _ in depots}; headline = []
    for lines, status, starts, ends, rental, charges, survey in ENTRIES:
        if status in ("confirmed", "fulfilled") and starts < end and ends > start:
            seconds = int((min(ends, end) - max(starts, start)).total_seconds())
            for code in lines: booked[depot_of[code]] += seconds
        for _, amount, at in charges:
            if not start <= at < end: continue
            if not lines: revenue["unattributed"] += amount; continue
            share = (abs(amount) // len(lines)) * (1 if amount >= 0 else -1)
            for code in lines: revenue[depot_of[code]] += share
            first = min(lines, key=lambda code: (depot_of[code], code))
            revenue[depot_of[first]] += amount - share * len(lines)
        if rental is not None and start <= rental[0] < end:
            late = (rental[1] is not None and rental[1] > rental[0]) or \
                (rental[2] == "out" and rental[0] < end)
            for code in lines:
                due[depot_of[code]] += 1; overdue[depot_of[code]] += int(late)
        if survey is not None and start <= survey[1] < end:
            headline.append(survey[0])
            for depot in {depot_of[code] for code in lines}: survey_scores[depot].append(survey[0])
    for code, status, starts, cost in MAINTENANCE:
        if status == "done" and start <= starts < end: maintenance[depot_of[code]] += cost
    def row(code, name, active):
        capacity = counts.get(code, 0) * window; scores = survey_scores.get(code, [])
        return {"depot_code": code, "name": name, "active": bool(active), "asset_count": counts.get(code, 0),
            "booked_seconds": booked.get(code, 0), "capacity_seconds": capacity,
            "utilization_percent": pts(Fraction(booked.get(code, 0) * 100, capacity)) if capacity else None,
            "revenue_cents": revenue.get(code, 0), "maintenance_cost_cents": maintenance.get(code, 0),
            "profit_cents": revenue.get(code, 0) - maintenance.get(code, 0), "due_lines": due.get(code, 0),
            "overdue_lines": overdue.get(code, 0),
            "overdue_rate_percent": pts(Fraction(overdue.get(code, 0) * 100, due[code])) if due.get(code) else None,
            "survey_count": len(scores), "survey_low_score_count": sum(score <= 2 for score in scores),
            "survey_average_score": pts(Fraction(sum(scores), len(scores))) if scores else None}
    rows = [row(code, name, active) for code, name, active in sorted(depots)]
    if revenue["unattributed"]: rows.append(row("unattributed", "Unattributed", 0))
    totals = {key: sum(r[key] for r in rows) for key in ("asset_count", "booked_seconds",
        "revenue_cents", "maintenance_cost_cents", "profit_cents", "due_lines", "overdue_lines")}
    totals.update({"survey_count": len(headline),
        "survey_average_score": pts(Fraction(sum(headline), len(headline))) if headline else None,
        "survey_low_score_count": sum(score <= 2 for score in headline),
        "utilization_percent": pts(Fraction(totals["booked_seconds"] * 100,
            totals["asset_count"] * window)) if totals["asset_count"] else None,
        "overdue_rate_percent": pts(Fraction(totals["overdue_lines"] * 100, totals["due_lines"]))
            if totals["due_lines"] else None})
    return {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": window,
        "depots": rows, "totals": totals, "survey_unreadable_records": UNREADABLE}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227)
    windows = [(D(1, 1), D(4, 1)), (D(1, 6), D(1, 6, 21)), (D(1, 15), D(2, 1)), (D(2, 1), D(2, 2)),
        (D(3, 1), D(3, 20)), (D(12, 1, y=2025), D(1, 5)), (D(1, 25), D(1, 27)), (D(2, 10), D(2, 17))]
    for _ in range(160):
        start = D(12, 15, y=2025) + timedelta(hours=rng.randrange(0, 100 * 24))
        windows.append((start, start + timedelta(hours=rng.randrange(1, 60 * 24))))
    cnt = dict.fromkeys(("unattributed", "no_unattributed", "overdue_none", "over_100",
        "survey_cross", "no_survey", "negative_revenue", "east_revenue"), 0)
    for start, end in windows:
        result = dp.depot_scorecard(store, start, end); assert result == model(start, end)
        codes = [r["depot_code"] for r in result["depots"]]
        cnt["unattributed"] += "unattributed" in codes
        cnt["no_unattributed"] += "unattributed" not in codes
        cnt["overdue_none"] += any(r["overdue_rate_percent"] is None for r in result["depots"])
        cnt["over_100"] += any((r["utilization_percent"] or 0) > 100 for r in result["depots"])
        cnt["survey_cross"] += sum(r["survey_count"] for r in result["depots"]) > \
            result["totals"]["survey_count"]
        cnt["no_survey"] += result["totals"]["survey_count"] == 0
        cnt["negative_revenue"] += any(r["revenue_cents"] < 0 for r in result["depots"])
        cnt["east_revenue"] += next(r for r in result["depots"]
            if r["depot_code"] == "EAST")["revenue_cents"] != 0
    assert all(cnt[key] >= 3 for key in cnt if key != "over_100") and cnt["over_100"] >= 1, cnt
    assert audit_count(store) == before
    assert dp.depot_scorecard(store, "2026-01-05T11:00:00+02:00", " 2026-02-05T09:00:00z ") == \
        model(D(1, 5), D(2, 5))
def test_boundaries_validation_rows_register(store: Store) -> None:
    empty = Store.open(":memory:")
    result = dp.depot_scorecard(empty, D(1, 1), D(2, 1))
    assert result["depots"] == [] and result["totals"]["asset_count"] == 0
    assert result["totals"]["utilization_percent"] is None
    assert result["totals"]["overdue_rate_percent"] is None
    assert result["totals"]["survey_average_score"] is None
    assert result["survey_unreadable_records"] == 0
    insert_depot(empty, "WEST"); insert_depot(empty, "NORTH", active=0)
    rows = dp.depot_scorecard(empty, D(1, 1), D(2, 1))["depots"]
    assert [(r["depot_code"], r["active"], r["utilization_percent"]) for r in rows] == \
        [("NORTH", False, None), ("WEST", True, None)]; empty.close()
    tie = Store.open(":memory:"); depot = insert_depot(tie, "MAIN")
    category = insert_category(tie, "POWER"); customer = insert_customer(tie, "CUST-1")
    asset = insert_asset(tie, "GEN-1", depot, category)
    insert_reservation(tie, customer, [(asset, 10000)], starts_at=stamp(D(1, 5)),
        ends_at=stamp(D(1, 5) + timedelta(seconds=1)), quoted_cents=1); tie.connection.commit()
    tied = dp.depot_scorecard(tie, D(1, 5), D(1, 5) + timedelta(seconds=800))
    assert tied["depots"][0]["booked_seconds"] == 1
    assert tied["depots"][0]["utilization_percent"] == 0.13  # 0.125 half-up
    assert tied["totals"]["utilization_percent"] == 0.13; tie.close()
    seed(store); result = dp.depot_scorecard(store, D(1, 1), D(4, 1))
    assert result == model(D(1, 1), D(4, 1))
    flat = dp.scorecard_rows(result); assert flat == result["depots"]
    assert flat[0] is not result["depots"][0]
    for foreign in ({}, {"depots": "x"}, {"depots": [{"nope": 1}]}, {"depots": [[]]},
            {"depots": None}):
        with raises_code(ValidationError, "bad_report"): dp.scorecard_rows(foreign)  # type: ignore[arg-type]
    for args, code in (((D(2, 1), D(1, 1)), "bad_window"), ((D(1, 1), D(1, 1)), "bad_window"),
            (("junk", "junk"), "bad_time"), ((D(1, 1), "junk"), "bad_time")):
        with raises_code(ValidationError, code): dp.depot_scorecard(store, *args)
    for bad in ("2026-01-01T09:00:00.500Z", "2026-01-01T09:00:00", "2026-01-01", "", "x" * 5000,
            123, 1.5, b"2026-01-01T09:00:00Z", D(1, 1).replace(tzinfo=None),
            D(1, 1).replace(microsecond=500000),
            datetime(2026, 1, 1, 9, tzinfo=OffsetlessTz()),
            datetime(2026, 1, 1, 9, tzinfo=BrokenTz()), datetime(2026, 1, 1, 9, tzinfo=WideTz())):
        for args in ((bad, D(2, 1)), (D(1, 1), bad)):
            with raises_code(ValidationError, "bad_time") as caught:
                dp.depot_scorecard(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    store.connection.execute("UPDATE depots SET name = 'North renamed', active = 0 "
        "WHERE code = 'NORTH'")
    south = store.fetch_one("SELECT id FROM depots WHERE code = 'SOUTH'")["id"]
    store.connection.execute("UPDATE assets SET depot_id = ? WHERE code = 'GEN-1'", (south,))
    store.connection.commit()
    depots = [(code, "North renamed" if code == "NORTH" else name,
        0 if code == "NORTH" else active) for code, name, active in DEPOTS]
    assets = [(code, "SOUTH" if code == "GEN-1" else depot) for code, depot in ASSETS]
    assert dp.depot_scorecard(store, D(1, 1), D(4, 1)) == model(D(1, 1), D(4, 1), depots, assets)
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys); store = Store.open(db)
    cid = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")["id"]
    asset = store.fetch_one("SELECT id FROM assets WHERE code = 'DRILL-1'")["id"]
    ex = store.connection.execute; rental_ids = []
    for lines in (True, False):
        cur = ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
            "deposit_cents, created_at) VALUES (?, '2026-02-02T09:00:00Z', '2026-02-04T09:00:00Z', "
            "'fulfilled', 12000, 0, '2026-02-02T09:00:00Z')", (cid,)); res_id = cur.lastrowid
        if lines: ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 6000, 0)", (res_id, asset))
        cur = ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
            "deposit_held_cents, created_at) VALUES (?, '2026-02-02T09:00:00Z', "
            "'2026-02-04T09:00:00Z', '2026-02-05T09:00:00Z', 'returned', 0, "
            "'2026-02-02T09:00:00Z')", (res_id,)); rental_ids.append(int(cur.lastrowid))
    ex("INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) VALUES "
        "(?, 'rental', 12001, '', '2026-02-02T10:00:00Z')", (rental_ids[0],))
    ex("INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) VALUES "
        "(?, 'delivery', -1, '', '2026-02-03T10:00:00Z')", (rental_ids[0],))
    ex("INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) VALUES "
        "(?, 'other', 333, '', '2026-02-03T10:00:00Z')", (rental_ids[1],))
    store.connection.commit(); customer_surveys.record_survey(store, "tester", rental_ids[0], 1,
        at=D(2, 6))
    expected = dp.depot_scorecard(store, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
    store.close()
    code, doc = run_cli_json(db, capsys, "report", "depot-scorecard",
        "--from", "2026-02-01T00:00:00Z", "--to", "2026-03-01T00:00:00Z")
    assert code == 0 and doc == expected
    by_code = {r["depot_code"]: r for r in doc["depots"]}
    assert by_code["MAIN"]["revenue_cents"] == 12000
    assert by_code["MAIN"]["overdue_rate_percent"] == 100.0
    assert by_code["MAIN"]["survey_average_score"] == 1.0
    assert by_code["MAIN"]["survey_low_score_count"] == 1
    assert by_code["unattributed"]["revenue_cents"] == 333
    code, rows = run_cli_json(db, capsys, "report", "depot-scorecard-rows",
        "--from", "2026-02-01T02:00:00+02:00", "--to", "2026-03-01T02:00:00+02:00")
    assert code == 0 and rows == expected["depots"]
    code, doc = run_cli_json(db, capsys, "report", "depot-scorecard",
        "--from", "2026-03-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and doc["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report",
        "depot-scorecard", "--from", "junk", "--to", "2026-03-01T00:00:00Z")
    assert caught.value.code == 2
