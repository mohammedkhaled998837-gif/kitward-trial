"""Property damage analytics: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702, SIM905 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone; import pytest
from fractions import Fraction; from statistics import median; from typing import Any
from conftest import (audit_count, insert_asset, insert_category, insert_charge,
    insert_customer, insert_depot, insert_returned_rental, raises_code, run_cli_json, seed_cli)
from kitward import damage_analytics as dmg
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def M(m, d, h=9): return datetime(2026, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rnd(fr):  # exact fraction to 2dp, half away from zero
    scaled = abs(fr * 100)
    return (-1 if fr < 0 else 1) * ((2 * scaled.numerator + scaled.denominator)
                                    // (2 * scaled.denominator)) / 100
def pct(part, total): return None if total <= 0 else rnd(Fraction(part * 100, total))
ASSETS = {"GEN-1": ("NORTH", "POWER", "available"), "DRILL-1": ("NORTH", "LIFT", "available"),
          "SAW-1": ("SOUTH", "LIFT", "retired"), "VAN-1": ("SOUTH", "POWER", "available"), "OLD-1": ("EAST", "POWER", "lost")}
RENTALS = [(1, ["GEN-1", "SAW-1"], M(1, 10)), (1, ["GEN-1"], M(2, 5)), (2, ["VAN-1"], M(2, 12)),
           (2, ["DRILL-1", "GEN-1", "SAW-1"], M(3, 3)), (1, [], M(3, 15)), (3, ["OLD-1"], M(3, 20)),
           (2, ["SAW-1"], M(1, 20)), (1, ["VAN-1", "OLD-1"], M(2, 20)), (3, ["DRILL-1"], M(4, 10))]
CHARGES = [(1, 10001, M(1, 10, 10)), (1, -1001, M(1, 20, 10)), (2, 20000, M(2, 5, 10)), (3, 30000, M(2, 12, 10)),
           (4, 100, M(3, 3, 10)), (4, -100, M(3, 4, 10)), (5, 777, M(3, 15, 10)), (5, -77, M(3, 16, 10)),
           (6, 250000, M(3, 20, 10)), (7, 0, M(1, 20, 10)), (8, 9999, M(2, 20, 10)), (9, 5000, M(4, 10, 10)),
           (2, 12345, M(1, 1, 0)), (3, 999999, M(4, 1, 0))]
INSPECTIONS = [("GEN-1", 1, "fail", 25000, M(1, 10, 11)), ("SAW-1", 1, "pass", 3000, M(1, 11, 11)),
               ("GEN-1", 2, "pass", 0, M(2, 6, 11)), ("VAN-1", 3, "fail", 60000, M(2, 12, 11)),
               ("GEN-1", None, "fail", 5000, M(3, 20, 11)), ("DRILL-1", 4, "fail", 9999, M(3, 3, 11)),
               ("DRILL-1", None, "pass", 10000, M(3, 4, 11)), ("OLD-1", 6, "fail", 200000, M(3, 20, 11)),
               ("SAW-1", 7, "pass", 0, M(1, 1, 0)), ("VAN-1", 8, "fail", 49999, M(2, 20, 11))]
CLAIMS = [(2, "GEN-1", "settled", 25000, 20000, M(2, 6), M(2, 20)), (3, "VAN-1", "settled", 40000, 30000, M(2, 13), M(3, 15)),
          (1, "SAW-1", "open", 8000, None, M(1, 12), None), (6, "OLD-1", "rejected", 6000, None, M(3, 21), None),
          (4, "DRILL-1", "assessed", 12345, 0, M(3, 5), None), (4, "GEN-1", "approved", 50000, 45000, M(3, 6), None),
          (8, "VAN-1", "settled", 10000, 10000, M(2, 21), M(2, 22, 21)), (7, "SAW-1", "settled", 0, 0, M(1, 21), M(1, 21)),
          (5, "GEN-1", "open", 3333, None, M(3, 16), None), (9, "DRILL-1", "open", 7000, None, M(4, 11), None)]
COUNTERS = ("inspections failed_inspections inspection_damage_cents damage_events charge_gross_cents "
            "charge_credits_cents claims claimed_cents assessed_cents settled_claims "
            "settled_recovery_cents rentals_returned").split()
BANDS = [("minor", 0, 10000), ("moderate", 10000, 50000), ("major", 50000, 200000), ("severe", 200000, None)]
def world(store):
    depots = {c: insert_depot(store, c, active=int(c != "EAST")) for c in "NORTH SOUTH EAST".split()}
    cats = {c: insert_category(store, c) for c in "POWER LIFT EMPTYCAT".split()}
    assets = {code: insert_asset(store, code, depots[d], cats[c], status=s) for code, (d, c, s) in ASSETS.items()}
    customers = {i: insert_customer(store, f"CUST-{i}", blocked=int(i == 3)) for i in range(1, 5)}
    for rid, (cust, lines, returned) in enumerate(RENTALS, 1):
        insert_returned_rental(store, rid, customers[cust], [assets[c] for c in lines],
            checked_out_at=stamp(returned - timedelta(days=2)), due_at=stamp(returned), deposit_held_cents=0)
    for rid, amount, at in CHARGES: insert_charge(store, rid, "damage", amount, stamp(at))
    insert_charge(store, 4, "cleaning", 4000, stamp(M(3, 3, 10))); insert_charge(store, 1, "rental", 50000, stamp(M(1, 10, 10)))
    for code, rid, result, damage, at in INSPECTIONS:
        store.connection.execute("INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?)", (assets[code], rid, result, damage, stamp(at)))
    for rid, code, status, claimed, assessed, created, settled in CLAIMS:
        store.connection.execute("INSERT INTO claims(rental_id, asset_id, status, claimed_cents, assessed_cents, "
            "created_at, settled_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (rid, assets[code], status, claimed, assessed, stamp(created), stamp(settled) if settled else None))
    return store
def blank(): return {**dict.fromkeys(COUNTERS, 0), "settled_claimed_cents": 0}
def finish(entry):
    entry["charge_net_cents"] = entry["charge_gross_cents"] - entry["charge_credits_cents"]
    entry["fail_percent"] = pct(entry["failed_inspections"], entry["inspections"])
    entry["recovery_percent"] = pct(entry["settled_recovery_cents"], entry["settled_claimed_cents"]); return entry
def month_keys(start, end):
    keys, year, month = [], start.year, start.month
    while (year, month) <= (end.year, end.month):
        if (year, month) == (end.year, end.month) and end == end.replace(day=1, hour=0, minute=0, second=0): break
        keys.append(f"{year:04d}-{month:02d}"); month += 1
        if month > 12: year, month = year + 1, 1
    return keys
def model(start, end, depot=None, category=None, limit=None):
    scoped = [c for c, (d, cat, _s) in ASSETS.items() if (depot is None or d == depot) and (category is None or cat == category)]
    filtered = depot is not None or category is not None
    by_asset = {c: {"asset_code": c, "depot_code": ASSETS[c][0], "category_code": ASSETS[c][1],
                    "status": ASSETS[c][2], **blank(), "_dmg": set()} for c in scoped}
    by_customer: dict[str, Any] = {}; keys = month_keys(start, end)
    by_month = {k: {"month": k, **blank()} for k in keys}; totals = blank()
    severity = {n: {"band": n, "event_count": 0, "amount_cents": 0} for n, _l, _h in BANDS}
    by_status = {s: {"count": 0, "claimed_cents": 0, "assessed_cents": 0} for s in "open assessed approved settled rejected".split()}
    def customer(code): return by_customer.setdefault(code, {"customer_code": code, **blank(), "_dmg": set()})
    def band(amount):
        for name, low, high in BANDS:
            if amount >= low and (high is None or amount < high):
                severity[name]["event_count"] += 1; severity[name]["amount_cents"] += amount; return
    for code, _rid, result, damage, at in INSPECTIONS:
        if code not in by_asset or not start <= at < end: continue
        for entry in (by_asset[code], by_month[stamp(at)[:7]], totals):
            entry["inspections"] += 1; entry["failed_inspections"] += result == "fail"
            entry["inspection_damage_cents"] += damage; entry["damage_events"] += damage > 0
        if damage > 0: band(damage)
    damaged: set[int] = set(); excluded = 0
    for rid, amount, at in CHARGES:
        if not start <= at < end: continue
        cust, lines, _ret = RENTALS[rid - 1]; code = f"CUST-{cust}"
        ordered = sorted(lines, key=lambda c: (ASSETS[c][0], c))
        if not ordered:
            if filtered: excluded += amount; continue
            shares = [(None, amount)]
        else:
            each = abs(amount) // len(ordered); each = -each if amount < 0 else each
            shares = [(c, each + (amount - each * len(ordered) if i == 0 else 0)) for i, c in enumerate(ordered) if not filtered or c in by_asset]
        for asset_code, share in shares:
            targets = [by_month[stamp(at)[:7]], totals, customer(code)]
            if asset_code is not None: targets.append(by_asset[asset_code])  # asset view when attributed
            for entry in targets:
                entry["charge_gross_cents"] += max(share, 0); entry["charge_credits_cents"] += max(-share, 0)
            if share > 0:
                damaged.add(rid); customer(code)["_dmg"].add(rid)
                if asset_code is not None: by_asset[asset_code]["_dmg"].add(rid)
    assessed_claimed = 0; lags = []
    for rid, code, status, claimed, assessed, created, settled in CLAIMS:
        if code not in by_asset or not start <= created < end: continue
        by_status[status]["count"] += 1; by_status[status]["claimed_cents"] += claimed
        by_status[status]["assessed_cents"] += assessed or 0
        if assessed is not None: assessed_claimed += claimed
        cust = f"CUST-{RENTALS[rid - 1][0]}"  # claim customer via its rental
        for entry in (by_asset[code], by_month[stamp(created)[:7]], totals, customer(cust)):
            entry["claims"] += 1; entry["claimed_cents"] += claimed
            entry["assessed_cents"] += assessed or 0; entry["damage_events"] += 1
            if status == "settled":
                entry["settled_claims"] += 1; entry["settled_recovery_cents"] += assessed or 0
                entry["settled_claimed_cents"] += claimed
        band(claimed)
        if status == "settled" and settled: lags.append(int((settled - created).total_seconds()))
    returned_ids: set[int] = set(); scoped_rentals: set[int] = set()
    for rid, (_cust, lines, returned) in enumerate(RENTALS, 1):
        if not start <= returned < end: continue
        for code in lines:
            if code in by_asset: by_asset[code]["rentals_returned"] += 1; scoped_rentals.add(rid)
    for rid, (cust, _lines, returned) in enumerate(RENTALS, 1):
        if not start <= returned < end or (filtered and rid not in scoped_rentals): continue
        returned_ids.add(rid); totals["rentals_returned"] += 1
        by_month[stamp(returned)[:7]]["rentals_returned"] += 1; customer(f"CUST-{cust}")["rentals_returned"] += 1
    asset_rows = []
    for entry in by_asset.values():
        entry["damaged_rentals"] = len(entry.pop("_dmg")); asset_rows.append(finish(entry))
    asset_rows.sort(key=lambda e: (-e["charge_net_cents"], -e["inspection_damage_cents"], e["asset_code"]))
    net_total = totals["charge_gross_cents"] - totals["charge_credits_cents"]
    for rank, entry in enumerate(asset_rows, 1):
        entry["rank"] = rank; entry["share_of_net_damage_percent"] = pct(entry["charge_net_cents"], net_total)
    def rollup(key):
        grouped: dict[str, Any] = {}
        for entry in asset_rows:
            row = grouped.setdefault(entry[key], {key: entry[key], **blank(), "damaged_rentals": 0})
            for field in (*COUNTERS, "damaged_rentals", "settled_claimed_cents"): row[field] += entry[field]
        return sorted((finish(r) for r in grouped.values()), key=lambda r: (-r["charge_net_cents"], r[key]))
    customer_rows = []
    for entry in by_customer.values():
        entry["damaged_rentals"] = len(entry.pop("_dmg")); customer_rows.append(finish(entry))
    customer_rows.sort(key=lambda e: (-e["charge_net_cents"], e["customer_code"]))
    totals["excluded_unattributed_net_cents"] = excluded; totals["damaged_rentals"] = len(damaged); finish(totals)
    totals["incidence_percent"] = pct(len(damaged), len(returned_ids))
    totals["assessed_percent"] = pct(totals["assessed_cents"], assessed_claimed); totals["asset_count"] = len(asset_rows)
    totals["assets_with_damage"] = sum(e["damage_events"] > 0 for e in asset_rows)
    totals["by_status"] = by_status; totals["severity"] = [severity[n] for n, _l, _h in BANDS]
    totals["settlement_lag_days"] = ({"count": len(lags), "average": rnd(Fraction(sum(lags), len(lags)) / 86400),
        "median": rnd(Fraction(median(lags)) / 86400), "minimum": rnd(Fraction(min(lags)) / 86400),
        "maximum": rnd(Fraction(max(lags)) / 86400)} if lags else None)
    return {"starts_at": stamp(start), "ends_at": stamp(end),
            "assets": asset_rows[:limit] if limit is not None else asset_rows,
            "by_category": rollup("category_code"), "by_depot": rollup("depot_code"),
            "by_customer": customer_rows, "by_month": [finish(by_month[k]) for k in keys],
            "repeat_assets": [e for e in asset_rows if e["damage_events"] >= 2],
            "repeat_customers": [e for e in customer_rows if e["damaged_rentals"] >= 2], "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    world(store); before = audit_count(store); rng = random.Random(20261227)
    seen = dict.fromkeys("filtered truncated excluded no_incidence no_lag repeat share_none".split(), 0)
    for _ in range(160):
        start = M(1, 1, 0) + timedelta(days=rng.randrange(0, 100), hours=rng.choice([0, 9, 10]))
        end = start + timedelta(days=rng.randrange(1, 100)); depot = rng.choice([None, None, "NORTH", "SOUTH", "EAST"])
        category = rng.choice([None, None, "POWER", "LIFT", "EMPTYCAT"]); limit = rng.choice([None, 1, 2, 1000])
        got = dmg.damage_report(store, start, end, depot_code=depot, category_code=category, limit=limit)
        assert got == model(start, end, depot, category, limit)
        seen["filtered"] += depot is not None or category is not None
        seen["truncated"] += limit is not None and len(got["assets"]) == limit
        seen["excluded"] += got["totals"]["excluded_unattributed_net_cents"] != 0
        seen["no_incidence"] += got["totals"]["incidence_percent"] is None
        seen["no_lag"] += got["totals"]["settlement_lag_days"] is None; seen["repeat"] += bool(got["repeat_assets"])
        seen["share_none"] += any(e["share_of_net_damage_percent"] is None for e in got["assets"])
    assert audit_count(store) == before  # read-only
    assert all(count >= 3 for count in seen.values()), seen
def test_boundaries_validation_rows_single(store: Store) -> None:
    world(store); start, end = M(1, 1, 0), M(4, 1, 0); full = dmg.damage_report(store, start, end); assert full == model(start, end)
    # Boundary charge/inspection at starts_at counted, charge at ends_at excluded.
    assert full["totals"]["charge_gross_cents"] == sum(a for _r, a, at in CHARGES if a > 0 and at < end)
    offset = dmg.damage_report(store, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00")
    assert offset == full  # offset spellings reproduce exactly
    padded = dmg.damage_report(store, start, end, depot_code=" NORTH "); assert padded == model(start, end, depot="NORTH")
    empty_cat = dmg.damage_report(store, start, end, category_code="EMPTYCAT")
    assert empty_cat == model(start, end, category="EMPTYCAT"); assert empty_cat["assets"] == [] and empty_cat["by_category"] == []
    single = dmg.asset_damage(store, " GEN-1 ", start, end)
    assert single == {"starts_at": stamp(start), "ends_at": stamp(end),
                      **next(e for e in full["assets"] if e["asset_code"] == "GEN-1")}
    fields = ("rank asset_code depot_code category_code status inspections failed_inspections "
              "inspection_damage_cents damage_events charge_gross_cents charge_credits_cents charge_net_cents "
              "claims claimed_cents assessed_cents settled_recovery_cents rentals_returned damaged_rentals").split()
    assert dmg.damage_rows(full) == [{f: e[f] for f in fields} for e in full["assets"]]
    for foreign in ({}, {"assets": "x"}, {"assets": [{"nope": 1}]}, {"assets": [[]]}, None, []):
        with raises_code(ValidationError, "bad_report"): dmg.damage_rows(foreign)  # type: ignore[arg-type]
    # Precedence: start, end, window, limit, month cap, depot, category.
    cases = [(("junk", "junk"), {"limit": 0}, ValidationError, "bad_time"),
             ((start, "junk"), {"limit": 0}, ValidationError, "bad_time"),
             ((end, start), {"limit": 0}, ValidationError, "bad_window"), ((start, start), {}, ValidationError, "bad_window"),
             ((start, end), {"limit": 0, "depot_code": "NOPE"}, ValidationError, "bad_int"),
             ((M(1, 1, 0), datetime(2077, 1, 1, tzinfo=UTC)), {"depot_code": "NOPE"}, ValidationError, "bad_window"),
             ((start, end), {"depot_code": "NOPE", "category_code": "NOPE"}, NotFoundError, "depot_not_found"),
             ((start, end), {"category_code": "NOPE"}, NotFoundError, "category_not_found"),
             ((start, end), {"depot_code": "not a code!"}, ValidationError, "bad_code"),
             ((start, end), {"depot_code": "north"}, NotFoundError, "depot_not_found")]
    for args, kwargs, error, code in cases:
        with raises_code(error, code): dmg.damage_report(store, *args, **kwargs)  # type: ignore[arg-type]
    for bad_limit in (0, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            dmg.damage_report(store, start, end, limit=bad_limit)  # type: ignore[arg-type]
    assert dmg.damage_report(store, start, end, limit=1000) == model(start, end, limit=1000)
    for bad in ("2026-02-01T09:00:00.500Z", "2026-02-01T09:00:00", "2026-02-01", "", None, 7,
                datetime(2026, 2, 1, 9), datetime(2026, 2, 1, 9, 0, 0, 500000, tzinfo=UTC)):
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught:
                dmg.damage_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    with raises_code(NotFoundError, "asset_not_found"): dmg.asset_damage(store, "NOPE-1", end, start)  # existence first
    with raises_code(ValidationError, "bad_code"): dmg.asset_damage(store, "no code!", start, end)
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys); opened = Store.open(db)
    cust = int(opened.fetch_one("SELECT id FROM customers", ())["id"])  # type: ignore[index]
    asset = int(opened.fetch_one("SELECT id FROM assets", ())["id"])  # type: ignore[index]
    insert_returned_rental(opened, 900, cust, [asset], checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z", deposit_held_cents=0); insert_charge(opened, 900, "damage", 10001, "2026-02-05T09:00:00Z")
    opened.connection.execute("INSERT INTO inspections(asset_id, rental_id, result, damage_cents, "
        "created_at) VALUES (?, 900, 'fail', 25000, '2026-02-09T11:00:00Z')", (asset,))
    opened.connection.execute("INSERT INTO claims(rental_id, asset_id, status, claimed_cents, assessed_cents, "
        "created_at, settled_at) VALUES (900, ?, 'settled', 20000, 15000, '2026-02-10T09:00:00Z', '2026-02-17T09:00:00Z')", (asset,))
    expected = dmg.damage_report(opened, M(2, 1, 0), M(3, 1, 0)); opened.close()
    window = "--from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z".split()
    code, payload = run_cli_json(db, capsys, "report", "damage-analytics", *window); assert code == 0 and payload == expected
    code, rows = run_cli_json(db, capsys, "report", "damage-analytics-rows", *window, "--limit", "1")
    assert code == 0 and rows == dmg.damage_rows({**expected, "assets": expected["assets"][:1]})
    code, payload = run_cli_json(db, capsys, "report", "damage-analytics", *window, "--depot", "NOPE")
    assert code == 1 and payload["error"] == "depot_not_found"
    for extra, error in ((("--limit", "0"), "bad_int"), (("--limit", "1001"), "bad_int")):
        code, payload = run_cli_json(db, capsys, "report", "damage-analytics", *window, *extra)
        assert code == 2 and payload["error"] == error
    code, payload = run_cli_json(db, capsys, "report", "damage-analytics",
        "--from", "2026-03-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z"); assert code == 2 and payload["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "damage-analytics", "--from", "junk", "--to", "2026-03-01T00:00:00Z")
    assert caught.value.code == 2
