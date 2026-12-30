"""Property laws for depreciation and fleet valuation: straight-line cumulative
rounding, double-declining balance with a straight-line switch, monthly periods
anchored on the in-service instant, salvage as a floor, fleet totals by depot
and status, and the sampled series, all whole-dict against an exact model."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import calendar
import random
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from conftest import OffsetlessTz, audit_count, insert_depot, raises_code, run_cli_json
from kitward import asset_valuation_history as history
from kitward import depreciation
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from test_depreciation import make_asset

UTC = timezone.utc
METHODS = ("straight_line", "declining_balance")
STATUSES = ("available", "maintenance", "retired", "lost")

def moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))
def stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def add_months(when: datetime, months: int) -> datetime:
    year, month = divmod(when.year * 12 + (when.month - 1) + months, 12)
    day = min(when.day, calendar.monthrange(year, month + 1)[1])
    return when.replace(year=year, month=month + 1, day=day)
def half_up(value: Fraction) -> int:  # non-negative values only
    return int(value + Fraction(1, 2))
def amounts_of(cost: int, method: str, life: int, percent: int) -> list[int]:
    periods, base = life * 12, cost - half_up(Fraction(cost * percent, 100))
    if method == "straight_line":
        targets = [half_up(Fraction(base * i, periods)) for i in range(periods + 1)]
        return [targets[i + 1] - targets[i] for i in range(periods)]
    amounts, book, remaining = [], cost, base
    for index in range(periods):
        amount = min(remaining, max(half_up(Fraction(book * 2, periods)),
                                    half_up(Fraction(remaining, periods - index))))
        amounts.append(amount); book -= amount; remaining -= amount  # noqa: E702
    return amounts

class World:
    """Seeded fleet mirrored in memory for the exact model."""
    def __init__(self, store: Store) -> None:
        self.store, self.depots, self.assets = store, [], []
    def depot(self, code: str, active: int = 1) -> None:
        insert_depot(self.store, code, active=active); self.depots.append(code)  # noqa: E702
    def asset(self, code: str, depot: str, status: str, cost: int,
              created: str) -> dict[str, Any]:
        make_asset(self.store, code, cost_cents=cost, created_at=created,
                   depot_code=depot, status=status)
        if depot not in self.depots:
            self.depots.append(depot)
        entry = {"code": code, "depot": depot, "status": status, "cost": cost,
                 "created": created}
        self.assets.append(entry); return entry  # noqa: E702
    def by_code(self, code: str) -> dict[str, Any]:
        return next(asset for asset in self.assets if asset["code"] == code)

def build_world(store: Store) -> World:
    world = World(store)
    world.depot("EAST", active=0); world.depot("WEST")  # noqa: E702 empty, still listed
    world.asset("GEN-1", "NORTH", "available", 120000, "2026-01-01T00:00:00Z")
    world.asset("GEN-2", "NORTH", "maintenance", 99999, "2026-01-31T09:00:00Z")
    world.asset("SAW-1", "SOUTH", "retired", 80000, "2025-02-28T00:00:00Z")
    world.asset("DRILL-1", "SOUTH", "lost", 1, "2026-03-15T12:30:45Z")
    world.asset("FREE-1", "NORTH", "available", 0, "2025-06-01T00:00:00Z")
    world.asset("OLD-1", "SOUTH", "available", 500000, "2020-02-29T23:59:59Z")
    world.asset("FUTURE-1", "NORTH", "available", 777777, "2027-01-01T00:00:00Z")
    world.asset("TINY-1", "SOUTH", "maintenance", 5, "2026-02-01T00:00:00Z")
    world.asset("HUGE-1", "NORTH", "retired", 10**14, "2024-12-31T23:59:59Z")
    return world

def valued(asset: dict[str, Any], method: str, life: int, percent: int,
           as_of: datetime) -> dict[str, Any]:
    """Headline figures plus the full period list, from first principles."""
    cost, in_service = asset["cost"], moment(asset["created"])
    salvage = half_up(Fraction(cost * percent, 100))
    amounts = amounts_of(cost, method, life, percent)
    periods, accumulated, elapsed = [], 0, 0
    for index, amount in enumerate(amounts):
        starts, ends = add_months(in_service, index), add_months(in_service, index + 1)
        accumulated += amount; done = ends <= as_of; elapsed += done  # noqa: E702
        periods.append({"period": index + 1, "starts_at": stamp(starts),
                        "ends_at": stamp(ends), "amount_cents": amount, "elapsed": done,
                        "accumulated_cents": accumulated,
                        "book_value_cents": cost - accumulated})
    taken = sum(amounts[:elapsed])
    return {"cost_cents": cost, "salvage_cents": salvage, "periods": periods,
            "depreciable_base_cents": cost - salvage, "periods_total": life * 12,
            "periods_elapsed": elapsed, "accumulated_cents": taken,
            "book_value_cents": cost - taken, "fully_depreciated": taken >= cost - salvage}

def schedule_model(asset: dict[str, Any], method: str, life: int, percent: int,
                   as_of: datetime) -> dict[str, Any]:
    return {"asset_code": asset["code"], "depot_code": asset["depot"], "method": method,
            "status": asset["status"], "life_years": life, "salvage_percent": percent,
            "in_service_at": asset["created"], "as_of": stamp(as_of),
            **valued(asset, method, life, percent, as_of)}  # whole schedule dict
def fleet_model(world: World, method: str, life: int, percent: int,
                as_of: datetime) -> dict[str, Any]:
    assets, excluded = [], 0
    for asset in sorted(world.assets, key=lambda entry: entry["code"]):
        if moment(asset["created"]) > as_of:
            excluded += 1; continue  # noqa: E702
        figures = valued(asset, method, life, percent, as_of)
        assets.append({"asset_code": asset["code"], "depot_code": asset["depot"],
                       "status": asset["status"], "in_service_at": asset["created"],
                       **{key: figures[key] for key in ("cost_cents", "salvage_cents",
                          "accumulated_cents", "book_value_cents", "fully_depreciated")}})
    def totals(group: list[dict[str, Any]]) -> dict[str, Any]:
        return {"asset_count": len(group), **{key: sum(a[key] for a in group) for key in
                ("cost_cents", "accumulated_cents", "book_value_cents")}}
    return {"method": method, "life_years": life, "salvage_percent": percent,
            "as_of": stamp(as_of), "assets": assets,
            "by_depot": [{"depot_code": depot, **totals(
                [a for a in assets if a["depot_code"] == depot])}
                for depot in sorted(world.depots)],
            "by_status": [{"status": status, **totals(
                [a for a in assets if a["status"] == status])} for status in STATUSES],
            "totals": {**totals(assets), "excluded_not_in_service": excluded,
                       "salvage_cents": sum(a["salvage_cents"] for a in assets),
                       "fully_depreciated_count":
                           sum(1 for a in assets if a["fully_depreciated"])}}

def percent_present(delta: int, opening: int) -> float | None:
    """Book change percent, two decimals half away from zero."""
    if not opening:
        return None
    rounded = half_up(Fraction(abs(delta) * 10000, opening))
    return (rounded if delta >= 0 else -rounded) / 100

def series_model(world: World, method: str, life: int, percent: int,
                 starts: datetime, ends: datetime, step: int) -> dict[str, Any]:
    moments, cursor = [starts], starts + timedelta(days=step)
    while cursor < ends:
        moments.append(cursor); cursor += timedelta(days=step)  # noqa: E702
    moments.append(ends)
    points, previous = [], None
    keys = ("asset_count", "cost_cents", "salvage_cents", "accumulated_cents",
            "book_value_cents", "fully_depreciated_count", "excluded_not_in_service")
    for when in moments:
        totals = fleet_model(world, method, life, percent, when)["totals"]
        point = {"as_of": stamp(when), **{key: totals[key] for key in keys}}
        for field in keys[:5]:
            if field != "salvage_cents":
                point[f"delta_{field}"] = (None if previous is None
                                           else point[field] - previous[field])
        points.append(point); previous = point  # noqa: E702
    first, last = points[0], points[-1]
    lowest = min(points, key=lambda point: point["book_value_cents"])
    highest = max(points, key=lambda point: point["book_value_cents"])
    delta = last["book_value_cents"] - first["book_value_cents"]
    return {"method": method, "life_years": life, "salvage_percent": percent,
            "starts_at": stamp(starts), "ends_at": stamp(ends), "step_days": step,
            "points": points,
            "summary": {"point_count": len(points), "book_delta_cents": delta,
                        "opening_book_value_cents": first["book_value_cents"],
                        "closing_book_value_cents": last["book_value_cents"],
                        "book_change_percent":
                            percent_present(delta, first["book_value_cents"]),
                        "cost_delta_cents": last["cost_cents"] - first["cost_cents"],
                        "accumulated_delta_cents":
                            last["accumulated_cents"] - first["accumulated_cents"],
                        "asset_count_delta": last["asset_count"] - first["asset_count"],
                        "lowest_book_value_cents": lowest["book_value_cents"],
                        "lowest_at": lowest["as_of"], "highest_at": highest["as_of"],
                        "highest_book_value_cents": highest["book_value_cents"]}}

def test_seeded_schedule_sweep(store: Store) -> None:
    world, rng = build_world(store), random.Random(20261227)
    before, seen = audit_count(store), dict.fromkeys(
        ("fully", "none_elapsed", "partial", "salvage", "declining", "straight",
         "zero_amounts"), 0)
    for _ in range(160):
        asset = rng.choice(world.assets)
        method, life = rng.choice(METHODS), rng.choice((1, 1, 2, 3, 5, 10, 50))
        percent = rng.choice((0, 1, 10, 25, 50, 90, rng.randrange(91)))
        as_of = moment(asset["created"]) + timedelta(
            days=rng.randrange(0, life * 400), seconds=rng.randrange(86400))
        expected = schedule_model(asset, method, life, percent, as_of)
        result = depreciation.schedule(store, asset["code"], method, life, percent,
                                       as_of=as_of)
        assert result == expected
        headline = depreciation.book_value(store, asset["code"], method, life, percent,
                                           as_of=as_of)
        assert headline == {k: v for k, v in expected.items() if k != "periods"}
        amounts = [p["amount_cents"] for p in result["periods"]]
        assert sum(amounts) == result["depreciable_base_cents"] and all(a >= 0 for a in amounts)
        assert result["periods"][-1]["book_value_cents"] == result["salvage_cents"]
        assert all(p["book_value_cents"] >= result["salvage_cents"] for p in result["periods"])
        if method == "straight_line" and amounts:
            assert max(amounts) - min(amounts) <= 1
        for key, hit in (("fully", result["fully_depreciated"]),
                         ("none_elapsed", result["periods_elapsed"] == 0),
                         ("partial", 0 < result["periods_elapsed"] < result["periods_total"]),
                         ("salvage", result["salvage_cents"] > 0),
                         ("declining", method == "declining_balance"),
                         ("straight", method == "straight_line"),
                         ("zero_amounts", 0 in amounts)):
            seen[key] += hit
    assert all(count >= 5 for count in seen.values()), seen
    assert audit_count(store) == before  # reads write nothing

def test_seeded_fleet_and_series_sweep(store: Store) -> None:
    world, rng = build_world(store), random.Random(987654)
    before, seen = audit_count(store), dict.fromkeys(
        ("excluded", "fully", "joining", "falling", "rising", "empty_depot"), 0)
    for _ in range(80):
        method = rng.choice(METHODS)
        life, percent = rng.choice((1, 2, 3, 5, 10)), rng.choice((0, 10, 25, 90))
        as_of = moment("2024-01-01T00:00:00Z") + timedelta(
            days=rng.randrange(0, 1600), seconds=rng.randrange(86400))
        result = depreciation.fleet_valuation(store, method, life, percent, as_of=as_of)
        assert result == fleet_model(world, method, life, percent, as_of)
        totals = result["totals"]
        assert totals["book_value_cents"] == totals["cost_cents"] - totals["accumulated_cents"]
        assert sum(d["asset_count"] for d in result["by_depot"]) == totals["asset_count"]
        assert sum(s["book_value_cents"] for s in result["by_status"]) == \
            totals["book_value_cents"]
        seen["excluded"] += totals["excluded_not_in_service"] > 0
        seen["fully"] += totals["fully_depreciated_count"] > 0
        seen["empty_depot"] += any(d["asset_count"] == 0 for d in result["by_depot"])
    for _ in range(40):
        method = rng.choice(METHODS)
        life, percent = rng.choice((1, 2, 3, 5)), rng.choice((0, 10, 50, 90))
        step = rng.choice((1, 7, 14, 30, 45, 90))
        starts = moment("2025-01-01T00:00:00Z") + timedelta(
            days=rng.randrange(0, 700), seconds=rng.randrange(86400))
        ends = starts + timedelta(days=rng.randrange(1, step * 40))
        result = history.valuation_series(store, method, life, percent, starts, ends, step)
        assert result == series_model(world, method, life, percent, starts, ends, step)
        summary = result["summary"]
        assert summary["book_delta_cents"] == \
            summary["cost_delta_cents"] - summary["accumulated_delta_cents"]
        assert result["points"][0]["delta_book_value_cents"] is None
        seen["joining"] += summary["cost_delta_cents"] > 0
        seen["falling"] += summary["book_delta_cents"] < 0
        seen["rising"] += summary["book_delta_cents"] > 0
    assert all(count >= 3 for count in seen.values()), seen
    assert audit_count(store) == before

def test_calendar_boundaries_and_caps(store: Store) -> None:
    world = build_world(store)
    gen2 = world.by_code("GEN-2")  # anchored 31 January, 09:00
    result = depreciation.schedule(store, "GEN-2", "straight_line", 1, 0,
                                   as_of=moment("2026-01-31T09:00:00Z"))
    assert [p["ends_at"] for p in result["periods"][:4]] == [
        "2026-02-28T09:00:00Z", "2026-03-31T09:00:00Z", "2026-04-30T09:00:00Z",
        "2026-05-31T09:00:00Z"]
    assert result == schedule_model(gen2, "straight_line", 1, 0, moment("2026-01-31T09:00:00Z"))
    leap = depreciation.schedule(store, "OLD-1", "straight_line", 10, 0,  # 29 Feb anchor
                                 as_of=moment("2020-02-29T23:59:59Z"))
    ends = [p["ends_at"] for p in leap["periods"]]
    assert ends[11] == "2021-02-28T23:59:59Z"   # clamped in a common year
    assert ends[47] == "2024-02-29T23:59:59Z"   # recovered in a leap year
    assert leap["periods_elapsed"] == 0 and leap["accumulated_cents"] == 0
    # A period ending exactly at as_of has completed; one second earlier
    # it has not, and mid-period there is no proration.
    for text, elapsed in (("2026-01-31T23:59:59Z", 0), ("2026-02-01T00:00:00Z", 1),
                          ("2026-02-01T00:00:01Z", 1), ("2026-02-15T12:00:00Z", 1)):
        headline = depreciation.book_value(store, "GEN-1", "straight_line", 1, 0,
                                           as_of=moment(text))
        assert headline["periods_elapsed"] == elapsed, text
        assert headline["accumulated_cents"] == elapsed * 10000
    # Salvage rounding ties go half away from zero, even on tiny costs.
    for code, salvage in (("TINY-1", 1), ("DRILL-1", 0)):
        headline = depreciation.book_value(store, code, "straight_line", 1, 10,
                                           as_of=moment("2027-01-01T00:00:00Z"))
        assert headline["salvage_cents"] == headline["book_value_cents"] == salvage
        assert headline["fully_depreciated"] is True
    world.asset("TIE-1", "NORTH", "available", 25, "2026-01-01T00:00:00Z")
    tie = depreciation.book_value(store, "TIE-1", "straight_line", 1, 10,
                                  as_of=moment("2027-01-01T00:00:00Z"))
    assert tie["salvage_cents"] == 3 and tie["depreciable_base_cents"] == 22
    # Declining balance capped by salvage: one period to the floor, then zero.
    capped = depreciation.schedule(store, "GEN-1", "declining_balance", 1, 90,
                                   as_of=moment("2026-03-01T00:00:00Z"))
    assert [p["amount_cents"] for p in capped["periods"]] == [12000] + [0] * 11
    assert capped["fully_depreciated"] is True and capped["book_value_cents"] == 108000
    for method in METHODS:  # zero cost: fully depreciated from the start
        free = depreciation.schedule(store, "FREE-1", method, 3, 10,
                                     as_of=moment("2025-06-01T00:00:00Z"))
        assert free["fully_depreciated"] is True and free["book_value_cents"] == 0
    offset = datetime(2026, 4, 1, 2, 0, tzinfo=timezone(timedelta(hours=2)))
    assert depreciation.fleet_valuation(store, "straight_line", 1, 0, as_of=offset) == \
        fleet_model(world, "straight_line", 1, 0, moment("2026-04-01T00:00:00Z"))
    # Entering service exactly at as_of is included; one second earlier excluded.
    for text, included in (("2026-12-31T23:59:59Z", False),
                           ("2027-01-01T00:00:00Z", True)):
        fleet = depreciation.fleet_valuation(store, "straight_line", 1, 0,
                                             as_of=moment(text))
        assert ("FUTURE-1" in [a["asset_code"] for a in fleet["assets"]]) is included
        assert fleet["totals"]["excluded_not_in_service"] == (0 if included else 1)
    # Final sample point is ends itself: never duplicated, appended off-step.
    for ends, step, points in (("2026-01-31T00:00:00Z", 30, 2),
                               ("2026-01-31T00:00:00Z", 15, 3),
                               ("2026-02-15T00:00:00Z", 30, 3),
                               ("2026-01-02T00:00:00Z", 3650, 2)):
        series = history.valuation_series(store, "straight_line", 1, 0,
                                          "2026-01-01T00:00:00Z", ends, step)
        assert len(series["points"]) == points
        assert series["points"][-1]["as_of"] == ends
        assert series == series_model(world, "straight_line", 1, 0,
                                      moment("2026-01-01T00:00:00Z"), moment(ends), step)
    # Default as_of is now: a 2020 asset on a one-year life is done.
    done = depreciation.book_value(store, "OLD-1", "straight_line", 1, 10)
    assert done["periods_elapsed"] == 12 and done["fully_depreciated"] is True

def test_validation_precedence_and_boundaries(store: Store) -> None:
    # Empty fleet first: zeroes, no fabricated percent, 1000 points admitted.
    empty = depreciation.fleet_valuation(store, "declining_balance", 5, 10,
                                         as_of=moment("2026-04-01T00:00:00Z"))
    assert empty["assets"] == [] and empty["by_depot"] == []
    assert empty["totals"] == {"asset_count": 0, "cost_cents": 0, "salvage_cents": 0,
                               "accumulated_cents": 0, "book_value_cents": 0,
                               "fully_depreciated_count": 0, "excluded_not_in_service": 0}
    assert [s["status"] for s in empty["by_status"]] == list(STATUSES)
    series = history.valuation_series(store, "straight_line", 1, 0,
                                      "2026-01-01T00:00:00Z", "2028-09-26T00:00:00Z", 1)
    assert len(series["points"]) == 1000
    assert series["summary"]["book_change_percent"] is None
    assert series["summary"]["lowest_at"] == "2026-01-01T00:00:00Z"
    # Percent tie: +800 on opening 640000 is exactly 0.125%, shown as 0.13.
    make_asset(store, "BASE-1", cost_cents=6400000, created_at="2024-01-01T00:00:00Z")
    make_asset(store, "JOIN-1", cost_cents=800, created_at="2026-03-01T00:00:00Z")
    tie = history.valuation_series(store, "straight_line", 1, 10,
                                   "2026-01-30T00:00:00Z", "2026-03-01T00:00:00Z", 30)
    assert tie["summary"]["opening_book_value_cents"] == 640000
    assert tie["summary"]["book_delta_cents"] == 800
    assert tie["summary"]["book_change_percent"] == 0.13
    make_asset(store, "GEN-1", cost_cents=120000)
    at = moment("2026-04-01T00:00:00Z")
    def schedule(*args: Any, **kwargs: Any) -> Any:
        return depreciation.schedule(store, *args, **kwargs)
    def series_call(*args: Any) -> Any:
        return history.valuation_series(store, *args)
    # Terms first: method, life, salvage, as_of, code shape, existence, service.
    cases: list[tuple[Any, str]] = []
    for code_, method, life, percent, error in [
            ("NOPE-1", "sum_of_years", 0, 99, "bad_choice"),
            ("GEN-1", " straight_line", 1, 0, "bad_choice"),
            ("GEN-1", None, 1, 0, "bad_choice"), ("GEN-1", "x" * 5000, 1, 0, "bad_choice"),
            ("GEN-1", "straight_line", 0, 99, "bad_int"),
            ("GEN-1", "straight_line", 51, 0, "bad_int"),
            ("GEN-1", "straight_line", True, 0, "bad_int"),
            ("GEN-1", "straight_line", 5.0, 0, "bad_int"),
            ("GEN-1", "straight_line", 10**5000, 0, "bad_int"),
            ("GEN-1", "straight_line", 1, -1, "bad_int"),
            ("GEN-1", "straight_line", 1, 91, "bad_int"),
            ("GEN-1", "straight_line", 1, False, "bad_int"),
            ("bad code!", "straight_line", 1, 0, "bad_code"),
            ("", "straight_line", 1, 0, "blank"), (None, "straight_line", 1, 0, "blank"),
            ("gen-1", "straight_line", 1, 0, "asset_not_found")]:
        cases.append((lambda c=code_, m=method, yrs=life, p=percent:
                      schedule(c, m, yrs, p, as_of=at), error))
    for code_, when in [("NOPE-1", datetime(2026, 4, 1)),
                        ("GEN-1", "2026-04-01T00:00:00Z"), ("GEN-1", 20260401),
                        ("GEN-1", datetime(2026, 4, 1, tzinfo=OffsetlessTz())),
                        ("GEN-1", moment("2025-12-31T23:59:59Z"))]:
        cases.append((lambda c=code_, w=when:
                      schedule(c, "straight_line", 1, 0, as_of=w), "bad_time"))
    cases.append((lambda: depreciation.fleet_valuation(store, "nope", 0, 0, as_of=at),
                  "bad_choice"))
    # Series: step, starts, ends, window, point cap, then policy terms.
    jan, feb = "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"
    for args, error in [
            (("nope", 0, 99, "junk", "junk", 0), "bad_int"),
            (("straight_line", 1, 0, "junk", "junk", 3651), "bad_int"),
            (("straight_line", 1, 0, "junk", "junk", True), "bad_int"),
            (("straight_line", 1, 0, datetime(2026, 1, 1), feb, 30), "bad_time"),
            (("straight_line", 1, 0, datetime(2026, 1, 1, tzinfo=OffsetlessTz()), feb, 30),
             "bad_time"),
            (("straight_line", 1, 0, "2026-01-01", feb, 30), "bad_time"),
            (("straight_line", 1, 0, 20260101, feb, 30), "bad_time"),
            (("straight_line", 1, 0, jan,
              moment(feb).replace(microsecond=500000), 30), "bad_time"),
            (("nope", 1, 0, feb, jan, 30), "bad_window"),
            (("nope", 1, 0, jan, jan, 30), "bad_window"),
            (("nope", 1, 0, jan, "2028-09-28T00:00:00Z", 1), "bad_window"),
            (("nope", 1, 0, jan, feb, 30), "bad_choice")]:
        cases.append((lambda a=args: series_call(*a), error))
    before = audit_count(store)
    for call, code in cases:
        error = NotFoundError if code == "asset_not_found" else ValidationError
        with raises_code(error, code) as caught:
            call()
        assert len(str(caught.value)) < 300, code
        assert caught.value.exit_status == (1 if error is NotFoundError else 2)
    assert audit_count(store) == before
    # Exact boundaries admitted; a padded asset code is cleaned.
    for life, percent in ((1, 0), (50, 90), (50, 0), (1, 90)):
        result = schedule(" GEN-1 ", "declining_balance", life, percent, as_of=at)
        assert result["periods_total"] == life * 12
        assert result["asset_code"] == "GEN-1"

def test_current_register_restatement(store: Store) -> None:
    world = build_world(store)
    at = moment("2026-04-01T00:00:00Z")
    before = depreciation.fleet_valuation(store, "straight_line", 1, 0, as_of=at)
    assert before == fleet_model(world, "straight_line", 1, 0, at)
    run = store.connection.execute
    # Rename, recode, re-home, restatus and reprice: the valuation is
    # a model over the register as it stands, so every figure restates.
    south = store.fetch_one("SELECT id FROM depots WHERE code = 'SOUTH'")
    assert south is not None
    run("UPDATE assets SET code = 'GEN-9', name = 'Renamed', depot_id = ?, "
        "status = 'retired', replacement_cents = 240000 WHERE code = 'GEN-1'",
        (int(south["id"]),))
    gen = world.by_code("GEN-1")
    gen.update(code="GEN-9", depot="SOUTH", status="retired", cost=240000)
    with raises_code(NotFoundError, "asset_not_found"):
        depreciation.book_value(store, "GEN-1", "straight_line", 1, 0, as_of=at)
    assert depreciation.schedule(store, "GEN-9", "straight_line", 1, 0, as_of=at) == \
        schedule_model(gen, "straight_line", 1, 0, at)
    after = depreciation.fleet_valuation(store, "straight_line", 1, 0, as_of=at)
    assert after == fleet_model(world, "straight_line", 1, 0, at)
    assert after["totals"]["cost_cents"] != before["totals"]["cost_cents"]
    run("UPDATE assets SET created_at = '2025-01-01T00:00:00Z' WHERE code = 'GEN-9'")
    gen["created"] = "2025-01-01T00:00:00Z"  # in-service edit restates schedule
    restated = depreciation.book_value(store, "GEN-9", "straight_line", 1, 0, as_of=at)
    assert restated["fully_depreciated"] is True
    assert restated == {k: v for k, v in schedule_model(gen, "straight_line", 1, 0, at).items()
                        if k != "periods"}
    series = history.valuation_series(store, "straight_line", 1, 0,
                                      "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z", 30)
    assert series == series_model(world, "straight_line", 1, 0,
                                  moment("2026-01-01T00:00:00Z"), at, 30)
    # Renamed depot listed under its new code; inactive depot keeps its fleet.
    run("UPDATE depots SET code = 'EASTERN' WHERE code = 'EAST'")
    world.depots[world.depots.index("EAST")] = "EASTERN"
    run("UPDATE depots SET active = 0 WHERE code = 'NORTH'")
    fleet = depreciation.fleet_valuation(store, "declining_balance", 5, 10, as_of=at)
    assert fleet == fleet_model(world, "declining_balance", 5, 10, at)
    assert "EASTERN" in [d["depot_code"] for d in fleet["by_depot"]]

def test_cli_law(store: Store, tmp_path: Path,
                 capsys: pytest.CaptureFixture[str]) -> None:
    world = build_world(store)
    db, at = str(tmp_path / "kitward.db"), moment("2026-04-01T00:00:00Z")
    terms = ("--method", "declining_balance", "--life-years", "5",
             "--salvage-percent", "10", "--as-of", "2026-04-01T00:00:00Z")
    code, doc = run_cli_json(db, capsys, "report", "depreciation", "GEN-2", *terms)
    assert code == 0
    assert doc == schedule_model(world.by_code("GEN-2"), "declining_balance", 5, 10, at)
    code, doc = run_cli_json(db, capsys, "report", "book-value", "GEN-2", *terms)
    assert code == 0 and "periods" not in doc
    assert doc["book_value_cents"] == schedule_model(
        world.by_code("GEN-2"), "declining_balance", 5, 10, at)["book_value_cents"]
    code, doc = run_cli_json(db, capsys, "report", "fleet-valuation", *terms)
    assert code == 0 and doc == fleet_model(world, "declining_balance", 5, 10, at)
    code, doc = run_cli_json(
        db, capsys, "report", "valuation-history", "--method", "straight_line",
        "--life-years", "1", "--salvage-percent", "0", "--step-days", "30",
        "--from", "2026-01-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z")
    assert code == 0
    assert doc == series_model(world, "straight_line", 1, 0,
                               moment("2026-01-01T00:00:00Z"), at, 30)
    code, offset_doc = run_cli_json(  # offset spelling values identically
        db, capsys, "report", "fleet-valuation", "--method", "declining_balance",
        "--life-years", "5", "--salvage-percent", "10",
        "--as-of", "2026-04-01T02:00:00+02:00")
    assert code == 0 and offset_doc["as_of"] == "2026-04-01T00:00:00Z"
    assert offset_doc["totals"] == fleet_model(world, "declining_balance", 5, 10, at)["totals"]
    for args, exit_code, error in [
            (("report", "book-value", "NOPE-1", *terms), 1, "asset_not_found"),
            (("report", "depreciation", "FUTURE-1", *terms), 2, "bad_time"),
            (("report", "fleet-valuation", "--method", "straight_line",
              "--life-years", "0", "--salvage-percent", "0"), 2, "bad_int"),
            (("report", "fleet-valuation", "--method", "straight_line",
              "--life-years", "1", "--salvage-percent", "91"), 2, "bad_int"),
            (("report", "valuation-history", "--method", "straight_line",
              "--life-years", "1", "--salvage-percent", "0",
              "--from", "2026-04-01T00:00:00Z", "--to", "2026-01-01T00:00:00Z",
              "--step-days", "30"), 2, "bad_window"),
            (("report", "valuation-history", "--method", "straight_line",
              "--life-years", "1", "--salvage-percent", "0",
              "--from", "2026-01-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z",
              "--step-days", "0"), 2, "bad_int")]:
        code, doc = run_cli_json(db, capsys, *args)
        assert code == exit_code and doc["error"] == error, (args, doc)
    for args in (("report", "book-value", "GEN-1", "--method", "sum_of_years",
                  "--life-years", "1", "--salvage-percent", "0"),
                 ("report", "fleet-valuation", "--method", "straight_line",
                  "--life-years", "1", "--salvage-percent", "0",
                  "--as-of", "garbage")):
        with pytest.raises(SystemExit) as caught:  # argparse refuses first
            run_cli_json(db, capsys, *args)
        assert caught.value.code == 2
