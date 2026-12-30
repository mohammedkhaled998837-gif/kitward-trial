"""Property ROI ranking: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001 -- seeded generators; packed imports hold the size cap
# fmt: off
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

import pytest

from conftest import (
    BrokenTz, OffsetlessTz, WideTz, insert_asset, insert_category, insert_charge,
    insert_customer, insert_depot, insert_maintenance_order, insert_returned_rental,
    raises_code, run_cli_json, seed_cli)
from kitward import asset_roi_ranking as roi
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
BORN = datetime(2026, 1, 1, tzinfo=UTC)
def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
def two(value: Fraction) -> float:
    return float((Decimal(value.numerator) / Decimal(value.denominator)).quantize(
        Decimal("0.01"), ROUND_HALF_UP))
def band(net: int, payback: Fraction | None) -> str:
    for floor, name in ((100, "paid_back"), (75, "near_payback"), (50, "halfway")):
        if payback is not None and payback >= floor:
            return name
    if payback is None:
        return "no_cost_basis"
    return "building" if net > 0 else "no_return" if net == 0 else "under_water"


def world(store: Store) -> list[dict[str, Any]]:
    """Seed assets; return model rows (events, rentals, register)."""
    depots = {c: insert_depot(store, c) for c in ("NORTH", "SOUTH")}
    cats = {c: insert_category(store, c) for c in ("POWER", "LIFT")}
    cust = insert_customer(store, "CUST-1")
    specs = [("A-1", "NORTH", "POWER", 100_000), ("B-1", "SOUTH", "LIFT", 0),
             ("C-1", "NORTH", "LIFT", 33_333), ("D-1", "SOUTH", "POWER", 80_000),
             ("E-1", "NORTH", "POWER", 50_000)]
    rows = []
    for code, depot, cat, repl in specs:
        rows.append({"code": code, "depot": depot, "cat": cat, "repl": repl,
                     "id": insert_asset(store, code, depots[depot], cats[cat],
                                        replacement_cents=repl),
                     "events": [], "rentals": []})
    rng = random.Random(7)
    rid = 0
    for row in rows:
        for _ in range(rng.randint(1, 3)):
            rid += 1
            out = BORN + timedelta(days=rng.randint(1, 300))
            due = out + timedelta(days=rng.randint(1, 20))
            insert_returned_rental(store, rid, cust, [row["id"]],
                checked_out_at=stamp(out), due_at=stamp(due), deposit_held_cents=0)
            row["rentals"].append((out, due))
            for kind in ("rental", "late", "damage", "cleaning"):
                amount = rng.randint(-20_000, 90_000)
                at = out + timedelta(days=rng.randint(0, 30))
                insert_charge(store, rid, kind, amount, stamp(at))
                if kind != "cleaning":
                    row["events"].append((at, amount, kind))
        for _ in range(rng.randint(0, 2)):
            at = BORN + timedelta(days=rng.randint(1, 320))
            cost, status = rng.randint(0, 40_000), rng.choice(["done", "scheduled"])
            insert_maintenance_order(store, row["id"], stamp(at), status, cost,
                                     ends_at=stamp(at + timedelta(days=1)))
            if status == "done":
                row["events"].append((at, -cost, "maintenance"))
    # One shared rental: odd negative charge splits, remainder to A-1 (first code).
    rid += 1
    out, due = BORN + timedelta(days=10), BORN + timedelta(days=15)
    insert_returned_rental(store, rid, cust, [rows[2]["id"], rows[0]["id"]],
        checked_out_at=stamp(out), due_at=stamp(due), deposit_held_cents=0)
    insert_charge(store, rid, "rental", -101, stamp(out))
    for row, share in ((rows[0], -51), (rows[2], -50)):
        row["rentals"].append((out, due))
        row["events"].append((out, share, "rental"))
    return rows
def expected(rows: list[dict[str, Any]], moment: datetime) -> list[dict[str, Any]]:
    entries = []
    for row in rows:
        live = [(at, amt, kind) for at, amt, kind in row["events"] if at <= moment]
        by_kind = {k: sum(a for _, a, kk in live if kk == k)
                   for k in ("rental", "late", "damage")}
        revenue, maint = sum(by_kind.values()), -sum(
            a for _, a, k in live if k == "maintenance")
        net, repl = revenue - maint, row["repl"]
        payback = Fraction(net * 100, repl) if repl else None
        age = int((moment - BORN).total_seconds())
        running, crossed = 0, None
        for at in sorted({at for at, _, _ in live}):
            running += sum(a for t, a, _ in live if t == at)
            if repl and crossed is None and running >= repl:
                crossed = stamp(at)
        rentals = [(o, d) for o, d in row["rentals"] if o <= moment]
        rented = sum(int((min(d, moment) - o).total_seconds()) for o, d in rentals)
        annual = None
        if age > 0:
            frac = Fraction(net * 365 * 86_400, age)
            annual = (2 * frac.numerator + frac.denominator) // (2 * frac.denominator) \
                if frac >= 0 else -((2 * -frac.numerator + frac.denominator)
                                    // (2 * frac.denominator))
        proj_days = proj_at = None
        if payback is not None and payback >= 100:
            proj_days = 0.0
        elif repl and net > 0 and age > 0:
            proj_days = two(Fraction((repl - net) * age, net * 86_400))
            secs = Fraction((repl - net) * age, net)
            proj_at = stamp(moment + timedelta(
                seconds=-(-secs.numerator // secs.denominator)))
        entries.append((payback, {
            "asset_code": row["code"], "name": f"Asset {row['code']}",
            "depot_code": row["depot"], "category_code": row["cat"],
            "status": "available", "in_service_at": stamp(BORN),
            "age_days": age // 86_400, "age_seconds": age, "replacement_cents": repl,
            "rental_revenue_cents": by_kind["rental"],
            "late_revenue_cents": by_kind["late"],
            "damage_revenue_cents": by_kind["damage"], "revenue_cents": revenue,
            "maintenance_orders": sum(1 for _, _, k in live if k == "maintenance"),
            "maintenance_cost_cents": maint, "net_cents": net,
            "payback_percent": two(payback) if payback is not None else None,
            "band": band(net, payback),
            "paid_back": payback is not None and payback >= 100,
            "remaining_to_payback_cents": max(repl - net, 0) if repl else 0,
            "first_paid_back_at": crossed, "annualised_net_cents": annual,
            "annualised_roi_percent": two(Fraction(net * 100 * 365 * 86_400,
                repl * age)) if repl and age else None,
            "projected_payback_days": proj_days, "projected_payback_at": proj_at,
            "rental_count": len(rentals), "rented_seconds": rented,
            "net_per_rented_day_cents": two(Fraction(net * 86_400, rented))
                if rented else None}))
    entries.sort(key=lambda p: (1, Fraction(0), -p[1]["net_cents"], p[1]["asset_code"])
                 if p[0] is None else (0, -p[0], -p[1]["net_cents"], p[1]["asset_code"]))
    return [{"rank": i, **e} for i, (_, e) in enumerate(entries, 1)]


def test_seeded_sweep_exact_model(store: Store) -> None:
    rows = world(store)
    rng = random.Random(11)
    audit = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    seen_bands: set[str] = set()
    for _ in range(120):
        moment = BORN + timedelta(days=rng.randint(0, 400), seconds=rng.randint(0, 86_399))
        depot = rng.choice([None, "NORTH", "SOUTH"])
        cat = rng.choice([None, "POWER", "LIFT"])
        limit = rng.choice([None, 1, 2, 5, 1000])
        report = roi.roi_ranking(store, as_of=moment, depot_code=depot,
                                 category_code=cat, limit=limit)
        want = [e for e in expected(rows, moment)
                if (depot is None or e["depot_code"] == depot)
                and (cat is None or e["category_code"] == cat)]
        # Ranks restart within the filtered fleet.
        want = [{**e, "rank": i} for i, e in enumerate(want, 1)]
        seen_bands.update(e["band"] for e in want)
        assert report["assets"] == (want[:limit] if limit else want)
        assert report["asset_count"] == len(want)
        assert report["truncated"] is bool(limit and len(want) > limit)
        assert report["excluded_not_in_service"] == 0
        assert report["by_band"] == {b: sum(e["band"] == b for e in want)
                                      for b in roi.BANDS}
        total_repl = sum(e["replacement_cents"] for e in want)
        total_net = sum(e["net_cents"] for e in want)
        def total(field: str, group: list[dict[str, Any]] = want) -> int:
            return sum(e[field] for e in group)
        assert report["totals"] == {"replacement_cents": total_repl,
            "revenue_cents": total("revenue_cents"), "net_cents": total_net,
            "maintenance_cost_cents": total("maintenance_cost_cents"),
            "payback_percent": two(Fraction(total_net * 100, total_repl))
                if total_repl else None,
            "remaining_to_payback_cents": total("remaining_to_payback_cents"),
            "paid_back_count": total("paid_back")}
        for key, field in (("by_depot", "depot_code"), ("by_category", "category_code")):
            assert report[key] == [{field: g, "asset_count": len(part),
                "replacement_cents": total("replacement_cents", part),
                "net_cents": total("net_cents", part),
                "payback_percent": two(Fraction(total("net_cents", part) * 100,
                    total("replacement_cents", part)))
                    if total("replacement_cents", part) else None,
                "paid_back_count": total("paid_back", part)}
                for g in sorted({e[field] for e in want})
                for part in [[e for e in want if e[field] == g]]]
        assert roi.roi_rows(report) == [{
            k: e[k] for k in ("rank", "asset_code", "depot_code", "category_code",
            "status", "replacement_cents", "revenue_cents", "maintenance_cost_cents",
            "net_cents", "payback_percent", "band", "remaining_to_payback_cents",
            "annualised_roi_percent", "projected_payback_days")}
            for e in report["assets"]]
    assert {"no_cost_basis", "under_water"} <= seen_bands
    assert store.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == audit
def test_boundaries_validation_and_single(store: Store) -> None:
    world(store)
    at_birth = roi.roi_ranking(store, as_of=BORN)
    assert all(e["age_seconds"] == 0 and e["annualised_net_cents"] is None
               and e["projected_payback_days"] is None for e in at_birth["assets"])
    before = roi.roi_ranking(store, as_of=BORN - timedelta(seconds=1))
    assert before["assets"] == [] and before["excluded_not_in_service"] == 5
    assert before["totals"]["payback_percent"] is None
    # Offset spelling reproduces; single keeps fleet rank, padded code strips.
    moment = BORN + timedelta(days=200)
    plain = roi.roi_ranking(store, as_of=moment)
    offset = roi.roi_ranking(store, as_of="2026-07-20T02:00:00+02:00")
    assert offset == plain
    single = roi.ranked_asset_roi(store, " A-1 ", as_of=moment)
    assert single == {"as_of": plain["as_of"],
                      **next(e for e in plain["assets"] if e["asset_code"] == "A-1")}
    for bad, code in ((0, "bad_int"), (1001, "bad_int"), (True, "bad_int"),
                      (1.5, "bad_int"), ("2", "bad_int"), (10**5000, "bad_int")):
        with raises_code(ValidationError, code):
            roi.roi_ranking(store, as_of=moment, limit=bad)  # type: ignore[arg-type]
    for bad_as_of in ("2026-01-01T00:00:00.500Z", "2026-01-01", "", "x" * 5000,
                      datetime(2026, 1, 1), 20260101, *[datetime(2026, 1, 1, tzinfo=tz)
                      for tz in (OffsetlessTz(), BrokenTz(), WideTz())]):
        with raises_code(ValidationError, "bad_time") as caught:
            roi.roi_ranking(store, as_of=bad_as_of)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    # Limit is judged after as_of, depot before category (stacked faults).
    with raises_code(ValidationError, "bad_time"):
        roi.roi_ranking(store, as_of="junk", limit=0)
    with raises_code(NotFoundError, "depot_not_found"):
        roi.roi_ranking(store, as_of=moment, depot_code="EAST", category_code="AIR")
    with raises_code(NotFoundError, "asset_not_found"):
        roi.ranked_asset_roi(store, "NOPE-1", as_of=moment)
    for foreign in ({}, {"assets": "x"}, {"assets": [{"nope": 1}]}, []):
        with raises_code(ValidationError, "bad_report"):
            roi.roi_rows(foreign)  # type: ignore[arg-type]
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, category=("POWER", "Power"),
             assets=(("GEN-1", "Generator", "100.00", "500.00", "1000.00"),))
    code, payload = run_cli_json(db, capsys, "report", "roi-ranking",
                                 "--at", "2027-01-01T00:00:00Z")
    assert code == 0 and payload["asset_count"] == 1
    assert payload["assets"][0]["asset_code"] == "GEN-1"
    assert payload["assets"][0]["band"] == "no_return"
    code, rows = run_cli_json(db, capsys, "report", "roi-ranking-rows",
                              "--depot", "MAIN", "--limit", "1")
    assert code == 0 and rows[0]["asset_code"] == "GEN-1" and rows[0]["rank"] == 1
    code, payload = run_cli_json(db, capsys, "report", "roi-ranking",
                                 "--depot", "EAST")
    assert code == 1 and payload["error"] == "depot_not_found"
    code, payload = run_cli_json(db, capsys, "report", "roi-ranking", "--limit", "0")
    assert code == 2 and payload["error"] == "bad_int"
