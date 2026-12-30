"""Property lifecycle cost: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone; from fractions import Fraction; from typing import Any; import pytest
from conftest import (OffsetlessTz, audit_count, insert_asset, insert_category, insert_customer, insert_depot, raises_code, run_cli_json, seed_cli)
from kitward import asset_lifecycle_cost as lc; from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc; BANDS = ("recovered", "near", "behind", "deep", "no_revenue", "no_cost")
D = lambda y, m, d, h=9: datetime(y, m, d, h, tzinfo=UTC); stamp = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
def rnd(fr):  # exact fraction to whole, halves away from zero
    mag = abs(fr); return (-1 if fr < 0 else 1) * ((2 * mag.numerator + mag.denominator) // (2 * mag.denominator))
two = lambda fr: rnd(fr * 100) / 100; pct = lambda part, total: None if total <= 0 else two(Fraction(part * 100, total))  # noqa: E731
# code, depot, category, status, in-service, replacement cents
ASSETS = [("OLD-1", "NORTH", "POWER", "available", D(2020, 1, 1, 0), 1000001), ("GEN-1", "NORTH", "POWER", "available", D(2025, 1, 1, 0), 500000), ("GEN-2", "SOUTH", "POWER", "maintenance", D(2025, 7, 2, 0), 333333), ("SAW-1", "SOUTH", "HAND", "retired", D(2024, 6, 15, 0), 200000),
    ("PUMP-1", "EAST", "POWER", "lost", D(2023, 3, 1, 0), 0), ("MIX-1", "NORTH", "HAND", "available", D(2026, 1, 1, 0), 1), ("NEW-1", "SOUTH", "HAND", "available", D(2026, 6, 1, 0), 300000), ("FUT-1", "SOUTH", "HAND", "available", D(2027, 1, 1, 0), 700000),
    ("TIE-A", "NORTH", "HAND", "available", D(2025, 1, 1, 0), 100001), ("TIE-B", "SOUTH", "HAND", "available", D(2025, 1, 1, 0), 100001)]
# status, starts, ends, lines, checked out (None: no rental), charges (cents, at)
RES = [("fulfilled", D(2025, 3, 1), D(2025, 3, 3), ["OLD-1", "SAW-1"], D(2025, 3, 1), [(30001, D(2025, 3, 3)), (-1001, D(2025, 3, 4)), (0, D(2025, 3, 3))]),
    ("fulfilled", D(2025, 4, 1), D(2025, 4, 11), ["GEN-1"], D(2025, 4, 1), [(120000, D(2025, 4, 11))]),
    ("fulfilled", D(2025, 5, 1), D(2025, 5, 2), [], D(2025, 5, 1), [(777, D(2025, 5, 2)), (-77, D(2025, 5, 3))]),
    ("confirmed", D(2026, 2, 1), D(2026, 2, 10), ["GEN-2", "MIX-1", "OLD-1"], D(2026, 2, 1), [(40003, D(2026, 2, 5)), (333, D(2027, 1, 1))]),
    ("draft", D(2025, 5, 1), D(2025, 5, 3), ["SAW-1"], None, []), ("cancelled", D(2025, 6, 1), D(2025, 6, 3), ["GEN-1"], None, []), ("expired", D(2024, 3, 1), D(2024, 3, 3), ["PUMP-1"], None, []), ("confirmed", D(2025, 4, 5), D(2025, 4, 20), ["GEN-1"], None, []),
    ("fulfilled", D(2024, 1, 10), D(2024, 1, 12), ["PUMP-1"], D(2024, 1, 10), [(10**12, D(2024, 1, 12)), (-5000, D(2024, 1, 13))]),
    ("fulfilled", D(2024, 7, 1), D(2024, 7, 2), ["SAW-1"], D(2024, 7, 1), [(-20001, D(2024, 7, 2))]),
    ("confirmed", D(2026, 5, 1), D(2026, 5, 3), ["NEW-1"], D(2026, 5, 1), [(5000, D(2026, 5, 3))]), ("fulfilled", D(2025, 8, 1), D(2025, 8, 2), ["GEN-2"], D(2025, 8, 1), [(1, D(2025, 8, 2))]),
    ("fulfilled", D(2025, 12, 30), D(2026, 1, 3), ["MIX-1"], D(2025, 12, 30), [(999, D(2026, 1, 3))]), ("fulfilled", D(2025, 4, 11), D(2025, 4, 13), ["GEN-1"], D(2025, 4, 11), [(2000, D(2025, 4, 13))]),
    ("fulfilled", D(2026, 6, 10), D(2026, 6, 12), ["NEW-1"], D(2026, 6, 10), [(10001, D(2026, 6, 12))])]
ORDERS = [("OLD-1", "done", 50000, D(2025, 6, 1), D(2025, 6, 2)), ("OLD-1", "scheduled", 7000, D(2026, 2, 1), D(2026, 2, 2)), ("OLD-1", "in_progress", 9000, D(2025, 12, 1), D(2026, 3, 1)), ("OLD-1", "cancelled", 111, D(2025, 1, 1), D(2025, 1, 2)),
    ("GEN-1", "done", 10000, D(2025, 6, 1), D(2025, 6, 3)), ("GEN-1", "done", 20000, D(2027, 1, 1), D(2027, 1, 2)), ("GEN-2", "done", 60000, D(2025, 9, 1), D(2025, 10, 1)), ("GEN-2", "in_progress", 3000, D(2025, 8, 15), D(2025, 9, 15)),
    ("SAW-1", "done", 250000, D(2024, 8, 1), D(2024, 8, 5)), ("PUMP-1", "done", 4000, D(2024, 2, 1), D(2024, 2, 2)), ("MIX-1", "scheduled", 5, D(2026, 1, 2), D(2026, 1, 3)), ("NEW-1", "done", 8000, D(2026, 5, 15), D(2026, 5, 16)),
    ("FUT-1", "done", 12345, D(2026, 1, 1), D(2026, 1, 2))]  # asset, status, cost, starts, ends
BY_CODE = {a[0]: a for a in ASSETS}
def seed(store):
    depots = {c: insert_depot(store, c, active=0 if c == "EAST" else 1) for c in ("NORTH", "SOUTH", "EAST", "WEST")}
    cats = {c: insert_category(store, c) for c in ("POWER", "HAND", "EMPTY")}; cust = insert_customer(store, "CUST-1"); ids = {}
    for code, depot, cat, status, created, repl in ASSETS:
        ids[code] = insert_asset(store, code, depots[depot], cats[cat], status=status, replacement_cents=repl); store.connection.execute("UPDATE assets SET created_at = ? WHERE code = ?", (stamp(created), code))
    for rid, (status, starts, ends, lines, out, charges) in enumerate(RES, 1):
        store.connection.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?)", (rid, cust, stamp(starts), stamp(ends), status, stamp(starts)))
        for code in lines: store.connection.execute("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)", (rid, ids[code]))
        if out is not None:
            returned = ends if status == "fulfilled" else None
            store.connection.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (rid, rid, stamp(out), stamp(ends), stamp(returned) if returned else None, "returned" if returned else "out", stamp(starts)))
            for amount, when in charges: store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, 'rental', ?, ?)", (rid, amount, stamp(when)))
    for code, status, cost, starts, ends in ORDERS: store.connection.execute("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, ?, ?)", (ids[code], stamp(starts), stamp(ends), status, cost, stamp(starts)))
    store.connection.commit(); return store
def merged(blocks):  # covered seconds, overlaps once
    total = 0; cur = None
    for starts, ends in sorted(blocks):
        if cur is None or starts > cur[1]: total += int((cur[1] - cur[0]).total_seconds()) if cur else 0; cur = [starts, ends]
        else: cur[1] = max(cur[1], ends)
    return total + (int((cur[1] - cur[0]).total_seconds()) if cur else 0)
def model(moment, life=10, salvage=10, depot=None, cat=None, limit=None):
    excluded = [a for a in ASSETS if a[4] > moment]; scope = [a for a in ASSETS if a[4] <= moment and depot in (None, a[1]) and cat in (None, a[2])]; codes = {a[0] for a in scope}
    revenue = dict.fromkeys(codes, 0); unattributed = total_charges = 0
    for _, _, _, lines, _out, charges in RES:
        for amount, when in charges:
            if when > moment: continue
            total_charges += amount
            if not lines: unattributed += amount; continue
            ordered = sorted(lines, key=lambda c: (BY_CODE[c][1], c)); share = abs(amount) // len(ordered); share = -share if amount < 0 else share
            for i, code in enumerate(ordered):
                if code in revenue: revenue[code] += share + (amount - share * len(ordered) if i == 0 else 0)
    entries = []
    for code, dep, category, status, created, repl in scope:
        age = int((moment - created).total_seconds()); life_sec = life * 365 * 86400; salv = rnd(Fraction(repl * salvage, 100)); base = repl - salv; consumed = min(age, life_sec)
        accum = rnd(Fraction(base * consumed, life_sec)); done = [o for o in ORDERS if o[0] == code and o[1] == "done" and o[3] <= moment]; opened = [o for o in ORDERS if o[0] == code and o[1] in ("scheduled", "in_progress")]
        maint = sum(o[2] for o in done); cost = accum + maint; rev = revenue[code]; net = rev - cost
        downtime = merged([(max(o[3], created), min(o[4], moment)) for o in ORDERS if o[0] == code and o[1] in ("done", "in_progress") and min(o[4], moment) > max(o[3], created)])
        booked = merged([(max(r[1], created), min(r[2], moment)) for r in RES if r[0] in ("confirmed", "fulfilled") and code in r[3] and min(r[2], moment) > max(r[1], created)])
        hires = sum(1 for r in RES if r[4] is not None and r[4] <= moment and code in r[3]); remaining = max(0, life_sec - age)
        if cost <= 0: band, recovery = "no_cost", None
        elif rev <= 0: band, recovery = "no_revenue", Fraction(rev * 100, cost)
        else:
            recovery = Fraction(rev * 100, cost); band = "recovered" if recovery >= 100 else "near" if recovery >= 75 else "behind" if recovery >= 40 else "deep"
        proj_maint = proj_total = proj_net = None
        if age > 0:
            proj_maint = rnd(Fraction(maint * remaining, age)); proj_total = base + maint + proj_maint; proj_net = rev + rnd(Fraction(rev * remaining, age)) - proj_total
        reasons = [name for name, applies in (("past_planning_life", age >= life_sec), ("fully_depreciated", accum >= base and base > 0), ("maintenance_exceeds_depreciation", maint > accum and maint > 0),
            ("never_hired", hires == 0), ("downtime_high", age > 0 and downtime * 10 >= age), ("cost_not_recovered", band in ("deep", "no_revenue"))) if applies]
        entries.append({"asset_code": code, "depot_code": dep, "category_code": category, "status": status, "in_service_at": stamp(created), "age_days": two(Fraction(age, 86400)),
            "life_years": life, "life_consumed_percent": two(Fraction(consumed * 100, life_sec)), "replacement_cents": repl, "salvage_cents": salv,
            "depreciable_base_cents": base, "accumulated_depreciation_cents": accum, "book_value_cents": repl - accum, "maintenance_orders": len(done),
            "maintenance_cents": maint, "committed_maintenance_orders": len(opened), "committed_maintenance_cents": sum(o[2] for o in opened),
            "downtime_days": two(Fraction(downtime, 86400)), "lifecycle_cost_cents": cost, "hires": hires, "booked_days": two(Fraction(booked, 86400)),
            "revenue_cents": rev, "net_position_cents": net, "cost_recovery_percent": two(recovery) if recovery is not None else None, "band": band,
            "cost_per_booked_day_cents": two(Fraction(cost * 86400, booked)) if booked else None, "revenue_per_booked_day_cents": two(Fraction(rev * 86400, booked)) if booked else None,
            "annualised_cost_cents": rnd(Fraction(cost * 365 * 86400, age)) if age else None, "remaining_life_days": two(Fraction(remaining, 86400)),
            "projected_maintenance_cents": proj_maint, "projected_total_lifecycle_cents": proj_total, "projected_net_position_cents": proj_net, "reasons": reasons})
    entries.sort(key=lambda e: (e["net_position_cents"], e["asset_code"]))
    for rank, entry in enumerate(entries, 1): entry["rank"] = rank
    def rollup(registered, key):
        rows = []
        for code in sorted(registered):
            group = [e for e in entries if e[key] == code]; gcost = sum(e["lifecycle_cost_cents"] for e in group); grev = sum(e["revenue_cents"] for e in group)
            rows.append({key: code, "asset_count": len(group), "replacement_cents": sum(e["replacement_cents"] for e in group), "accumulated_depreciation_cents": sum(e["accumulated_depreciation_cents"] for e in group),
                "maintenance_cents": sum(e["maintenance_cents"] for e in group), "lifecycle_cost_cents": gcost, "revenue_cents": grev, "net_position_cents": grev - gcost, "cost_recovery_percent": pct(grev, gcost)})
        return rows
    total_cost = sum(e["lifecycle_cost_cents"] for e in entries); total_rev = sum(e["revenue_cents"] for e in entries)
    projected = [e for e in entries if e["projected_total_lifecycle_cents"] is not None]
    totals = {"asset_count": len(entries), "replacement_cents": sum(e["replacement_cents"] for e in entries), "salvage_cents": sum(e["salvage_cents"] for e in entries),
        "accumulated_depreciation_cents": sum(e["accumulated_depreciation_cents"] for e in entries), "book_value_cents": sum(e["book_value_cents"] for e in entries),
        "maintenance_cents": sum(e["maintenance_cents"] for e in entries), "committed_maintenance_cents": sum(e["committed_maintenance_cents"] for e in entries),
        "lifecycle_cost_cents": total_cost, "revenue_cents": total_rev, "unattributed_revenue_cents": unattributed, "total_charges_cents": total_charges,
        "net_position_cents": total_rev - total_cost, "cost_recovery_percent": pct(total_rev, total_cost), "hires": sum(e["hires"] for e in entries),
        "projected_asset_count": len(projected), "projected_total_lifecycle_cents": sum(e["projected_total_lifecycle_cents"] for e in projected),
        "projected_net_position_cents": sum(e["projected_net_position_cents"] for e in projected),
        "excluded_not_in_service_count": len(excluded), "excluded_not_in_service_cents": sum(a[5] for a in excluded)}
    return {"as_of": stamp(moment), "life_years": life, "salvage_percent": salvage, "assets": entries[:limit] if limit is not None else entries, "totals": totals,
        "by_band": {band: sum(e["band"] == band for e in entries) for band in BANDS}, "by_depot": rollup(("NORTH", "SOUTH", "EAST", "WEST"), "depot_code"),
        "by_category": rollup(("POWER", "HAND", "EMPTY"), "category_code")}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227)
    seen = dict.fromkeys((*BANDS, "past", "fully", "maint_exceeds", "never", "downtime", "not_recovered", "truncated", "filtered", "excluded", "unattributed", "no_projection", "zero_booked", "tie"), 0)
    cases = [(D(2026, 1, 1, 0), 10, 10, None, None, None), (D(2025, 1, 1, 0), 5, 10, None, None, None), (D(2025, 5, 1, 0), 50, 90, None, None, 3), (D(2026, 6, 1, 0), 5, 10, "NORTH", None, None),
        (D(2024, 2, 1, 0), 1, 0, None, "POWER", 1), (D(2028, 1, 1, 0), 1, 0, None, None, None), (D(2023, 1, 1, 0), 10, 10, None, None, None), (D(2026, 7, 1, 0), 3, 33, "WEST", None, None), (D(2026, 7, 1, 0), 2, 0, None, "EMPTY", 1000)]
    for _ in range(160):
        moment = D(2023, 6, 1, 0) + timedelta(days=rng.randrange(0, 1800), hours=rng.randrange(0, 24))
        cases.append((moment, rng.choice((1, 2, 3, 5, 10, 50)), rng.choice((0, 10, 33, 90)),
            rng.choice((None, None, "NORTH", "EAST", "WEST")), rng.choice((None, None, "POWER", "EMPTY")), rng.choice((None, 1, 3, 1000))))
    for moment, life, salvage, depot, cat, limit in cases:
        got = lc.lifecycle_cost_report(store, as_of=stamp(moment), life_years=life, salvage_percent=salvage, depot_code=depot, category_code=cat, limit=limit)
        assert got == model(moment, life, salvage, depot, cat, limit); full = model(moment, life, salvage, depot, cat)
        for entry in full["assets"]:
            seen[entry["band"]] += 1
            for key, reason in (("past", "past_planning_life"), ("fully", "fully_depreciated"), ("maint_exceeds", "maintenance_exceeds_depreciation"),
                    ("never", "never_hired"), ("downtime", "downtime_high"), ("not_recovered", "cost_not_recovered")): seen[key] += reason in entry["reasons"]
            seen["no_projection"] += entry["projected_total_lifecycle_cents"] is None; seen["zero_booked"] += entry["booked_days"] == 0
        nets = [e["net_position_cents"] for e in full["assets"]]; seen["tie"] += len(nets) != len(set(nets))
        seen["truncated"] += limit is not None and len(got["assets"]) < len(full["assets"]); seen["filtered"] += depot is not None or cat is not None
        seen["excluded"] += full["totals"]["excluded_not_in_service_count"] > 0; seen["unattributed"] += full["totals"]["unattributed_revenue_cents"] != 0
        if depot is None and cat is None:  # unfiltered: attributed plus line-less equals every charge
            assert full["totals"]["revenue_cents"] + full["totals"]["unattributed_revenue_cents"] == full["totals"]["total_charges_cents"]
    assert audit_count(store) == before; assert all(seen[k] >= 3 for k in seen), seen
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = lc.lifecycle_cost_report(store, as_of="2026-01-01T00:00:00Z")
    assert empty["assets"] == [] and empty["by_depot"] == [] and empty["by_category"] == [] and empty["totals"]["asset_count"] == 0 and empty["totals"]["cost_recovery_percent"] is None and empty["by_band"] == dict.fromkeys(BANDS, 0)
    seed(store); moment = D(2026, 6, 1, 0); full = model(moment, 5, 10)
    assert lc.lifecycle_cost_report(store, as_of="2026-06-01T02:00:00+02:00", life_years=5) == full; assert lc.lifecycle_cost_report(store, as_of="2026-06-01t00:00:00z", life_years=5) == full
    assert lc.lifecycle_cost_report(store, as_of=" 2026-06-01T00:00:00Z ", life_years=5) == full; assert lc.lifecycle_cost_report(store, as_of=moment, life_years=5) == full
    now = lc.lifecycle_cost_report(store); assert now == model(datetime.strptime(now["as_of"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC))
    single = lc.asset_lifecycle_cost(store, " GEN-1 ", as_of=stamp(moment), life_years=5)
    assert single == {"as_of": stamp(moment), "life_years": 5, "salvage_percent": 10, **next(e for e in full["assets"] if e["asset_code"] == "GEN-1")}
    born = lc.asset_lifecycle_cost(store, "MIX-1", as_of="2026-01-01T00:00:00Z")  # age zero: no cost, no projection
    assert born["age_days"] == 0 and born["band"] == "no_cost" and born["projected_total_lifecycle_cents"] is None and born["annualised_cost_cents"] is None
    rows = lc.lifecycle_cost_rows(lc.lifecycle_cost_report(store, as_of=stamp(moment), life_years=5, limit=2))
    assert [r["asset_code"] for r in rows] == [e["asset_code"] for e in full["assets"][:2]]
    assert all(rows[i][k] == full["assets"][i][k] for i in range(2) for k in rows[i]) and "reasons" not in rows[0]
    for foreign in ({}, {"assets": "x"}, {"assets": [{"nope": 1}]}, []):
        with raises_code(ValidationError, "bad_report"): lc.lifecycle_cost_rows(foreign)  # type: ignore[arg-type]
    for code in ("NOPE-1", "gen-1"):
        with raises_code(NotFoundError, "asset_not_found"): lc.asset_lifecycle_cost(store, code, as_of=stamp(moment))
    with raises_code(ValidationError, "bad_time"): lc.asset_lifecycle_cost(store, "FUT-1", as_of=stamp(moment))
    with raises_code(ValidationError, "bad_code"): lc.asset_lifecycle_cost(store, "not a code!", as_of="junk", life_years=0)
    # precedence: as_of, life, salvage, limit, depot, category
    for kwargs, error, code in (({"as_of": "junk", "life_years": 0}, ValidationError, "bad_time"),
            ({"as_of": stamp(moment), "life_years": 0, "salvage_percent": 91}, ValidationError, "bad_int"),
            ({"as_of": stamp(moment), "salvage_percent": 91, "limit": 0}, ValidationError, "bad_int"),
            ({"as_of": stamp(moment), "limit": 0, "depot_code": "NOPE"}, ValidationError, "bad_int"),
            ({"as_of": stamp(moment), "depot_code": "NOPE", "category_code": "NOPE"}, NotFoundError, "depot_not_found"),
            ({"as_of": stamp(moment), "category_code": "NOPE"}, NotFoundError, "category_not_found")):
        with raises_code(error, code): lc.lifecycle_cost_report(store, **kwargs)  # type: ignore[arg-type]
    for field, bads in (("life_years", (0, 51)), ("salvage_percent", (-1, 91)), ("limit", (0, 1001))):
        for bad in (*bads, True, 1.5, "3", None, 10**5000):
            if field == "limit" and bad is None: continue
            with raises_code(ValidationError, "bad_int") as caught: lc.lifecycle_cost_report(store, as_of=stamp(moment), **{field: bad})  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    for life, salvage in ((1, 0), (50, 90)):
        assert lc.lifecycle_cost_report(store, as_of=stamp(moment), life_years=life, salvage_percent=salvage, limit=1000) == model(moment, life, salvage, None, None, 1000)
    assert lc.lifecycle_cost_report(store, as_of=stamp(moment), depot_code=" NORTH ", category_code=" POWER ") == model(moment, 10, 10, "NORTH", "POWER")
    for field, code in (("depot_code", "depot_not_found"), ("category_code", "category_not_found")):
        with raises_code(NotFoundError, code): lc.lifecycle_cost_report(store, as_of=stamp(moment), **{field: "north"})  # type: ignore[arg-type]
        with raises_code(ValidationError, "bad_code"): lc.lifecycle_cost_report(store, as_of=stamp(moment), **{field: "not a code!"})  # type: ignore[arg-type]
    for bad in ("2026-06-01T00:00:00.500Z", "2026-06-01T00:00:00", "2026-06-01", "", "x" * 5000, 20260601, b"2026-06-01",
            datetime(2026, 6, 1), datetime(2026, 6, 1, tzinfo=OffsetlessTz()), datetime(2026, 6, 1, 0, 0, 0, 500000, tzinfo=UTC)):
        with raises_code(ValidationError, "bad_time") as caught: lc.lifecycle_cost_report(store, as_of=bad)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys); store = Store.open(db)
    asset = store.fetch_one("SELECT id FROM assets WHERE code = 'DRILL-1'")["id"]; cust = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")["id"]
    store.connection.execute("UPDATE assets SET created_at = '2025-01-01T00:00:00Z' WHERE id = ?", (asset,))
    store.connection.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) VALUES (1, ?, '2026-02-10T09:00:00Z', '2026-02-12T09:00:00Z', 'fulfilled', '2026-02-01T09:00:00Z')", (cust,))
    store.connection.execute("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (1, ?, 2500, 10000)", (asset,))
    store.connection.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, created_at) VALUES (1, 1, '2026-02-10T09:00:00Z', '2026-02-12T09:00:00Z', '2026-02-12T09:00:00Z', 'returned', '2026-02-01T09:00:00Z')")
    store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (1, 'rental', 30001, '2026-02-10T09:00:00Z')")
    store.connection.execute("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, cost_cents, created_at) VALUES (?, 'service', '2026-02-11T09:00:00Z', '2026-02-12T09:00:00Z', 'done', 1000, '2026-02-01T09:00:00Z')", (asset,))
    store.connection.commit(); expected = lc.lifecycle_cost_report(store, as_of="2026-03-01T00:00:00Z", life_years=5, depot_code="MAIN"); store.close()
    code, doc = run_cli_json(db, capsys, "report", "asset-lifecycle-cost", "--at", "2026-03-01T00:00:00Z", "--life-years", "5", "--depot", "MAIN")
    assert code == 0 and doc == expected and doc["assets"][0]["revenue_cents"] == 30001 and doc["salvage_percent"] == 10
    code, rows = run_cli_json(db, capsys, "report", "asset-lifecycle-cost-rows", "--at", "2026-03-01T02:00:00+02:00", "--category", "TOOLS", "--limit", "1")
    assert code == 0 and len(rows) == 1 and rows[0]["asset_code"] == "DRILL-1" and rows[0]["revenue_cents"] == 30001
    code, doc = run_cli_json(db, capsys, "report", "asset-lifecycle-cost", "--at", "2026-03-01T00:00:00Z", "--depot", "NOPE")
    assert code == 1 and doc["error"] == "depot_not_found"
    for extra in (("--limit", "0"), ("--life-years", "0"), ("--life-years", "51")):
        code, doc = run_cli_json(db, capsys, "report", "asset-lifecycle-cost", "--at", "2026-03-01T00:00:00Z", *extra); assert code == 2 and doc["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "asset-lifecycle-cost", "--at", "junk")
    assert caught.value.code == 2
