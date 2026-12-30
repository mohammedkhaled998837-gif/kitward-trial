"""Property laws for depreciation: monthly schedules anchored on the
in-service instant (calendar months, day clamped then recovering),
only completed periods counting, straight line by cumulative rounding
and double-declining switching to straight line, both landing exactly
on salvage. A rich seeded fleet is checked whole-dict against a
first-principles model across random terms and instants, then
boundaries, validation, register and CLI pinned."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import calendar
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
from kitward import depreciation as dep
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
STATUSES = ("available", "maintenance", "retired", "lost")

def moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
def stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def half_up(value: Fraction) -> int:
    return int(value + Fraction(1, 2))  # non-negative rationals only
def add_months(when: datetime, months: int) -> datetime:
    total = when.year * 12 + (when.month - 1) + months
    year, month = divmod(total, 12)
    day = min(when.day, calendar.monthrange(year, month + 1)[1])
    return when.replace(year=year, month=month + 1, day=day)
def amounts(cost: int, base: int, periods: int, method: str) -> list[int]:
    if method == "straight_line":
        out, done = [], 0
        for index in range(1, periods + 1):
            target = half_up(Fraction(base * index, periods))
            out.append(target - done)
            done = target
        return out
    out, book, remaining = [], cost, base
    for index in range(periods):
        amount = min(remaining, max(half_up(Fraction(2 * book, periods)),
                                    half_up(Fraction(remaining, periods - index))))
        out.append(amount)
        book -= amount
        remaining -= amount
    return out
def valuation(cost: int, in_service: datetime, method: str, life: int,
              salvage_percent: int, as_of: datetime) -> dict[str, Any]:
    periods_total = life * 12
    salvage = half_up(Fraction(cost * salvage_percent, 100))
    base = cost - salvage
    figures = amounts(cost, base, periods_total, method)
    periods, accumulated, elapsed_count = [], 0, 0
    for index, amount in enumerate(figures):
        starts, ends = add_months(in_service, index), add_months(in_service, index + 1)
        accumulated += amount
        elapsed = ends <= as_of
        elapsed_count += elapsed
        periods.append({"period": index + 1, "starts_at": stamp(starts),
                        "ends_at": stamp(ends), "amount_cents": amount,
                        "accumulated_cents": accumulated,
                        "book_value_cents": cost - accumulated, "elapsed": elapsed})
    to_date = sum(figures[:elapsed_count])
    return {"cost_cents": cost, "salvage_cents": salvage, "depreciable_base_cents": base,
            "periods_total": periods_total, "periods_elapsed": elapsed_count,
            "accumulated_cents": to_date, "book_value_cents": cost - to_date,
            "fully_depreciated": to_date >= base, "periods": periods}

class World:
    """Seeded register, mirrored in memory for the exact model."""
    def __init__(self, store: Store) -> None:
        self.store = store
        self.assets: list[dict[str, Any]] = []
        self.depots: dict[str, int] = {}
        self.category = insert_category(store, "POWER")
    def depot(self, code: str) -> int:
        if code not in self.depots:
            self.depots[code] = insert_depot(self.store, code)
        return self.depots[code]
    def asset(self, code: str, depot: str = "NORTH", status: str = "available",
              cost: int = 120000, created: str = "2026-01-01T00:00:00Z") -> dict[str, Any]:
        asset_id = int(self.store.connection.execute(
            "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
            "deposit_cents, replacement_cents, status, created_at) "
            "VALUES (?, ?, ?, ?, 10000, 50000, ?, ?, ?)",
            (code, f"Asset {code}", self.category, self.depot(depot), cost, status,
             created)).lastrowid or 0)
        entry = {"id": asset_id, "code": code, "depot": depot, "status": status,
                 "cost": cost, "created": created}
        self.assets.append(entry)
        return entry
    def by_code(self, code: str) -> dict[str, Any]:
        return next(asset for asset in self.assets if asset["code"] == code)

def model_schedule(entry: dict[str, Any], method: str, life: int, salvage: int,
                   as_of: datetime) -> dict[str, Any]:
    in_service = moment(entry["created"])
    return {"asset_code": entry["code"], "depot_code": entry["depot"],
            "status": entry["status"], "method": method, "life_years": life,
            "salvage_percent": salvage, "in_service_at": stamp(in_service),
            "as_of": stamp(as_of),
            **valuation(entry["cost"], in_service, method, life, salvage, as_of)}
def model_fleet(world: World, method: str, life: int, salvage: int,
                as_of: datetime) -> dict[str, Any]:
    assets, excluded = [], 0
    for entry in sorted(world.assets, key=lambda item: item["code"]):
        in_service = moment(entry["created"])
        if in_service > as_of:
            excluded += 1
            continue
        valued = valuation(entry["cost"], in_service, method, life, salvage, as_of)
        assets.append({"asset_code": entry["code"], "depot_code": entry["depot"],
                       "status": entry["status"], "in_service_at": stamp(in_service),
                       "cost_cents": valued["cost_cents"],
                       "salvage_cents": valued["salvage_cents"],
                       "accumulated_cents": valued["accumulated_cents"],
                       "book_value_cents": valued["book_value_cents"],
                       "fully_depreciated": valued["fully_depreciated"]})
    def totals(group: list[dict[str, Any]]) -> dict[str, Any]:
        return {"asset_count": len(group),
                "cost_cents": sum(a["cost_cents"] for a in group),
                "accumulated_cents": sum(a["accumulated_cents"] for a in group),
                "book_value_cents": sum(a["book_value_cents"] for a in group)}
    return {"method": method, "life_years": life, "salvage_percent": salvage,
            "as_of": stamp(as_of), "assets": assets,
            "by_depot": [{"depot_code": code, **totals(
                [a for a in assets if a["depot_code"] == code])}
                for code in sorted(world.depots)],
            "by_status": [{"status": status, **totals(
                [a for a in assets if a["status"] == status])} for status in STATUSES],
            "totals": {**totals(assets),
                       "salvage_cents": sum(a["salvage_cents"] for a in assets),
                       "fully_depreciated_count":
                           sum(1 for a in assets if a["fully_depreciated"]),
                       "excluded_not_in_service": excluded}}

def build_world(store: Store) -> World:
    world = World(store)
    world.depot("EAST")  # a depot with no assets still lists, at zero
    world.asset("GEN-1", cost=120000, created="2026-01-31T09:00:00Z")
    world.asset("DRILL-1", depot="SOUTH", status="maintenance", cost=100001,
                created="2024-02-29T00:00:00Z")
    world.asset("OLD-1", status="retired", cost=99999, created="2020-06-15T12:00:00Z")
    world.asset("LOST-1", depot="SOUTH", status="lost", cost=5,
                created="2025-12-31T23:59:59Z")
    world.asset("FREE-1", cost=0, created="2026-01-01T00:00:00Z")
    world.asset("PENNY-1", depot="SOUTH", cost=1, created="2026-03-01T00:00:00Z")
    world.asset("BIG-1", cost=10**12, created="2023-01-01T02:00:00+02:00")
    world.asset("FUTURE-1", status="lost", cost=777777, created="2027-06-01T00:00:00Z")
    world.asset("a-1", depot="SOUTH", cost=33333, created="2026-02-15T08:30:00Z")
    return world

def test_seeded_sweep_exact_models(store: Store) -> None:
    world = build_world(store)
    rng = random.Random(20261227)
    before = audit_count(store)
    seen = {"excluded": 0, "fully": 0, "early_refusal": 0, "zero_tail": 0, "declining": 0}
    origin = moment("2023-01-01T00:00:00Z")
    for _ in range(160):
        method = rng.choice(dep.METHODS)
        life = rng.choice([1, 1, 2, 3, 5, 7, 10, 25, 50])
        salvage = rng.choice([0, 1, 10, 25, 50, 89, 90])
        as_of = origin + timedelta(seconds=rng.randrange(0, 11 * 366 * 86400))
        fleet = dep.fleet_valuation(store, method, life, salvage, as_of=as_of)
        assert fleet == model_fleet(world, method, life, salvage, as_of)
        seen["excluded"] += fleet["totals"]["excluded_not_in_service"] > 0
        seen["fully"] += fleet["totals"]["fully_depreciated_count"] > 0
        seen["declining"] += method == "declining_balance"
        entry = rng.choice(world.assets)
        if as_of < moment(entry["created"]):
            seen["early_refusal"] += 1
            with raises_code(ValidationError, "bad_time"):
                dep.schedule(store, entry["code"], method, life, salvage, as_of=as_of)
            continue
        expected = model_schedule(entry, method, life, salvage, as_of)
        result = dep.schedule(store, entry["code"], method, life, salvage, as_of=as_of)
        assert result == expected
        assert dep.book_value(store, entry["code"], method, life, salvage,
                              as_of=as_of) == {k: v for k, v in expected.items()
                                                if k != "periods"}
        figures = [p["amount_cents"] for p in result["periods"]]
        assert sum(figures) == result["depreciable_base_cents"]
        assert result["periods"][-1]["book_value_cents"] == result["salvage_cents"]
        assert all(p["book_value_cents"] >= result["salvage_cents"]
                   for p in result["periods"])
        seen["zero_tail"] += figures[-1] == 0 and result["depreciable_base_cents"] > 0
    assert seen["excluded"] >= 20 and seen["fully"] >= 20
    assert seen["early_refusal"] >= 3 and seen["zero_tail"] >= 3
    assert seen["declining"] >= 40
    assert audit_count(store) == before  # reads write nothing

def test_boundaries_anchors_and_rounding(store: Store) -> None:
    world = World(store)
    world.asset("LEAP-1", cost=120000, created="2024-01-31T09:00:00Z")
    result = dep.schedule(store, "LEAP-1", "straight_line", 5, 0,
                          as_of=moment("2024-01-31T09:00:00Z"))
    assert [p["ends_at"] for p in result["periods"][:4]] == [
        "2024-02-29T09:00:00Z", "2024-03-31T09:00:00Z",
        "2024-04-30T09:00:00Z", "2024-05-31T09:00:00Z"]  # clamp, then recover
    assert result["periods_elapsed"] == 0 and result["accumulated_cents"] == 0
    assert result["periods"][11]["ends_at"] == "2025-01-31T09:00:00Z"
    world.asset("LEAP-2", cost=120000, created="2024-02-29T00:00:00Z")
    leap = dep.schedule(store, "LEAP-2", "straight_line", 5, 0,
                        as_of=moment("2024-02-29T00:00:00Z"))
    assert leap["periods"][11]["ends_at"] == "2025-02-28T00:00:00Z"
    assert leap["periods"][47]["ends_at"] == "2028-02-29T00:00:00Z"
    # A period ending exactly at as_of has completed; one second
    # earlier it has not, and there is no daily proration between.
    for text, elapsed in (("2024-02-29T08:59:59Z", 0), ("2024-02-29T09:00:00Z", 1),
                          ("2024-03-15T00:00:00Z", 1), ("2024-03-31T09:00:00Z", 2)):
        valued = dep.book_value(store, "LEAP-1", "straight_line", 5, 0, as_of=moment(text))
        assert valued["periods_elapsed"] == elapsed
        assert valued["accumulated_cents"] == elapsed * 2000
    with raises_code(ValidationError, "bad_time"):  # one second too early
        dep.book_value(store, "LEAP-1", "straight_line", 5, 0,
                       as_of=moment("2024-01-31T08:59:59Z"))
    # Long past the life: every period elapsed, book value is salvage.
    done = dep.book_value(store, "LEAP-1", "declining_balance", 1, 10,
                          as_of=moment("2126-01-01T00:00:00Z"))
    assert done["periods_elapsed"] == 12 and done["book_value_cents"] == 12000
    assert done["fully_depreciated"] is True
    # Salvage rounds half away from zero; a base rounded to nothing is
    # fully depreciated from the first instant, never negative.
    for code, cost, percent, salvage in (("TIE-1", 50, 1, 1), ("TIE-2", 150, 1, 2),
                                         ("TIE-3", 149, 1, 1), ("TIE-4", 1, 90, 1),
                                         ("TIE-5", 5, 90, 5), ("TIE-6", 99999, 10, 10000)):
        world.asset(code, cost=cost)
        valued = dep.book_value(store, code, "straight_line", 1, percent,
                                as_of=moment("2026-01-01T00:00:00Z"))
        assert valued["salvage_cents"] == salvage
        assert valued["depreciable_base_cents"] == cost - salvage
        assert valued["fully_depreciated"] is (cost == salvage)
    # Cumulative rounding tie: base 6 over 12 periods alternates 1, 0.
    world.asset("SIX-1", cost=6)
    six = dep.schedule(store, "SIX-1", "straight_line", 1, 0,
                       as_of=moment("2026-01-01T00:00:00Z"))
    assert [p["amount_cents"] for p in six["periods"]] == [1, 0] * 6
    # Random terms: amounts always sum to the base, book value never
    # rises and never dips below salvage; straight line spreads by at
    # most one cent between periods.
    rng = random.Random(7)
    for index in range(40):
        code = f"RND-{index}"
        entry = world.asset(code, cost=rng.randrange(0, 10**7),
                            created="2025-01-15T00:00:00Z")
        method, life, salvage = (rng.choice(dep.METHODS), rng.randrange(1, 51),
                                 rng.randrange(0, 91))
        as_of = moment("2026-06-01T00:00:00Z")
        result = dep.schedule(store, code, method, life, salvage, as_of=as_of)
        assert result == model_schedule(entry, method, life, salvage, as_of)
        figures = [p["amount_cents"] for p in result["periods"]]
        books = [p["book_value_cents"] for p in result["periods"]]
        assert sum(figures) == result["depreciable_base_cents"]
        assert books == sorted(books, reverse=True)
        if method == "straight_line":
            assert max(figures) - min(figures) <= 1

def test_validation_precedence_and_boundaries(store: Store) -> None:
    world = build_world(store)
    gen = world.by_code("GEN-1")
    at = moment("2026-04-01T00:00:00Z")
    def refused(code: str, call: Any) -> None:
        with pytest.raises(ValidationError) as caught:
            call()
        assert caught.value.code == code and caught.value.exit_status == 2
        assert len(str(caught.value)) < 300
    # Terms judge method, then life, then salvage, before as_of and code.
    for method in (None, 123, ["straight_line"], "Straight_Line", " straight_line",
                   "sum_of_years", "x" * 5000):
        refused("bad_choice", lambda m=method: dep.schedule(store, "GEN-1", m, 0, -1))
    for life in (True, 5.0, "5", None, 0, 51, -1, 10**5000, -(10**5000)):
        refused("bad_int", lambda n=life: dep.schedule(store, "GEN-1", "straight_line", n, -1))
    for salvage in (False, 10.0, "10", None, -1, 91, 10**5000):
        refused("bad_int", lambda n=salvage: dep.schedule(store, "GEN-1", "straight_line", 5, n))
    refused("bad_choice", lambda: dep.fleet_valuation(store, "nope", 5, 10, as_of=None))
    refused("bad_choice", lambda: dep.schedule(store, "not a code!", "nope", 5, 10,
                                                as_of=datetime(2026, 4, 1)))
    # as_of judges before the asset code; only aware datetimes answer.
    for bad_as_of in (datetime(2026, 4, 1), "2026-04-01T00:00:00Z", date(2026, 4, 1),
                      20260401, b"2026-04-01", datetime(2026, 4, 1, tzinfo=OffsetlessTz()),
                      datetime(2026, 4, 1, tzinfo=BrokenTz()),
                      datetime(2026, 4, 1, tzinfo=WideTz()),
                      datetime(2026, 4, 1, microsecond=500000, tzinfo=UTC)):
        refused("bad_time", lambda a=bad_as_of: dep.schedule(
            store, "not a code!", "straight_line", 5, 10, as_of=a))
        refused("bad_time", lambda a=bad_as_of: dep.fleet_valuation(
            store, "straight_line", 5, 10, as_of=a))
    # Code shape, then existence (case-sensitive, padding stripped).
    for code, refusal in (("", "blank"), ("   ", "blank"), (123, "blank"), (None, "blank"),
                          ("not a code!", "bad_code"), ("-GEN", "bad_code"),
                          ("G" * 65, "too_long")):
        refused(refusal, lambda c=code: dep.book_value(store, c, "straight_line", 5, 10, as_of=at))
    for code in ("NOPE-1", "gen-1", " GEN-9 "):
        with pytest.raises(NotFoundError) as missing:
            dep.book_value(store, code, "straight_line", 5, 10, as_of=at)
        assert missing.value.code == "asset_not_found"
        assert missing.value.exit_status == 1
    assert dep.book_value(store, " GEN-1 ", "straight_line", 5, 10,
                          as_of=at)["asset_code"] == "GEN-1"
    # Existence before the in-service refusal; exact boundaries admit.
    refused("bad_time", lambda: dep.book_value(
        store, "GEN-1", "straight_line", 5, 10,
        as_of=moment(gen["created"]) - timedelta(seconds=1)))
    for life, salvage in ((1, 0), (1, 90), (50, 0), (50, 90)):
        valued = dep.book_value(store, "GEN-1", "declining_balance", life, salvage, as_of=at)
        assert valued == {k: v for k, v in model_schedule(
            gen, "declining_balance", life, salvage, at).items() if k != "periods"}

def test_fleet_empty_excluded_and_hand_figures(store: Store) -> None:
    at = moment("2026-04-01T00:00:00Z")
    empty = dep.fleet_valuation(store, "declining_balance", 5, 10, as_of=at)
    assert empty == {"method": "declining_balance", "life_years": 5, "salvage_percent": 10,
                     "as_of": "2026-04-01T00:00:00Z", "assets": [], "by_depot": [],
                     "by_status": [{"status": status, "asset_count": 0, "cost_cents": 0,
                                    "accumulated_cents": 0, "book_value_cents": 0}
                                   for status in STATUSES],
                     "totals": {"asset_count": 0, "cost_cents": 0, "accumulated_cents": 0,
                                "book_value_cents": 0, "salvage_cents": 0,
                                "fully_depreciated_count": 0, "excluded_not_in_service": 0}}
    world = World(store)
    world.depot("EAST")
    world.asset("GEN-1", cost=120000, created="2026-01-01T00:00:00Z")
    world.asset("DRILL-1", depot="SOUTH", status="maintenance", cost=60000,
                created="2026-02-01T00:00:00Z")
    world.asset("OLD-1", status="retired", cost=12000, created="2025-01-01T00:00:00Z")
    world.asset("FUTURE-1", depot="SOUTH", status="lost", cost=99999,
                created="2027-01-01T00:00:00Z")
    # Before every asset entered service all are excluded, depots zero.
    early = dep.fleet_valuation(store, "straight_line", 1, 10,
                                as_of=moment("2024-12-31T23:59:59Z"))
    assert early == model_fleet(world, "straight_line", 1, 10,
                                moment("2024-12-31T23:59:59Z"))
    assert early["totals"]["excluded_not_in_service"] == 4 and early["assets"] == []
    result = dep.fleet_valuation(store, "straight_line", 1, 10, as_of=at)
    assert result == model_fleet(world, "straight_line", 1, 10, at)
    # Hand figures: GEN 3 of 12 periods, DRILL 2, OLD all 12 (fully),
    # FUTURE excluded entirely rather than valued at cost.
    assert [a["asset_code"] for a in result["assets"]] == ["DRILL-1", "GEN-1", "OLD-1"]
    assert result["totals"] == {"asset_count": 3, "cost_cents": 192000,
                                "accumulated_cents": 46800, "book_value_cents": 145200,
                                "salvage_cents": 19200, "fully_depreciated_count": 1,
                                "excluded_not_in_service": 1}
    assert result["by_depot"] == [
        {"depot_code": "EAST", "asset_count": 0, "cost_cents": 0,
         "accumulated_cents": 0, "book_value_cents": 0},
        {"depot_code": "NORTH", "asset_count": 2, "cost_cents": 132000,
         "accumulated_cents": 37800, "book_value_cents": 94200},
        {"depot_code": "SOUTH", "asset_count": 1, "cost_cents": 60000,
         "accumulated_cents": 9000, "book_value_cents": 51000}]
    assert [(row["status"], row["asset_count"]) for row in result["by_status"]] == [
        ("available", 1), ("maintenance", 1), ("retired", 1), ("lost", 0)]
    for key in ("asset_count", "cost_cents", "accumulated_cents", "book_value_cents"):
        assert result["totals"][key] == sum(row[key] for row in result["by_depot"])
        assert result["totals"][key] == sum(row[key] for row in result["by_status"])
    # Created exactly at as_of is in service, with nothing elapsed.
    exact = dep.fleet_valuation(store, "straight_line", 1, 10,
                                as_of=moment("2026-02-01T00:00:00Z"))
    drill = next(a for a in exact["assets"] if a["asset_code"] == "DRILL-1")
    assert drill["accumulated_cents"] == 0 and drill["book_value_cents"] == 60000

def test_current_register_restatement_and_default(store: Store) -> None:
    world = build_world(store)
    at = moment("2026-04-01T00:00:00Z")
    before = audit_count(store)
    gen = world.by_code("GEN-1")
    first = dep.schedule(store, "GEN-1", "declining_balance", 3, 10, as_of=at)
    assert first == model_schedule(gen, "declining_balance", 3, 10, at)
    # Offset spelling of the same instant reproduces the schedule exactly.
    offset = datetime(2026, 4, 1, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert dep.schedule(store, "GEN-1", "declining_balance", 3, 10, as_of=offset) == first
    # The register is current truth: recode, move, restatus and revalue
    # restate the whole schedule at once; the old code is gone.
    store.connection.execute(
        "UPDATE assets SET code = 'GEN-9', depot_id = ?, status = 'maintenance', "
        "replacement_cents = 200001, created_at = '2025-01-31T09:00:00Z' WHERE id = ?",
        (world.depot("SOUTH"), gen["id"]))
    gen.update(code="GEN-9", depot="SOUTH", status="maintenance", cost=200001,
               created="2025-01-31T09:00:00Z")
    restated = dep.schedule(store, "GEN-9", "declining_balance", 3, 10, as_of=at)
    assert restated == model_schedule(gen, "declining_balance", 3, 10, at)
    assert restated["cost_cents"] != first["cost_cents"]
    assert dep.fleet_valuation(store, "declining_balance", 3, 10,
                               as_of=at) == model_fleet(world, "declining_balance", 3, 10, at)
    with raises_code(NotFoundError, "asset_not_found"):
        dep.book_value(store, "GEN-1", "declining_balance", 3, 10, as_of=at)
    # Default instant is now at whole-second precision, and the answer
    # is exactly the model at its own reported instant.
    now = dep.book_value(store, "OLD-1", "straight_line", 5, 10)
    reported = moment(now["as_of"])
    assert abs((datetime.now(UTC) - reported).total_seconds()) < 120
    assert now == {k: v for k, v in model_schedule(
        world.by_code("OLD-1"), "straight_line", 5, 10, reported).items() if k != "periods"}
    fleet_now = dep.fleet_valuation(store, "straight_line", 5, 10)
    assert fleet_now == model_fleet(world, "straight_line", 5, 10,
                                    moment(fleet_now["as_of"]))
    assert audit_count(store) == before

def test_cli_law(store: Store, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world = build_world(store)
    db = str(tmp_path / "kitward.db")
    at = "2026-04-01T00:00:00Z"
    terms = ["--method", "declining_balance", "--life-years", "3",
             "--salvage-percent", "10", "--as-of", at]
    code, schedule = run_cli_json(db, capsys, "report", "depreciation", "GEN-1", *terms)
    assert code == 0
    assert schedule == model_schedule(world.by_code("GEN-1"), "declining_balance", 3, 10,
                                      moment(at))
    code, valued = run_cli_json(db, capsys, "report", "book-value", "GEN-1", *terms)
    assert code == 0 and valued == {k: v for k, v in schedule.items() if k != "periods"}
    code, fleet = run_cli_json(db, capsys, "report", "fleet-valuation", *terms)
    assert code == 0  # excluded and fully depreciated assets are not negative
    assert fleet == model_fleet(world, "declining_balance", 3, 10, moment(at))
    assert fleet["totals"]["excluded_not_in_service"] >= 1
    for args, exit_code, error in [
            (("report", "depreciation", "NOPE-1", *terms), 1, "asset_not_found"),
            (("report", "book-value", "FUTURE-1", *terms), 2, "bad_time"),
            (("report", "depreciation", "GEN-1", "--method", "straight_line",
              "--life-years", "0", "--salvage-percent", "10"), 2, "bad_int"),
            (("report", "fleet-valuation", "--method", "straight_line",
              "--life-years", "51", "--salvage-percent", "10"), 2, "bad_int"),
            (("report", "fleet-valuation", "--method", "straight_line",
              "--life-years", "5", "--salvage-percent", "91"), 2, "bad_int")]:
        code, doc = run_cli_json(db, capsys, *args)
        assert code == exit_code and doc["error"] == error, (args, doc)
    for args in (("report", "depreciation", "GEN-1", "--method", "sum_of_years",
                  "--life-years", "5", "--salvage-percent", "10"),
                 ("report", "depreciation", "GEN-1", "--method", "straight_line",
                  "--life-years", "five", "--salvage-percent", "10"),
                 ("report", "depreciation", "GEN-1", "--method", "straight_line",
                  "--life-years", "5"),
                 ("report", "fleet-valuation", "--method", "straight_line",
                  "--life-years", "5", "--salvage-percent", "10", "--as-of", "garbage")):
        with pytest.raises(SystemExit) as caught:  # argparse refuses the shape
            run_cli_json(db, capsys, *args)
        assert caught.value.code == 2
