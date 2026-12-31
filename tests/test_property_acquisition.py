"""Property customer acquisition: exact model sweep, boundaries, CLI law."""

# ruff: noqa: I001, E501, E701, E702 -- packed size cap
# fmt: off
from datetime import datetime, timedelta
from fractions import Fraction; import pytest
from conftest import assert_validation_refusals, insert_customer, raises_code, run_cli_json, UTC, stamp, ymd_h as D, fraction_2dp_or_none as present, percent_2dp as pct
from cli_law_helpers import assert_cli_answer, assert_cli_law_tail, assert_foreign_rows_refused, bad_instants, seed_fulfilled_rental, sweep_cases, assert_bad_instants_refused, seeded_unchanged, seed_cli_customer
from kitward import customer_acquisition as ca
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
# code, registered
CUSTOMERS = [("ALPHA-1", D(2025, 1, 5)), ("BRAVO-1", D(2025, 1, 20)), ("CHARLIE-1", D(2025, 2, 1)),
    ("DELTA-1", D(2025, 2, 10)), ("ECHO-1", D(2026, 6, 1)), ("FOXTROT-1", D(2027, 1, 1)),
    ("GOLF-1", D(2025, 5, 1)), ("hotel-1", D(2025, 3, 15)), ("INDIA-1", D(2025, 3, 20)),
    ("JULIET-1", D(2026, 6, 25)), ("KILO-1", D(2026, 5, 1))]
# customer index, checkout, returned or None, charges (kind, cents, at)
RENTALS = [(0, D(2025, 1, 15), D(2025, 1, 17), [("rental", 10001, D(2025, 1, 15)),
        ("damage", -1, D(2025, 1, 16)), ("other", 999999, D(2027, 6, 1))]),
    (0, D(2025, 3, 10), D(2025, 3, 12), [("rental", 20000, D(2025, 3, 10))]),
    (1, D(2025, 4, 20), D(2025, 4, 22), [("rental", 30000, D(2025, 4, 20))]),
    (1, D(2026, 6, 1), None, [("rental", 9000, D(2026, 6, 1))]),
    (3, D(2025, 2, 10, 21), D(2025, 2, 12), [("rental", 40000, D(2025, 2, 10, 21))]),
    (3, D(2025, 2, 20), D(2025, 2, 21), [("damage", -5000, D(2025, 2, 20))]),
    (4, D(2026, 6, 20), D(2026, 6, 22), [("rental", 60000, D(2026, 6, 20))]),
    (4, D(2026, 6, 25), D(2026, 6, 27), []),
    (5, D(2026, 12, 1), D(2026, 12, 3), [("rental", 7777, D(2026, 12, 1))]),
    (6, D(2025, 4, 10), D(2025, 4, 12), [("rental", 1000, D(2025, 4, 10))]),
    (7, D(2025, 4, 14), D(2025, 4, 16), [("rental", 7000, D(2025, 4, 14))]),
    (8, D(2025, 5, 19), D(2025, 5, 21), [("rental", 33333, D(2025, 5, 19))]),
    (8, D(2026, 1, 10), D(2026, 1, 12), [("rental", 10**12, D(2026, 1, 10))]),
    (10, D(2026, 6, 1), None, [("rental", 8000, D(2026, 6, 1))])]
def seed(store):
    ids = []
    for code, reg in CUSTOMERS:
        cid = insert_customer(store, code); ids.append(cid)
        store.connection.execute("UPDATE customers SET created_at = ? WHERE id = ?", (stamp(reg), cid))
    for cust, out, back, charges in RENTALS:
        seed_fulfilled_rental(store, ids[cust], out, back or out + timedelta(days=7),
            back, charges)
    store.connection.commit(); return store
def facts(as_of):
    people = []; excluded = 0; monthly = {}
    for idx, (code, reg) in enumerate(CUSTOMERS):
        if reg > as_of: excluded += 1; continue
        done = []
        for cust, out, back, charges in RENTALS:
            if cust != idx or back is None or back > as_of: continue
            spend = sum(amount for _k, amount, when in charges if when <= as_of)
            done.append((out, spend))
            bucket = monthly.setdefault(out.year * 12 + out.month - 1, [0, 0])
            bucket[0] += 1; bucket[1] += spend
        done.sort(key=lambda item: item[0])
        people.append({"code": code, "reg": reg, "first": done[0][0] if done else None,
            "first_cents": done[0][1] if done else 0, "rentals": len(done),
            "spend": sum(spend for _out, spend in done)})
    return people, monthly, excluded
def wait_stats(group):
    acquired = [p for p in group if p["first"] is not None]
    waits = [Fraction(int((p["first"] - p["reg"]).total_seconds()), 86400) for p in acquired]
    ordered = sorted(waits); mid = len(ordered) // 2
    median = None if not ordered else ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    first_hire = sum(p["first_cents"] for p in acquired)
    return {"registered_customers": len(group), "acquired_customers": len(acquired),
        "waiting_customers": len(group) - len(acquired),
        "conversion_percent": pct(len(acquired), len(group)),
        "acquired_within_30_days": sum(1 for w in waits if 0 <= w <= 30),
        "within_30_days_percent": pct(sum(1 for w in waits if 0 <= w <= 30), len(group)),
        "acquired_within_90_days": sum(1 for w in waits if 0 <= w <= 90),
        "within_90_days_percent": pct(sum(1 for w in waits if 0 <= w <= 90), len(group)),
        "median_days_to_first_hire": present(median),
        "mean_days_to_first_hire": present(Fraction(sum(waits), len(waits)) if waits else None),
        "first_hire_revenue_cents": first_hire,
        "average_first_hire_cents": present(Fraction(first_hire, len(acquired)) if acquired else None)}
def label(index): return f"{index // 12:04d}-{index % 12 + 1:02d}"
def month_start(index): return datetime(index // 12, index % 12 + 1, 1, tzinfo=UTC)
def model(as_of, limit=None):
    people, monthly, excluded = facts(as_of); last = as_of.year * 12 + as_of.month - 1
    cohorts = []
    if people:
        for index in range(min(p["reg"].year * 12 + p["reg"].month - 1 for p in people), last + 1):
            group = [p for p in people if p["reg"].year * 12 + p["reg"].month - 1 == index]
            cohorts.append({"period": label(index), "complete": month_start(index + 1) <= as_of,
                "customer_codes": sorted(p["code"] for p in group), **wait_stats(group)})
    months = []; cumulative = 0
    starts = [p["first"].year * 12 + p["first"].month - 1 for p in people if p["first"]] + list(monthly)
    if starts:
        for index in range(min(starts), last + 1):
            group = [p for p in people if p["first"] and p["first"].year * 12 + p["first"].month - 1 == index]
            cumulative += len(group); first_hire = sum(p["first_cents"] for p in group)
            rentals, revenue = monthly.get(index, [0, 0])
            months.append({"period": label(index), "complete": month_start(index + 1) <= as_of,
                "acquired_customers": len(group), "customer_codes": sorted(p["code"] for p in group),
                "first_hire_revenue_cents": first_hire,
                "average_first_hire_cents": present(Fraction(first_hire, len(group)) if group else None),
                "completed_rentals": rentals, "revenue_cents": revenue,
                "new_customer_revenue_cents": first_hire,
                "returning_customer_revenue_cents": revenue - first_hire,
                "new_customer_share_percent": pct(first_hire, revenue),
                "cumulative_acquired_customers": cumulative})
    acquired = [p for p in people if p["first"] is not None]
    waits = [Fraction(int((p["first"] - p["reg"]).total_seconds()), 86400) for p in acquired]
    bands = dict.fromkeys(("within_30_days", "31_to_90_days", "91_to_365_days", "over_365_days"), 0)
    for p in people:
        if p["first"] is not None: continue
        waited = Fraction(int((as_of - p["reg"]).total_seconds()), 86400)
        bands["within_30_days" if waited <= 30 else "31_to_90_days" if waited <= 90
              else "91_to_365_days" if waited <= 365 else "over_365_days"] += 1
    complete = [row for row in months if row["complete"]]
    latest = complete[-1] if complete else None; previous = complete[-2] if len(complete) >= 2 else None
    growth = present(Fraction((latest["acquired_customers"] - previous["acquired_customers"]) * 100,
        previous["acquired_customers"])) if previous and previous["acquired_customers"] > 0 else None
    stats = wait_stats(people); revenue = sum(bucket[1] for bucket in monthly.values())
    repeat = sum(1 for p in acquired if p["rentals"] >= 2)
    totals = {**stats, "excluded_not_yet_registered_count": excluded,
        "acquired_before_registration_count": sum(1 for w in waits if w < 0),
        "fastest_days_to_first_hire": present(min(waits) if waits else None),
        "slowest_days_to_first_hire": present(max(waits) if waits else None),
        "repeat_customers": repeat, "repeat_rate_percent": pct(repeat, len(acquired)),
        "completed_rentals": sum(p["rentals"] for p in people), "revenue_cents": revenue,
        "new_customer_share_percent": pct(stats["first_hire_revenue_cents"], revenue),
        "waiting_by_age": bands,
        "latest_complete_period": latest["period"] if latest else None,
        "latest_complete_acquired_customers": latest["acquired_customers"] if latest else None,
        "previous_complete_period": previous["period"] if previous else None,
        "previous_complete_acquired_customers": previous["acquired_customers"] if previous else None,
        "growth_percent": growth}
    return {"as_of": stamp(as_of),
        "registration_cohorts": cohorts[-limit:] if limit is not None else cohorts,
        "acquisition_months": months[-limit:] if limit is not None else months, "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    with seeded_unchanged(store, seed):
        seen = dict.fromkeys(("truncated", "excluded", "negative", "growth", "growth_none", "share_none",
            "repeat", "waiting", "empty"), 0)
        band_seen = dict.fromkeys(("within_30_days", "31_to_90_days", "91_to_365_days", "over_365_days"), 0)
        fixed = [D(2024, 12, 1), D(2025, 1, 5), D(2025, 1, 17), D(2025, 2, 1, 0), D(2026, 7, 1), D(2027, 7, 1)]
        cases, _ = sweep_cases([(at, lim) for at in fixed for lim in (None, 1, 1000)],
            lambda rng: (D(2025, 1, 1) + timedelta(days=rng.randrange(0, 1000),
                hours=rng.randrange(0, 24)), rng.choice((None, 1, 3, 1000))), seed=20261227)
        for at, limit in cases:
            got = ca.acquisition_report(store, as_of=stamp(at), limit=limit)
            assert got == model(at, limit)
            totals = model(at)["totals"]
            seen["truncated"] += limit is not None and len(got["registration_cohorts"]) < len(model(at)["registration_cohorts"])
            seen["excluded"] += totals["excluded_not_yet_registered_count"] > 0
            seen["negative"] += totals["acquired_before_registration_count"] > 0
            seen["growth"] += totals["growth_percent"] is not None; seen["growth_none"] += totals["growth_percent"] is None
            seen["share_none"] += totals["new_customer_share_percent"] is None
            seen["repeat"] += totals["repeat_customers"] > 0; seen["waiting"] += totals["waiting_customers"] > 0
            seen["empty"] += totals["registered_customers"] == 0
            for band, count in totals["waiting_by_age"].items(): band_seen[band] += count > 0
    assert all(seen[k] >= 3 for k in seen), seen
    assert all(band_seen[k] >= 3 for k in band_seen), band_seen
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = ca.acquisition_report(store, as_of="2026-07-01T09:00:00Z")
    assert empty["registration_cohorts"] == [] and empty["acquisition_months"] == []
    assert empty["totals"]["registered_customers"] == 0 and empty["totals"]["conversion_percent"] is None
    assert empty["totals"]["growth_percent"] is None and ca.acquisition_rows(empty) == []
    seed(store); at = D(2026, 7, 1)
    assert ca.acquisition_report(store, as_of="2026-07-01T11:00:00+02:00") == model(at)
    assert ca.acquisition_report(store, as_of="2026-07-01t09:00:00z") == model(at)
    assert ca.acquisition_report(store, as_of=at) == model(at)
    single = ca.customer_acquisition(store, " BRAVO-1 ", as_of=stamp(at))
    assert single == {"as_of": stamp(at), "customer_code": "BRAVO-1", "status": "acquired",
        "registered_at": "2025-01-20T09:00:00Z", "acquired_at": "2025-04-20T09:00:00Z",
        "days_to_first_hire": 90.0, "waiting_days": None, "first_hire_cents": 30000,
        "completed_rentals": 1, "spend_cents": 30000, "repeat_customer": False}
    waiting = ca.customer_acquisition(store, "KILO-1", as_of=stamp(at))
    assert waiting["status"] == "waiting" and waiting["first_hire_cents"] is None
    assert waiting["waiting_days"] == 61.0 and waiting["completed_rentals"] == 0
    negative = ca.customer_acquisition(store, "GOLF-1", as_of=stamp(at))
    assert negative["days_to_first_hire"] == -21.0
    rows = ca.acquisition_rows(ca.acquisition_report(store, as_of=stamp(at)))
    keys = ("period", "complete", "acquired_customers", "first_hire_revenue_cents",
        "average_first_hire_cents", "completed_rentals", "revenue_cents",
        "new_customer_revenue_cents", "returning_customer_revenue_cents",
        "new_customer_share_percent", "cumulative_acquired_customers")
    assert rows == [{key: row[key] for key in keys} for row in model(at)["acquisition_months"]]
    assert_foreign_rows_refused(ca.acquisition_rows, {}, {"acquisition_months": "x"}, [], {"acquisition_months": [{"period": "2026-01"}]})
    with raises_code(NotFoundError, "customer_not_found"): ca.customer_acquisition(store, "NOPE", as_of=stamp(at))
    with raises_code(NotFoundError, "customer_not_found"): ca.customer_acquisition(store, "Hotel-1", as_of=stamp(at))
    assert_validation_refusals(
        ("bad_time", lambda: ca.customer_acquisition(store, "FOXTROT-1", as_of=stamp(at))),
        ("bad_int", lambda: ca.acquisition_report(store, as_of="junk", limit=0)),
        ("bad_code", lambda: ca.customer_acquisition(store, "bad code!", as_of="junk")),
        ("bad_time", lambda: ca.customer_acquisition(store, "NOPE", as_of="junk")),
    )
    for bad in (0, -1, 1001, True, 1.5, "3", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            ca.acquisition_report(store, as_of=stamp(at), limit=bad)  # type: ignore[arg-type]
    assert ca.acquisition_report(store, as_of=stamp(at), limit=1) == model(at, 1)
    assert ca.acquisition_report(store, as_of=stamp(at), limit=1000) == model(at, 1000)
    assert_bad_instants_refused(lambda bad: ca.acquisition_report(store, as_of=bad), bad_instants(at))
    with raises_code(ValidationError, "bad_window"):
        ca.acquisition_report(store, as_of="2080-01-01T09:00:00Z")
    now_report = ca.acquisition_report(store)
    assert now_report["totals"]["registered_customers"] >= 10
def test_cli_law(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    store, cid = seed_cli_customer(db, capsys)
    seed_fulfilled_rental(store, cid, "2026-06-01T09:00:00Z", "2026-06-03T09:00:00Z",
        "2026-06-03T09:00:00Z", (("rental", 12345, "2026-06-01T09:00:00Z"),),
        quoted_cents=12345)
    store.connection.commit()
    expected = ca.acquisition_report(store, as_of="2027-07-01T09:00:00Z"); store.close()
    doc = assert_cli_answer(db, capsys,
        ("report", "customer-acquisition", "--at", "2027-07-01T09:00:00Z"),
        expected)
    assert doc["totals"]["acquired_customers"] == 1 and doc["totals"]["revenue_cents"] == 12345
    code, rows = run_cli_json(db, capsys, "report", "customer-acquisition-rows", "--at",
        "2027-07-01T11:00:00+02:00", "--limit", "1")
    assert code == 0 and len(rows) == 1 and rows[0]["period"] == "2027-07"
    assert_cli_law_tail(db, capsys, ("report", "customer-acquisition"),
        bad_int=(("--limit", "0"),),
        junk=(("report", "customer-acquisition", "--at", "junk"),))
