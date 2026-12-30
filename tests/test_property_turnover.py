"""Property asset turnover: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702, SIM905 -- seeded; packed lines hold the cap
# fmt: off
from __future__ import annotations
import random
from datetime import datetime, timedelta as td, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction as F
from typing import Any
import pytest
from conftest import (OffsetlessTz, audit_count, insert_asset, insert_category,
    insert_charge, insert_customer, insert_depot, insert_maintenance_order,
    insert_reservation, insert_returned_rental, raises_code, run_cli_json, seed_cli)
from kitward import asset_turnover as turn
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
BORN, DAY = datetime(2026, 1, 1, tzinfo=timezone.utc), 86_400
def stamp(m: datetime) -> str: return m.strftime("%Y-%m-%dT%H:%M:%SZ")
def rounded(v: F, places: int = 2) -> float:
    return float((Decimal(v.numerator) / Decimal(v.denominator)).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP))
def percent(part: int, whole: int) -> float | None: return None if whole <= 0 else rounded(F(part * 100, whole))
def band(annual: F | None, revenue: int) -> str:
    if annual is None: return "unrated"
    if revenue < 0: return "negative"
    if revenue == 0: return "no_revenue"
    for floor, name in ((100, "fast"), (50, "steady"), (20, "slow")):
        if annual >= floor: return name
    return "sluggish"
def world(store: Store) -> dict[str, Any]:
    depots = {c: insert_depot(store, c) for c in ("NORTH", "SOUTH")}; cats = {c: insert_category(store, c) for c in ("POWER", "LIFT", "EMPTY")}
    custs = [insert_customer(store, f"CUST-{i}") for i in (1, 2)]
    specs = ["A-1 NORTH POWER 100000 available 0", "B-1 SOUTH LIFT 0 available 0", "C-1 NORTH LIFT 33333 maintenance 40",
        "D-1 SOUTH POWER 80000 retired 0", "E-1 NORTH POWER 50000 lost 0", "F-1 SOUTH LIFT 60000 available 400"]
    assets = []
    for spec in specs:
        code, depot, cat, repl_s, status, born_s = spec.split(); repl = int(repl_s)
        aid = insert_asset(store, code, depots[depot], cats[cat], replacement_cents=repl, status=status)
        born = BORN + td(days=int(born_s))
        store.connection.execute("UPDATE assets SET created_at=? WHERE id=?", (stamp(born), aid))
        assets.append({"code": code, "depot": depot, "cat": cat, "repl": repl,
                       "status": status, "born": born, "id": aid})
    by_code, rng = {a["code"]: a for a in assets}, random.Random(7)
    res, rent, chg, maint, rid = [], [], [], [], 0
    for asset in assets:
        for _ in range(rng.randint(1, 3)):
            rid += 1; out = BORN + td(days=rng.randint(0, 300))
            due, cust = out + td(days=rng.randint(1, 20)), rng.choice(custs)
            insert_returned_rental(store, rid, cust, [asset["id"]], checked_out_at=stamp(out), due_at=stamp(due), deposit_held_cents=0)
            res.append(("fulfilled", out, due, [asset["code"]])); rent.append((out, due, cust, [asset["code"]]))
            for _ in range(rng.randint(1, 2)):
                amount, at = rng.randint(-20_000, 90_000), out + td(days=rng.randint(0, 30))
                insert_charge(store, rid, "rental", amount, stamp(at))
                chg.append((at, amount, [asset["code"]]))
        for _ in range(rng.randint(0, 2)):
            at = BORN + td(days=rng.randint(0, 320))
            cost, status = rng.randint(0, 40_000), rng.choice(["done", "scheduled"])
            insert_maintenance_order(store, asset["id"], stamp(at), status, cost, ends_at=stamp(at + td(days=1)))
            maint.append((asset["code"], at, status, cost))
    rid += 1  # Shared odd negative charge: remainder to first line, depot then code.
    out, due = BORN + td(days=10), BORN + td(days=15)
    insert_returned_rental(store, rid, custs[0], [by_code["C-1"]["id"], by_code["A-1"]["id"]], checked_out_at=stamp(out), due_at=stamp(due), deposit_held_cents=0)
    insert_charge(store, rid, "rental", -101, stamp(out))
    res.append(("fulfilled", out, due, ["A-1", "C-1"])); rent.append((out, due, custs[0], ["A-1", "C-1"])); chg.append((out, -101, ["A-1", "C-1"]))
    for status, code in (("draft", "A-1"), ("confirmed", "F-1")):
        start, end = BORN + td(days=50), BORN + td(days=60)
        insert_reservation(store, custs[0], [(by_code[code]["id"], 10000)], starts_at=stamp(start),
            ends_at=stamp(end), status=status, quoted_cents=1)
        res.append((status, start, end, [code]))
    def rental(res_id: int, out: datetime, due: datetime, returned: datetime | None) -> int:
        cur = store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at,"
            " status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
            (res_id, stamp(out), stamp(due), stamp(returned) if returned else None,
             "returned" if returned else "out", stamp(BORN)))
        return int(cur.lastrowid or 0)
    out = BORN + td(days=20)  # Still-out hire on A-1.
    res_id = insert_reservation(store, custs[1], [(by_code["A-1"]["id"], 10000)],
        starts_at=stamp(out), ends_at=stamp(out + td(days=90)), status="fulfilled", quoted_cents=1)
    rental(res_id, out, out + td(days=90), None)
    res.append(("fulfilled", out, out + td(days=90), ["A-1"])); rent.append((out, None, custs[1], ["A-1"]))
    res_id = insert_reservation(store, custs[0], [], starts_at=stamp(BORN),
        ends_at=stamp(BORN + td(days=2)), status="fulfilled", quoted_cents=0)
    rental_id = rental(res_id, BORN, BORN + td(days=2), BORN + td(days=2))
    insert_charge(store, rental_id, "other", 701, stamp(BORN + td(days=1)))  # Line-less.
    chg.append((BORN + td(days=1), 701, []))
    return {"assets": assets, "res": res, "rent": rent, "chg": chg, "maint": maint}
def rollup(entries: list[dict[str, Any]], window: int) -> dict[str, Any]:
    def total(field: str, group: list[dict[str, Any]] = entries) -> int: return sum(e[field] for e in group)
    rentable = [e for e in entries if e["status"] in ("available", "maintenance")]
    repl, revenue = total("replacement_cents"), total("revenue_cents")
    turnover = None if repl == 0 else F(revenue * 100, repl)
    keys = ("asset_count rentable_count replacement_cents revenue_cents gross_billed_cents "
        "credits_cents maintenance_cost_cents net_contribution_cents hires_started booked_seconds "
        "rentable_booked_seconds capacity_seconds utilisation_percent turnover_percent "
        "annualised_turnover_percent").split()
    vals = (len(entries), len(rentable), repl, revenue, total("gross_billed_cents"),
        total("credits_cents"), total("maintenance_cost_cents"), total("net_contribution_cents"),
        total("hires_started"), total("booked_seconds"), total("booked_seconds", rentable),
        total("capacity_seconds"), percent(total("booked_seconds", rentable),
        total("capacity_seconds")), None if turnover is None else rounded(turnover),
        None if turnover is None else rounded(turnover * 365 * DAY / window))
    return dict(zip(keys, vals, strict=True))
def expected(data: dict[str, Any], start: datetime, end: datetime,
             depot: str | None, cat: str | None, limit: int | None) -> dict[str, Any]:
    window = int((end - start).total_seconds())
    scoped = [a for a in data["assets"] if (depot is None or a["depot"] == depot) and (cat is None or a["cat"] == cat)]
    codes, depot_of = {a["code"] for a in scoped}, {a["code"]: a["depot"] for a in data["assets"]}
    money, total_charges, out_scope, unattributed = {c: [0, 0, 0] for c in codes}, 0, 0, 0
    for at, amount, lines in data["chg"]:
        if not start <= at < end: continue
        total_charges += amount
        if not lines: unattributed += amount; continue
        ordered = sorted(lines, key=lambda c: (depot_of[c], c))
        share = amount // len(ordered) if amount >= 0 else -((-amount) // len(ordered))
        for index, code in enumerate(ordered):
            cents = share + (amount - share * len(ordered) if index == 0 else 0)
            if code not in codes: out_scope += cents; continue
            money[code][0] += cents; money[code][1 if cents >= 0 else 2] += abs(cents)
    entries, excluded = [], 0
    for a in scoped:
        if a["born"] >= end: excluded += 1; continue
        exposure = int((end - max(start, a["born"])).total_seconds())
        rentable = a["status"] in ("available", "maintenance")
        capacity = exposure if rentable else 0
        intervals = sorted((max(start, s), min(end, e)) for status, s, e, lines in data["res"]
            if status in ("confirmed", "fulfilled") and a["code"] in lines and max(start, s) < min(end, e))
        booked, cur = 0, None
        for s, e in intervals:
            if cur is None or s > cur[1]:
                booked += int((cur[1] - cur[0]).total_seconds()) if cur else 0; cur = [s, e]
            elif e > cur[1]: cur[1] = e
        booked += int((cur[1] - cur[0]).total_seconds()) if cur else 0
        hires = [(o, r, c) for o, r, c, lines in data["rent"] if a["code"] in lines and start <= o < end]
        hire_seconds = sum(max(0, int((min(r or end, end) - o).total_seconds())) for o, r, _ in hires)
        revenue, gross, credits = money[a["code"]]
        maint = sum(cost for code, at, status, cost in data["maint"] if code == a["code"] and status == "done" and start <= at < end)
        net, repl = revenue - maint, a["repl"]; turnover = None if repl == 0 else F(revenue, repl)
        annual = None if turnover is None else turnover * 100 * 365 * DAY / exposure
        keys = ("asset_code depot_code category_code status daily_rate_cents replacement_cents "
            "exposure_seconds capacity_seconds booked_seconds idle_seconds utilisation_percent "
            "hires_started hires_completed hires_still_out distinct_customers average_hire_days "
            "revenue_cents gross_billed_cents credits_cents maintenance_cost_cents "
            "net_contribution_cents turnover_ratio turnover_percent annualised_turnover_percent "
            "band implied_payback_days revenue_per_booked_day_cents "
            "revenue_per_capacity_day_cents").split()
        vals = (a["code"], a["depot"], a["cat"], a["status"], 10000, repl, exposure, capacity,
            booked, max(0, capacity - booked) if rentable else None,
            percent(booked, capacity) if rentable else None, len(hires),
            sum(1 for _, r, _ in hires if r is not None and r < end),
            sum(1 for _, r, _ in hires if r is None or r >= end), len({c for _, _, c in hires}),
            None if not hires else rounded(F(hire_seconds, len(hires) * DAY)),
            revenue, gross, credits, maint, net,
            None if turnover is None else rounded(turnover, 4),
            None if turnover is None else rounded(turnover * 100),
            None if annual is None else rounded(annual), band(annual, revenue),
            None if net <= 0 else rounded(F(repl * exposure, net * DAY)),
            None if not booked else rounded(F(revenue * DAY, booked)),
            None if not capacity else rounded(F(revenue * DAY, capacity)))
        entries.append((annual, dict(zip(keys, vals, strict=True))))
    entries.sort(key=lambda p: (p[0] is None, -p[0] if p[0] is not None else F(0),
                                p[1]["asset_code"]))
    ranked = [{**e, "rank": i} for i, (_, e) in enumerate(entries, 1)]
    totals, rated = rollup(ranked, window), sorted(x for x, _ in entries if x is not None)
    median = None if not rated else rounded(rated[len(rated) // 2] if len(rated) % 2
        else (rated[len(rated) // 2 - 1] + rated[len(rated) // 2]) / 2)
    top = max(ranked, key=lambda e: (e["revenue_cents"], e["asset_code"]), default=None)
    keys = ("retired_count lost_count rentable_replacement_cents excluded_not_in_service "
        "total_charges_cents out_of_scope_revenue_cents unattributed_revenue_cents "
        "median_annualised_turnover_percent band_counts idle_rentable_assets top_asset_code "
        "top_asset_revenue_share_percent").split()
    vals = (sum(e["status"] == "retired" for e in ranked), sum(e["status"] == "lost" for e in ranked),
        sum(e["replacement_cents"] for e in ranked if e["status"] in ("available", "maintenance")),
        excluded, total_charges, out_scope, unattributed, median,
        {b: sum(e["band"] == b for e in ranked) for b in
         ("fast", "steady", "slow", "sluggish", "no_revenue", "negative", "unrated")},
        [e["asset_code"] for e in ranked
         if e["status"] in ("available", "maintenance") and e["hires_started"] == 0],
        None if top is None or top["revenue_cents"] <= 0 else top["asset_code"],
        None if top is None or totals["revenue_cents"] <= 0
        else percent(top["revenue_cents"], totals["revenue_cents"]))
    totals.update(zip(keys, vals, strict=True))
    def groups(key: str, all_codes: list[str], only: str | None) -> list[dict[str, Any]]:
        return [{key: code, **rollup([e for e in ranked if e[key] == code], window)}
                for code in ([only] if only else all_codes)]
    return {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": window,
    "depot_code": depot, "category_code": cat, "totals": totals,
    "assets": ranked if limit is None else ranked[:limit],
    "assets_truncated": limit is not None and len(ranked) > limit,
    "by_category": groups("category_code", ["EMPTY", "LIFT", "POWER"], cat),
    "by_depot": groups("depot_code", ["NORTH", "SOUTH"], depot)}
def test_seeded_sweep_exact_model(store: Store) -> None:
    data, rng, before, seen = world(store), random.Random(11), audit_count(store), set()
    for _ in range(120):
        start = BORN + td(days=rng.randint(-30, 350), seconds=rng.randint(0, 86_399))
        end = start + td(days=rng.randint(1, 200), seconds=rng.randint(0, 86_399))
        depot = rng.choice([None, "NORTH", "SOUTH"])
        cat, limit = rng.choice([None, "POWER", "LIFT", "EMPTY"]), rng.choice([None, 1, 2, 6, 1000])
        report = turn.asset_turnover_report(store, start, end, depot_code=depot, category_code=cat, limit=limit)
        assert report == expected(data, start, end, depot, cat, limit)
        seen.update(e["band"] for e in report["assets"]); totals = report["totals"]
        if not totals["excluded_not_in_service"]:
            assert (totals["revenue_cents"] + totals["out_of_scope_revenue_cents"]
                    + totals["unattributed_revenue_cents"] == totals["total_charges_cents"])
        assert turn.turnover_rows(report) == [{k: e[k] for k in ("rank asset_code depot_code category_code status band "
            "replacement_cents revenue_cents net_contribution_cents turnover_percent "
            "annualised_turnover_percent implied_payback_days utilisation_percent hires_started").split()}
            for e in report["assets"]]
    assert "unrated" in seen and audit_count(store) == before
def test_boundaries_validation_and_single(store: Store) -> None:
    world(store); born_f = BORN + td(days=400)  # At end excluded; +1s in service.
    early = turn.asset_turnover_report(store, BORN, born_f)
    assert early["totals"]["excluded_not_in_service"] == 1 and "F-1" not in {e["asset_code"] for e in early["assets"]}
    late = turn.asset_turnover_report(store, BORN, born_f + td(seconds=1))
    assert next(e for e in late["assets"] if e["asset_code"] == "F-1")["exposure_seconds"] == 1
    end = BORN + td(days=365); plain = turn.asset_turnover_report(store, BORN, end)
    assert turn.asset_turnover_report(store, "2026-01-01T02:00:00+02:00", "2027-01-01T02:00:00+02:00") == plain
    single = turn.asset_turnover(store, " A-1 ", BORN, end)  # Rank kept, code strips.
    assert single == {**next(e for e in plain["assets"] if e["asset_code"] == "A-1"),
        "starts_at": plain["starts_at"], "ends_at": plain["ends_at"],
        "asset_count": plain["totals"]["asset_count"]}
    for bad in (0, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            turn.asset_turnover_report(store, BORN, end, limit=bad)  # type: ignore[arg-type]
    for bad_at in ("2026-01-01T00:00:00.500Z", "2026-01-01", "", "x" * 5000,
                   datetime(2026, 1, 1), 20260101,
                   datetime(2026, 1, 1, tzinfo=OffsetlessTz())):
        with raises_code(ValidationError, "bad_time") as caught:
            turn.asset_turnover_report(store, bad_at, end)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    with raises_code(ValidationError, "bad_window"): turn.asset_turnover_report(store, end, BORN, limit=0)
    with raises_code(ValidationError, "bad_int"):  # Limit before depot.
        turn.asset_turnover_report(store, BORN, end, limit=0, depot_code="EAST")
    with raises_code(NotFoundError, "depot_not_found"):  # Depot before category.
        turn.asset_turnover_report(store, BORN, end, depot_code="EAST", category_code="AIR")
    with raises_code(NotFoundError, "asset_not_found"): turn.asset_turnover(store, "NOPE-1", BORN, end)
    with raises_code(ValidationError, "bad_time"): turn.asset_turnover(store, "F-1", BORN, born_f)
    for foreign in ({}, {"assets": "x"}, {"assets": [{"nope": 1}]}, []):
        with raises_code(ValidationError, "bad_report"): turn.turnover_rows(foreign)  # type: ignore[arg-type]
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, category=("POWER", "Power"), assets=(("GEN-1", "Generator", "100.00", "500.00", "1000.00"),))
    window = ("--from", "2026-01-01T00:00:00Z", "--to", "2035-01-01T00:00:00Z")
    code, payload = run_cli_json(db, capsys, "report", "asset-turnover", *window)
    assert code == 0 and payload["totals"]["asset_count"] == 1 and payload["assets"][0]["asset_code"] == "GEN-1" and payload["assets"][0]["band"] == "no_revenue"
    code, rows = run_cli_json(db, capsys, "report", "asset-turnover-rows", *window, "--depot", "MAIN", "--limit", "1")
    assert code == 0 and rows[0]["asset_code"] == "GEN-1" and rows[0]["rank"] == 1
    code, payload = run_cli_json(db, capsys, "report", "asset-turnover", *window, "--depot", "EAST")
    assert code == 1 and payload["error"] == "depot_not_found"
