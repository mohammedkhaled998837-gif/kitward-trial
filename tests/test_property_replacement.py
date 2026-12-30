"""Property laws for replacement planning: age against a 365-day-year
planning life, done-order upkeep as a percentage of replacement cost
and merged workshop downtime as a percentage of age, weighted
40/35/25 into one exact score. Bands and candidacy decide on the
exact rational, never the presented two decimals; retired and lost
assets score but never candidate; unborn assets are excluded and
counted. A rich seeded fleet is checked whole-dict against a
first-principles model across random instants and terms, then exact
boundaries, clipping, validation, register and CLI pinned."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    audit_count,
    insert_category,
    insert_depot,
    raises_code,
    run_cli_json,
)
from kitward import asset_replacement as rep
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
DAY = timedelta(days=1)
AS_OF = datetime(2026, 1, 1, tzinfo=UTC)

def moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
def stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def percent(value: Fraction) -> float:
    # Exact rational presented half-up at two decimals (non-negative here).
    return int(value * 100 + Fraction(1, 2)) / 100

# A model asset: code, depot, category, status, replacement cents,
# in-service instant and orders (starts, ends, status, cost cents).
Asset = dict[str, Any]

def add(store: Store, world: list[Asset], code: str, depot: str, category: str,
        status: str, replacement: int, created: str,
        orders: list[tuple[str, str, str, int]] | None = None) -> Asset:
    depot_row = store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot,))
    depot_id = int(depot_row["id"]) if depot_row else insert_depot(
        store, depot, active=0 if depot == "EAST" else 1)
    cat_row = store.fetch_one("SELECT id FROM categories WHERE code = ?", (category,))
    category_id = int(cat_row["id"]) if cat_row else insert_category(store, category)
    cursor = store.connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, status, created_at) "
        "VALUES (?, ?, ?, ?, 10000, 50000, ?, ?, ?)",
        (code, f"Asset {code}", category_id, depot_id, replacement, status, created))
    asset_id = int(cursor.lastrowid)
    parsed = [(moment(s), moment(e), st, cost) for s, e, st, cost in orders or []]
    for starts, ends, order_status, cost in parsed:
        store.connection.execute(
            "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
            "cost_cents, created_at) VALUES (?, 'repair', ?, ?, ?, ?, ?)",
            (asset_id, stamp(starts), stamp(ends), order_status, cost, stamp(starts)))
    asset: Asset = {"code": code, "depot": depot, "category": category, "status": status,
                    "replacement": replacement, "created": moment(created), "orders": parsed}
    world.append(asset)
    return asset

def model_entry(asset: Asset, at: datetime, life: int,
                min_score: int) -> tuple[dict[str, Any], Fraction]:
    age = int((at - asset["created"]).total_seconds())
    life_seconds = life * 365 * 86_400
    age_score = min(Fraction(100), Fraction(age * 100, life_seconds))
    done = [o for o in asset["orders"] if o[2] == "done" and o[0] <= at]
    upkeep = sum(o[3] for o in done)
    if asset["replacement"] > 0:
        ratio: Fraction | None = Fraction(upkeep * 100, asset["replacement"])
        cost_score = min(Fraction(100), ratio)
    else:
        ratio = None
        cost_score = Fraction(100) if upkeep > 0 else Fraction(0)
    blocks = sorted((max(s, asset["created"]), min(e, at)) for s, e, st, _c in asset["orders"]
                    if st in ("done", "in_progress") and min(e, at) > max(s, asset["created"]))
    downtime, block_start, block_end = 0, None, None
    for starts, ends in blocks:
        if block_start is None or starts > block_end:
            if block_start is not None:
                downtime += int((block_end - block_start).total_seconds())
            block_start, block_end = starts, ends
        else:
            block_end = max(block_end, ends)
    if block_start is not None:
        downtime += int((block_end - block_start).total_seconds())
    down_percent = Fraction(downtime * 100, age) if age > 0 else Fraction(0)
    down_score = min(Fraction(100), down_percent * 5)
    score = age_score * Fraction(2, 5) + cost_score * Fraction(7, 20) + down_score / 4
    candidate = asset["status"] in ("available", "maintenance") and score >= min_score
    reasons = []
    if age >= life_seconds:
        reasons.append("age_at_or_past_life")
    if (ratio is not None and ratio >= 50) or (ratio is None and upkeep > 0):
        reasons.append("maintenance_cost_high")
    if down_percent >= 10:
        reasons.append("downtime_high")
    if candidate:
        reasons.append("score_at_or_above_threshold")
    return {
        "asset_code": asset["code"], "depot_code": asset["depot"],
        "category_code": asset["category"], "status": asset["status"],
        "in_service_at": stamp(asset["created"]), "age_days": age // 86_400,
        "age_seconds": age, "life_years": life, "age_score": percent(age_score),
        "replacement_cents": asset["replacement"], "maintenance_orders": len(done),
        "maintenance_cost_cents": upkeep,
        "maintenance_cost_ratio_percent": percent(ratio) if ratio is not None else None,
        "maintenance_cost_score": percent(cost_score), "downtime_seconds": downtime,
        "downtime_percent": percent(down_percent), "downtime_score": percent(down_score),
        "replacement_score": percent(score),
        "band": "replace_now" if score >= 80 else "plan" if score >= 60 else "monitor",
        "candidate": candidate, "reasons": reasons}, score

def model_report(world: list[Asset], at: datetime, life: int, min_score: int) -> dict[str, Any]:
    scored = [model_entry(a, at, life, min_score) for a in world if a["created"] <= at]
    scored.sort(key=lambda pair: (-pair[1], pair[0]["asset_code"]))
    entries = [entry for entry, _score in scored]
    candidates = [e for e in entries if e["candidate"]]
    def rollup(key: str) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            groups.setdefault(entry[key], []).append(entry)
        return [{key: name, "asset_count": len(group),
                 "candidate_count": sum(1 for e in group if e["candidate"]),
                 "candidate_budget_cents": sum(e["replacement_cents"] for e in group
                                               if e["candidate"])}
                for name, group in sorted(groups.items())]
    return {"as_of": stamp(at), "life_years": life, "min_score": min_score, "assets": entries,
            "candidates": [e["asset_code"] for e in candidates],
            "candidate_count": len(candidates),
            "candidate_budget_cents": sum(e["replacement_cents"] for e in candidates),
            "by_band": {band: sum(1 for e in entries if e["band"] == band)
                        for band in ("replace_now", "plan", "monitor")},
            "by_depot": rollup("depot_code"), "by_category": rollup("category_code"),
            "excluded_not_in_service": sum(1 for a in world if a["created"] > at)}

def model_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    keys = ("asset_code", "depot_code", "category_code", "status", "age_days", "age_score",
            "maintenance_cost_cents", "maintenance_cost_ratio_percent", "downtime_percent",
            "replacement_score", "band", "candidate", "replacement_cents")
    return [{key: entry[key] for key in keys} for entry in report["assets"]]

def build_world(store: Store) -> list[Asset]:
    world: list[Asset] = []
    add(store, world, "OLD-1", "NORTH", "POWER", "available", 100_000, "2016-01-01T00:00:00Z", [
        ("2017-01-01T00:00:00Z", "2018-02-05T00:00:00Z", "done", 60_000),
        ("2017-06-01T00:00:00Z", "2017-07-01T00:00:00Z", "in_progress", 99_999),
        ("2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z", "done", 50_000)])
    add(store, world, "MID-1", "SOUTH", "TOOL", "maintenance", 0, "2023-06-15T12:00:00Z", [
        ("2023-06-01T00:00:00Z", "2023-07-01T00:00:00Z", "done", 5_000),
        ("2024-01-01T00:00:00Z", "2024-03-01T00:00:00Z", "scheduled", 88_888),
        ("2025-12-15T00:00:00Z", "2026-02-01T00:00:00Z", "in_progress", 7_777)])
    add(store, world, "FREE-2", "SOUTH", "POWER", "available", 0, "2025-01-01T00:00:00Z")
    add(store, world, "RET-1", "NORTH", "TOOL", "retired", 50_000, "2015-01-01T00:00:00Z", [
        ("2016-01-01T00:00:00Z", "2017-01-01T00:00:00Z", "done", 60_000)])
    add(store, world, "LOST-1", "SOUTH", "TOOL", "lost", 70_000, "2018-03-01T00:00:00Z", [
        ("2019-01-01T00:00:00Z", "2019-06-01T00:00:00Z", "done", 70_000)])
    add(store, world, "NEW-1", "NORTH", "POWER", "available", 200_000, "2025-12-01T00:00:00Z")
    for code in ("TIE-B", "TIE-A"):  # inserted in reverse code order on purpose
        add(store, world, code, "SOUTH", "POWER", "available", 80_000, "2022-01-01T00:00:00Z", [
            ("2022-06-01T00:00:00Z", "2022-07-01T00:00:00Z", "done", 8_000)])
    add(store, world, "gen-1", "NORTH", "TOOL", "available", 12_345, "2021-05-05T05:05:05Z", [
        ("2021-05-05T05:05:05Z", "2021-05-06T05:05:05Z", "done", 12_345)])
    add(store, world, "PENNY-1", "EAST", "POWER", "maintenance", 1, "2020-01-01T00:00:00Z", [
        ("2020-02-01T00:00:00Z", "2020-02-02T00:00:00Z", "done", 100)])
    add(store, world, "HUGE-1", "NORTH", "POWER", "available", 10**12, "2019-01-01T00:00:00Z", [
        ("2019-06-01T00:00:00Z", "2019-07-01T00:00:00Z", "done", 10**11)])
    add(store, world, "ZERO-1", "SOUTH", "TOOL", "available", 50_000, "2026-01-01T00:00:00Z", [
        ("2025-12-01T00:00:00Z", "2026-02-01T00:00:00Z", "done", 9_999)])
    add(store, world, "FUTURE-1", "EAST", "EMPTYCAT", "available", 70_000, "2027-01-01T00:00:00Z")
    add(store, world, "FUTURE-2", "WESTONLY", "EMPTYCAT", "available", 70_000,
        "2028-01-01T00:00:00Z")
    return world

def test_seeded_sweep_exact_model(store: Store) -> None:
    world = build_world(store)
    rng = random.Random(20261227)
    before = audit_count(store)
    seen = {"candidate": 0, "excluded": 0, "replace_now": 0, "plan": 0, "monitor": 0,
            "ratio_none": 0, "dead_listed": 0, "zero_age": 0, "tie": 0}
    for step in range(160):
        at = moment("2019-01-01T00:00:00Z") + timedelta(
            seconds=rng.randrange(0, 9 * 365 * 86_400))
        life = rng.choice([1, 2, 5, 10, 50])
        min_score = rng.choice([0, 25, 60, 80, 100])
        expected = model_report(world, at, life, min_score)
        report = rep.replacement_report(store, as_of=stamp(at), life_years=life,
                                        min_score=min_score)
        assert report == expected, (step, at, life, min_score)
        seen["candidate"] += bool(expected["candidates"])
        seen["excluded"] += expected["excluded_not_in_service"] > 0
        for band in ("replace_now", "plan", "monitor"):
            seen[band] += expected["by_band"][band] > 0
        seen["ratio_none"] += any(e["maintenance_cost_ratio_percent"] is None
                                  for e in expected["assets"])
        seen["dead_listed"] += any(e["status"] in ("retired", "lost")
                                   for e in expected["assets"])
        seen["zero_age"] += any(e["age_seconds"] == 0 for e in expected["assets"])
        codes = [e["asset_code"] for e in expected["assets"]]
        seen["tie"] += "TIE-A" in codes and codes.index("TIE-A") + 1 == codes.index("TIE-B")
        if step % 20 == 0 and expected["assets"]:
            entry = rng.choice(expected["assets"])
            single = rep.asset_replacement(store, f"  {entry['asset_code']}  ",
                                           as_of=at, life_years=life, min_score=min_score)
            assert single == {"as_of": expected["as_of"], "life_years": life,
                              "min_score": min_score, **entry}
            assert rep.replacement_rows(report) == model_rows(expected)
    assert audit_count(store) == before
    assert seen["candidate"] >= 20 and seen["excluded"] >= 20
    assert seen["replace_now"] >= 10 and seen["plan"] >= 10 and seen["monitor"] >= 20
    assert seen["ratio_none"] >= 20 and seen["dead_listed"] >= 20 and seen["tie"] >= 20
    # Zero age exactly: in service at as_of, downtime and percent are zero
    # even though a done order straddles the instant (its cost counts).
    zero = rep.asset_replacement(store, "ZERO-1", as_of=AS_OF, life_years=1)
    assert zero == {"as_of": stamp(AS_OF), "life_years": 1, "min_score": 60,
                    **model_entry(world[-3], AS_OF, 1, 60)[0]}
    assert (zero["age_seconds"], zero["downtime_seconds"], zero["downtime_percent"]) == (0, 0, 0.0)
    assert zero["maintenance_cost_cents"] == 9_999
    # Offset and lowercase-z spellings reproduce the report exactly.
    plain = rep.replacement_report(store, as_of=AS_OF, life_years=5, min_score=25)
    assert rep.replacement_report(store, as_of="2026-01-01T02:00:00+02:00",
                                  life_years=5, min_score=25) == plain
    assert rep.replacement_report(store, as_of=" 2026-01-01t00:00:00z ".replace("t", "T"),
                                  life_years=5, min_score=25) == plain

def test_exact_boundaries_bands_caps_and_reasons(store: Store) -> None:
    world: list[Asset] = []
    born = "2025-01-01T00:00:00Z"
    def order(days: float, cost: int) -> list[tuple[str, str, str, int]]:
        starts = moment("2025-02-01T00:00:00Z")
        return [(stamp(starts), stamp(starts + timedelta(seconds=int(days * 86_400))),
                 "done", cost)]
    # Age exactly one life (40) + downtime 16% of age (score 80, worth 20).
    add(store, world, "EXACT60", "NORTH", "POWER", "available", 100_000, born, order(58.4, 0))
    # One downtime second less: exact score under 60, presented as 60.0.
    starts = moment("2025-02-01T00:00:00Z")
    add(store, world, "UNDER60", "NORTH", "POWER", "available", 100_000, born,
        [(stamp(starts), stamp(starts + timedelta(days=58, seconds=34_559)), "done", 0)])
    # Age 40 + upkeep ratio 100 (35) + downtime 4% (score 20, worth 5).
    add(store, world, "EXACT80", "NORTH", "POWER", "available", 100_000, born, order(14.6, 100_000))
    # Every component capped: age two lives, ratio 250, downtime 25%.
    add(store, world, "CAPS", "NORTH", "POWER", "maintenance", 10_000, "2024-01-01T00:00:00Z",
        [("2024-02-01T00:00:00Z", stamp(moment("2024-02-01T00:00:00Z")
                                        + timedelta(days=182, seconds=64_800)), "done", 25_000)])
    add(store, world, "PRESENT", "NORTH", "POWER", "available", 20_000, born,
        [("2025-02-01T00:00:00Z", "2025-02-01T00:00:01Z", "done", 2_469)])
    add(store, world, "RATIO50", "NORTH", "POWER", "available", 20_000, born, order(1, 10_000))
    add(store, world, "RATIO49", "NORTH", "POWER", "available", 20_000, born, order(1, 9_999))
    add(store, world, "DOWN10", "NORTH", "POWER", "available", 100_000, born, order(36.5, 0))
    add(store, world, "DOWNUNDER", "NORTH", "POWER", "available", 100_000, born,
        [(stamp(starts), stamp(starts + timedelta(days=36, seconds=43_199)), "done", 0)])
    add(store, world, "AGEUNDER", "NORTH", "POWER", "available", 100_000,
        "2025-01-01T00:00:01Z")
    def single(code: str, min_score: int = 60) -> dict[str, Any]:
        return rep.asset_replacement(store, code, as_of=AS_OF, life_years=1, min_score=min_score)
    exact60 = single("EXACT60")
    assert (exact60["replacement_score"], exact60["band"],
            exact60["candidate"]) == (60.0, "plan", True)
    assert exact60["reasons"] == ["age_at_or_past_life", "downtime_high",
                                  "score_at_or_above_threshold"]
    assert single("EXACT60", 61)["candidate"] is False
    assert single("EXACT60", 61)["reasons"] == ["age_at_or_past_life", "downtime_high"]
    under = single("UNDER60")
    assert (under["replacement_score"], under["band"],
            under["candidate"]) == (60.0, "monitor", False)
    assert "score_at_or_above_threshold" not in under["reasons"]
    exact80 = single("EXACT80", 100)
    assert (exact80["replacement_score"], exact80["band"], exact80["candidate"]) == (
        80.0, "replace_now", False)
    caps = single("CAPS", 100)
    assert (caps["age_score"], caps["maintenance_cost_ratio_percent"],
            caps["maintenance_cost_score"], caps["downtime_percent"],
            caps["downtime_score"], caps["replacement_score"], caps["candidate"]) == (
        100.0, 250.0, 100.0, 25.0, 100.0, 100.0, True)
    present = single("PRESENT")  # 2469/20000 = 12.345% exactly, half-up.
    assert present["maintenance_cost_ratio_percent"] == 12.35
    assert present["maintenance_cost_score"] == 12.35
    assert single("RATIO50")["reasons"] == ["age_at_or_past_life", "maintenance_cost_high"]
    ratio49 = single("RATIO49")  # 49.995% presents 50.0 but is under the line.
    assert ratio49["maintenance_cost_ratio_percent"] == 50.0
    assert ratio49["reasons"] == ["age_at_or_past_life"]
    assert "downtime_high" in single("DOWN10")["reasons"]
    downunder = single("DOWNUNDER")
    assert downunder["downtime_percent"] == 10.0
    assert "downtime_high" not in downunder["reasons"]
    ageunder = single("AGEUNDER")  # one second short of the life, presents 100.0.
    assert ageunder["age_score"] == 100.0 and ageunder["reasons"] == []
    # min_score 0 candidates every working asset, never the dead ones.
    add(store, world, "DEAD60", "NORTH", "POWER", "retired", 100_000, born, order(58.4, 0))
    report = rep.replacement_report(store, as_of=AS_OF, life_years=1, min_score=0)
    assert report == model_report(world, AS_OF, 1, 0)
    assert "DEAD60" not in report["candidates"]
    assert set(report["candidates"]) == {a["code"] for a in world if a["code"] != "DEAD60"}

def test_downtime_and_cost_clipping_matrix(store: Store) -> None:
    world: list[Asset] = []
    add(store, world, "CLIP-1", "NORTH", "POWER", "available", 100_000,
        "2025-01-01T00:00:00Z", [
            ("2024-12-01T00:00:00Z", "2025-01-11T00:00:00Z", "done", 1_000),
            ("2025-01-05T00:00:00Z", "2025-01-06T00:00:00Z", "done", 2_000),
            ("2025-01-11T00:00:00Z", "2025-01-21T00:00:00Z", "in_progress", 99_999),
            ("2025-02-01T00:00:00Z", "2025-03-01T00:00:00Z", "scheduled", 88_888),
            ("2025-02-01T00:00:00Z", "2025-03-01T00:00:00Z", "cancelled", 88_888),
            ("2025-06-01T00:00:00Z", "2025-06-11T00:00:00Z", "done", 3_000),
            ("2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", "done", 4_000),
            ("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z", "done", 5_000),
            ("2024-01-01T00:00:00Z", "2024-02-01T00:00:00Z", "done", 6_000),
            ("2025-12-22T00:00:00Z", "2026-01-10T00:00:00Z", "in_progress", 7_777),
            ("2024-12-22T00:00:00Z", "2025-01-01T00:00:00Z", "done", 500)])
    result = rep.asset_replacement(store, "CLIP-1", as_of=AS_OF, life_years=1)
    assert result == {"as_of": stamp(AS_OF), "life_years": 1, "min_score": 60,
                      **model_entry(world[0], AS_OF, 1, 60)[0]}
    # Downtime: 10 clipped + 10 touching in-progress + 10 done + 10 clipped
    # at as_of; scheduled/cancelled/future/pre-birth blocks add nothing.
    assert result["downtime_seconds"] == 40 * 86_400
    # Cost: done orders starting at or before as_of only, pre-birth included,
    # in-progress and future excluded.
    assert result["maintenance_orders"] == 6
    assert result["maintenance_cost_cents"] == 16_500
    assert result["maintenance_cost_ratio_percent"] == 16.5
    assert (result["downtime_percent"], result["downtime_score"]) == (10.96, 54.79)
    assert (result["replacement_score"], result["band"], result["candidate"]) == (
        59.47, "monitor", False)
    assert result["reasons"] == ["age_at_or_past_life", "downtime_high"]

def test_validation_precedence_and_boundaries(store: Store) -> None:
    world = build_world(store)
    before = audit_count(store)
    def refused(code: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        with raises_code(ValidationError, code) as caught:
            fn(*args, **kwargs)
        assert len(str(caught.value)) < 300
        return caught.value
    # Report precedence: as_of, then life_years, then min_score.
    refused("bad_time", rep.replacement_report, store, as_of="garbage",
            life_years=0, min_score=-1)
    error = refused("bad_int", rep.replacement_report, store, as_of=AS_OF,
                    life_years=0, min_score=-1)
    assert "life_years" in str(error)
    error = refused("bad_int", rep.replacement_report, store, as_of=AS_OF, min_score=101)
    assert "min_score" in str(error)
    for bad in (datetime(2026, 1, 1), datetime(2026, 1, 1, 0, 0, 0, 500_000, tzinfo=UTC),
                "2026-01-01T00:00:00.500Z", "2026-01-01T00:00:00", "2026-01-01", "", "  ",
                "garbage", "2026-13-01T00:00:00Z", 123, 1.5, True, b"2026-01-01T00:00:00Z",
                ["2026-01-01T00:00:00Z"], date(2026, 1, 1), "x" * 5000,
                datetime(2026, 1, 1, tzinfo=OffsetlessTz()),
                datetime(2026, 1, 1, tzinfo=BrokenTz()),
                datetime(2026, 1, 1, tzinfo=WideTz())):
        refused("bad_time", rep.replacement_report, store, as_of=bad)
    for field, values in (("life_years", (0, 51, -1, True, 1.0, "10", None, [], 10**5000)),
                          ("min_score", (-1, 101, True, 60.0, "60", None, [], -(10**5000)))):
        for value in values:
            refused("bad_int", rep.replacement_report, store, as_of=AS_OF, **{field: value})
    for life, min_score in ((1, 0), (50, 100), (1, 100), (50, 0)):
        assert rep.replacement_report(store, as_of=AS_OF, life_years=life,
                                      min_score=min_score) == model_report(
                                          world, AS_OF, life, min_score)
    # Single precedence: code shape, then report terms, then existence.
    for code, bad in (("blank", ""), ("blank", "  "), ("blank", None), ("blank", 123),
                      ("blank", b"OLD-1"), ("too_long", "x" * 65),
                      ("bad_code", "bad code!"), ("bad_code", "-OLD"), ("bad_code", ".OLD"),
                      ("bad_code", "ÖLD-1")):
        refused(code, rep.asset_replacement, store, bad, as_of="garbage", life_years=0)
    refused("bad_int", rep.asset_replacement, store, "NOPE-1", as_of=AS_OF, life_years=0)
    refused("bad_time", rep.asset_replacement, store, "FUTURE-1", as_of="garbage")
    with raises_code(NotFoundError, "asset_not_found"):
        rep.asset_replacement(store, "old-1", as_of=AS_OF)  # case-sensitive
    with raises_code(NotFoundError, "asset_not_found"):
        rep.asset_replacement(store, "x" * 64, as_of=AS_OF)  # longest code admitted
    refused("bad_time", rep.asset_replacement, store, "FUTURE-1", as_of=AS_OF)
    assert rep.asset_replacement(store, "FUTURE-1", as_of="2027-01-01T00:00:00Z",
                                 life_years=1)["age_seconds"] == 0
    # Rows refuse foreign shapes typed; an empty asset list flattens empty.
    for foreign in (None, [], "report", {}, {"assets": None}, {"assets": {}},
                    {"assets": ("OLD-1",)}, {"assets": [None]}, {"assets": ["OLD-1"]},
                    {"assets": [{}]}, {"assets": [{"code": "OLD-1"}]}):
        refused("bad_report", rep.replacement_rows, foreign)
    assert rep.replacement_rows({"assets": []}) == []
    assert audit_count(store) == before

def test_empty_excluded_register_and_default(store: Store) -> None:
    empty = rep.replacement_report(store, as_of=AS_OF)
    assert empty == {"as_of": stamp(AS_OF), "life_years": 10, "min_score": 60, "assets": [],
                     "candidates": [], "candidate_count": 0, "candidate_budget_cents": 0,
                     "by_band": {"replace_now": 0, "plan": 0, "monitor": 0},
                     "by_depot": [], "by_category": [], "excluded_not_in_service": 0}
    world: list[Asset] = []
    add(store, world, "FUTURE-1", "EAST", "EMPTYCAT", "available", 70_000, "2027-01-01T00:00:00Z")
    add(store, world, "FUTURE-2", "WESTONLY", "EMPTYCAT", "available", 70_000,
        "2028-01-01T00:00:00Z")
    excluded = rep.replacement_report(store, as_of=AS_OF, life_years=1, min_score=0)
    assert excluded == model_report(world, AS_OF, 1, 0)
    assert excluded["assets"] == [] and excluded["by_depot"] == []
    assert excluded["by_category"] == [] and excluded["excluded_not_in_service"] == 2
    # Current register: recode, move, restatus, reprice and re-anchor all
    # restate the entry at once; a new done order reprices upkeep too.
    asset = add(store, world, "GEN-1", "NORTH", "POWER", "available", 100_000,
                "2020-01-01T00:00:00Z",
                [("2020-06-01T00:00:00Z", "2020-07-01T00:00:00Z", "done", 10_000)])
    first = rep.asset_replacement(store, "GEN-1", as_of=AS_OF, life_years=5)
    assert first == {"as_of": stamp(AS_OF), "life_years": 5, "min_score": 60,
                     **model_entry(asset, AS_OF, 5, 60)[0]}
    south = insert_depot(store, "SOUTH")
    tool = insert_category(store, "TOOL")
    store.connection.execute(
        "UPDATE assets SET code = 'GEN-9', depot_id = ?, category_id = ?, "
        "status = 'maintenance', replacement_cents = 40000, "
        "created_at = '2024-01-01T00:00:00Z' WHERE code = 'GEN-1'", (south, tool))
    asset.update(code="GEN-9", depot="SOUTH", category="TOOL", status="maintenance",
                 replacement=40_000, created=moment("2024-01-01T00:00:00Z"))
    asset_id = store.fetch_one("SELECT id FROM assets WHERE code = 'GEN-9'")
    assert asset_id is not None
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, 'repair', '2025-01-01T00:00:00Z', "
        "'2025-02-01T00:00:00Z', 'done', 10000, '2025-01-01T00:00:00Z')",
        (int(asset_id["id"]),))
    asset["orders"].append((moment("2025-01-01T00:00:00Z"), moment("2025-02-01T00:00:00Z"),
                            "done", 10_000))
    restated = rep.asset_replacement(store, "GEN-9", as_of=AS_OF, life_years=5)
    assert restated == {"as_of": stamp(AS_OF), "life_years": 5, "min_score": 60,
                        **model_entry(asset, AS_OF, 5, 60)[0]}
    assert restated["replacement_score"] != first["replacement_score"]
    with raises_code(NotFoundError, "asset_not_found"):
        rep.asset_replacement(store, "GEN-1", as_of=AS_OF)
    # Default instant is now at whole-second precision, model-exact at its
    # own reported instant.
    before = audit_count(store)
    now = rep.replacement_report(store, life_years=5, min_score=25)
    reported = moment(now["as_of"])
    assert abs((datetime.now(UTC) - reported).total_seconds()) < 120
    assert now == model_report(world, reported, 5, 25)
    assert audit_count(store) == before

def test_cli_law(store: Store, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world = build_world(store)
    db = str(tmp_path / "kitward.db")
    terms = ["--at", stamp(AS_OF), "--life-years", "10", "--min-score", "60"]
    expected = model_report(world, AS_OF, 10, 60)
    assert expected["candidates"]  # the exit-1 path is genuinely exercised
    code, report = run_cli_json(db, capsys, "report", "replacement", *terms)
    assert code == 1 and report == expected
    code, rows = run_cli_json(db, capsys, "report", "replacement-rows", *terms)
    assert code == 1 and rows == model_rows(expected)
    strict = model_report(world, AS_OF, 10, 100)
    code, report = run_cli_json(db, capsys, "report", "replacement", "--at", stamp(AS_OF),
                                "--life-years", "10", "--min-score", "100")
    assert code == (1 if strict["candidates"] else 0) and report == strict
    old = next(e for e in expected["assets"] if e["asset_code"] == "OLD-1")
    code, single = run_cli_json(db, capsys, "asset", "replacement", "OLD-1", *terms)
    assert code == (1 if old["candidate"] else 0)
    assert single == {"as_of": stamp(AS_OF), "life_years": 10, "min_score": 60, **old}
    new = next(e for e in expected["assets"] if e["asset_code"] == "NEW-1")
    code, single = run_cli_json(db, capsys, "asset", "replacement", "NEW-1", *terms)
    assert code == 0 and single["candidate"] is False
    assert single == {"as_of": stamp(AS_OF), "life_years": 10, "min_score": 60, **new}
    for args, exit_code, error in [
            (("asset", "replacement", "NOPE-1", *terms), 1, "asset_not_found"),
            (("asset", "replacement", "FUTURE-1", *terms), 2, "bad_time"),
            (("report", "replacement", "--life-years", "0"), 2, "bad_int"),
            (("report", "replacement", "--life-years", "51"), 2, "bad_int"),
            (("report", "replacement", "--min-score", "101"), 2, "bad_int"),
            (("report", "replacement", "--min-score", "-1"), 2, "bad_int")]:
        code, doc = run_cli_json(db, capsys, *args)
        assert code == exit_code and doc["error"] == error, (args, doc)
    for args in (("report", "replacement", "--life-years", "five"),
                 ("report", "replacement", "--at", "garbage"),
                 ("asset", "replacement", "OLD-1", "--min-score", "6.5")):
        with pytest.raises(SystemExit) as caught:
            run_cli_json(db, capsys, *args)
        assert caught.value.code == 2
