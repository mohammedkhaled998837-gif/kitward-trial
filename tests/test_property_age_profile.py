"""Property age profile: exact model sweep, boundaries, CLI law."""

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
    BrokenTz, OffsetlessTz, WideTz, insert_asset, insert_category,
    insert_depot, raises_code, run_cli_json, seed_cli)
from kitward import asset_age_profile as age
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
DAY, YEAR = 86_400, 365 * 86_400
BANDS = (("under_1y", 0), ("1_to_3y", YEAR), ("3_to_5y", 3 * YEAR),
         ("5_to_10y", 5 * YEAR), ("over_10y", 10 * YEAR))
STATUSES = ("available", "maintenance", "retired", "lost")
DEPOTS = (("EAST", True), ("NORTH", True), ("SOUTH", False))
CATS = ("EMPTY", "LIFT", "POWER")
def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
def two(value: Fraction) -> float:
    return float((Decimal(value.numerator) / Decimal(value.denominator)).quantize(
        Decimal("0.01"), ROUND_HALF_UP))
def pct(part: int, total: int) -> float | None:
    return two(Fraction(part * 100, total)) if total > 0 else None


def world(store: Store) -> list[dict[str, Any]]:
    """Seed assets across bands/statuses; return model rows."""
    depots = {c: insert_depot(store, c, active=int(a)) for c, a in DEPOTS}
    cats = {c: insert_category(store, c) for c in CATS}
    base = datetime(2014, 6, 15, 12, tzinfo=UTC)
    specs = [  # code, depot, cat, status, born offset days, replacement, meter
        ("OLD-1", "NORTH", "POWER", "available", 0, 900_001, 12_000),
        ("OLD-2", "SOUTH", "LIFT", "retired", 400, 0, 9_999),
        ("MID-1", "NORTH", "LIFT", "maintenance", 1500, 33_333, 500),
        ("MID-2", "SOUTH", "POWER", "lost", 2600, 80_000, 0),
        ("NEW-1", "NORTH", "POWER", "available", 4200, 50_000, 10),
        ("NEW-2", "SOUTH", "LIFT", "available", 4400, 0, 0),
        ("FUT-1", "NORTH", "LIFT", "available", 5200, 70_000, 0)]
    rows = []
    for code, depot, cat, status, days, repl, meter in specs:
        born = base + timedelta(days=days, seconds=len(code) * 3600)
        asset_id = insert_asset(store, code, depots[depot], cats[cat], status=status,
                                replacement_cents=repl, meter_hours=meter)
        with store.transaction() as conn:
            conn.execute("UPDATE assets SET created_at = ? WHERE id = ?",
                         (stamp(born), asset_id))
        rows.append({"code": code, "depot": depot, "cat": cat, "status": status,
                     "born": born, "repl": repl, "meter": meter})
    return rows
def entry(row: dict[str, Any], moment: datetime, life: int) -> dict[str, Any]:
    secs = int((moment - row["born"]).total_seconds())
    band = [name for name, floor in BANDS if secs >= floor][-1]
    return {"asset_code": row["code"], "name": f"Asset {row['code']}",
            "depot_code": row["depot"], "category_code": row["cat"],
            "status": row["status"], "in_service_at": stamp(row["born"]),
            "in_service_year": row["born"].year, "age_seconds": secs,
            "age_days": two(Fraction(secs, DAY)), "age_years": two(Fraction(secs, YEAR)),
            "band": band, "replacement_cents": row["repl"], "meter_hours": row["meter"],
            "past_life": secs > life * YEAR,
            "remaining_life_percent": two(Fraction((life * YEAR - secs) * 100, life * YEAR))}
def summary(group: list[dict[str, Any]]) -> dict[str, Any]:
    ages = sorted(e["age_seconds"] for e in group)
    repl = sum(e["replacement_cents"] for e in group)
    past = [e for e in group if e["past_life"]]
    n = len(group)
    mean = Fraction(sum(ages), n) if n else None
    median = None
    if n:
        median = Fraction(ages[n // 2]) if n % 2 else Fraction(ages[n // 2 - 1] + ages[n // 2], 2)
    weighted = Fraction(sum(e["age_seconds"] * e["replacement_cents"] for e in group),
                        repl) if repl > 0 else None
    return {"asset_count": n, "replacement_cents": repl,
            "mean_age_seconds": two(mean) if mean is not None else None,
            "mean_age_days": two(mean / DAY) if mean is not None else None,
            "mean_age_years": two(mean / YEAR) if mean is not None else None,
            "median_age_days": two(median / DAY) if median is not None else None,
            "min_age_days": two(Fraction(ages[0], DAY)) if ages else None,
            "max_age_days": two(Fraction(ages[-1], DAY)) if ages else None,
            "value_weighted_mean_age_days": two(weighted / DAY)
                if weighted is not None else None,
            "past_life_count": len(past),
            "past_life_replacement_cents": sum(e["replacement_cents"] for e in past)}
def expected(rows: list[dict[str, Any]], moment: datetime, depot: str | None,
             cat: str | None, life: int, limit: int | None) -> dict[str, Any]:
    scoped = [r for r in rows if (depot is None or r["depot"] == depot)
              and (cat is None or r["cat"] == cat)]
    live = sorted((entry(r, moment, life) for r in scoped if r["born"] <= moment),
                  key=lambda e: (-e["age_seconds"], e["asset_code"]))
    totals = summary(live)
    totals.update({"working_count": sum(e["status"] in STATUSES[:2] for e in live),
        "retired_count": sum(e["status"] == "retired" for e in live),
        "lost_count": sum(e["status"] == "lost" for e in live),
        "excluded_not_in_service": len(scoped) - len(live),
        "past_life_share_percent": pct(totals["past_life_count"], len(live)),
        "past_life_replacement_share_percent": pct(
            totals["past_life_replacement_cents"], totals["replacement_cents"]),
        "oldest_asset_code": live[0]["asset_code"] if live else None,
        "newest_asset_code": live[-1]["asset_code"] if live else None})
    return {"as_of": stamp(moment), "life_years": life, "depot_code": depot,
        "category_code": cat, "assets": live[:limit] if limit else live,
        "assets_truncated": bool(limit and len(live) > limit),
        "bands": [{"band": name, "from_age_days": floor // DAY,
                   **summary(g := [e for e in live if e["band"] == name]),
                   "share_percent": pct(len(g), len(live)),
                   "replacement_share_percent": pct(
                       sum(e["replacement_cents"] for e in g),
                       totals["replacement_cents"])} for name, floor in BANDS],
        "by_depot": [{"depot_code": c, "active": a,
                      **summary([e for e in live if e["depot_code"] == c])}
                     for c, a in DEPOTS if depot is None or c == depot],
        "by_category": [{"category_code": c,
                         **summary([e for e in live if e["category_code"] == c])}
                        for c in CATS if cat is None or c == cat],
        "by_status": [{"status": s, **summary([e for e in live if e["status"] == s])}
                      for s in STATUSES],
        "cohorts": [{"in_service_year": y,
                     **summary([e for e in live if e["in_service_year"] == y])}
                    for y in sorted({e["in_service_year"] for e in live})],
        "totals": totals}


def test_seeded_sweep_exact_model(store: Store) -> None:
    rows = world(store)
    rng = random.Random(13)
    audit = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    seen: set[str] = set()
    base = datetime(2014, 1, 1, tzinfo=UTC)
    for _ in range(140):
        moment = base + timedelta(days=rng.randint(0, 5200), seconds=rng.randint(0, 86_399))
        depot = rng.choice([None, "NORTH", "SOUTH", "EAST"])
        cat = rng.choice([None, "POWER", "LIFT", "EMPTY"])
        life = rng.choice([1, 3, 5, 10, 50])
        limit = rng.choice([None, 1, 2, 7, 1000])
        report = age.age_profile(store, as_of=moment, depot_code=depot,
                                 category_code=cat, life_years=life, limit=limit)
        assert report == expected(rows, moment, depot, cat, life, limit)
        seen.update(e["band"] for e in report["assets"])
        seen.add("past" if report["totals"]["past_life_count"] else "young")
        seen.add("excluded" if report["totals"]["excluded_not_in_service"] else "all-in")
        assert age.age_rows(report) == [{
            k: e[k] for k in ("asset_code", "depot_code", "category_code", "status",
            "in_service_at", "age_days", "age_years", "band", "replacement_cents",
            "meter_hours", "past_life", "remaining_life_percent")}
            for e in report["assets"]]
    assert {b for b, _ in BANDS} <= seen and {"past", "excluded"} <= seen
    assert store.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == audit
def test_boundaries_validation_and_single(store: Store) -> None:
    rows = world(store)
    born = {r["code"]: r["born"] for r in rows}
    # Exactly 365 days old sits in 1_to_3y; exactly at life is not past it.
    edge = age.asset_age(store, " NEW-1 ", as_of=born["NEW-1"] + timedelta(days=365),
                         life_years=1)
    assert edge["band"] == "1_to_3y" and edge["past_life"] is False
    assert edge["remaining_life_percent"] == 0.0 and edge["age_rank"] >= 1
    over = age.asset_age(store, "NEW-1",
                         as_of=born["NEW-1"] + timedelta(days=405), life_years=1)
    assert over["past_life"] is True and over["remaining_life_percent"] < 0
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    plain = age.age_profile(store, as_of=moment)
    assert age.age_profile(store, as_of="2026-01-01T02:00:00+02:00") == plain
    single = age.asset_age(store, "OLD-1", as_of=moment)
    assert single == {**plain["assets"][0], "as_of": plain["as_of"], "life_years": 10,
                      "age_rank": 1, "fleet_asset_count": len(plain["assets"])}
    empty = age.age_profile(store, as_of=datetime(2014, 1, 1, tzinfo=UTC))
    assert empty["assets"] == [] and empty["totals"]["mean_age_days"] is None
    assert empty["totals"]["oldest_asset_code"] is None
    assert empty["totals"]["excluded_not_in_service"] == len(rows)
    for kwargs in ({"life_years": 0}, {"life_years": 51}, {"life_years": True},
                   {"life_years": 10**5000}, {"limit": 0}, {"limit": 1001},
                   {"limit": 1.5}, {"limit": "2"}):
        with raises_code(ValidationError, "bad_int"):
            age.age_profile(store, as_of=moment, **kwargs)  # type: ignore[arg-type]
    for bad in ("2026-01-01T00:00:00.500Z", "2026-01-01", "", "x" * 5000,
                datetime(2026, 1, 1), 20260101, *[datetime(2026, 1, 1, tzinfo=tz)
                for tz in (OffsetlessTz(), BrokenTz(), WideTz())]):
        with raises_code(ValidationError, "bad_time") as caught:
            age.age_profile(store, as_of=bad)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    # Precedence: as_of, life, limit, depot, category (stacked faults).
    with raises_code(ValidationError, "bad_time"):
        age.age_profile(store, as_of="junk", life_years=0, limit=0)
    with raises_code(ValidationError, "bad_int"):
        age.age_profile(store, as_of=moment, life_years=0, limit=0)
    with raises_code(NotFoundError, "depot_not_found"):
        age.age_profile(store, as_of=moment, depot_code="WEST", category_code="AIR")
    with raises_code(NotFoundError, "asset_not_found"):
        age.asset_age(store, "NOPE-1", as_of=moment)
    with raises_code(ValidationError, "bad_time"):
        age.asset_age(store, "FUT-1", as_of=moment)
    for foreign in ({}, {"assets": "x"}, {"assets": [{"nope": 1}]}, []):
        with raises_code(ValidationError, "bad_report"):
            age.age_rows(foreign)  # type: ignore[arg-type]
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, category=("POWER", "Power"),
             assets=(("GEN-1", "Generator", "100.00", "500.00", "1000.00"),))
    code, payload = run_cli_json(db, capsys, "report", "asset-age-profile",
                                 "--at", "2027-01-01T00:00:00Z", "--life-years", "1")
    assert code == 0 and payload["totals"]["asset_count"] == 1
    assert payload["assets"][0]["asset_code"] == "GEN-1"
    assert payload["assets"][0]["band"] == "under_1y"
    code, rows = run_cli_json(db, capsys, "report", "asset-age-profile-rows",
                              "--depot", "MAIN", "--limit", "1")
    assert code == 0 and rows[0]["asset_code"] == "GEN-1"
    code, payload = run_cli_json(db, capsys, "report", "asset-age-profile",
                                 "--depot", "EAST")
    assert code == 1 and payload["error"] == "depot_not_found"
    code, payload = run_cli_json(db, capsys, "report", "asset-age-profile",
                                 "--life-years", "0")
    assert code == 2 and payload["error"] == "bad_int"
