"""Property-style seasonal pricing tests: exact models, seeded worlds.

Random calendars, customers, selections, offsets and windows are priced
against a first-principles model; validation precedence, rounding,
current-register attribution and the CLI law are pinned exactly.
Previews write nothing and never mutate the caller's calendar.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations  # noqa: I001

import copy
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

# fmt: off
from conftest import (
    BrokenTz, OffsetlessTz, WideTz, at, audit_count, cli_ok, insert_asset, insert_category,
    insert_customer, insert_depot, raises_code, run_cli_json, seed_cli, write_json_file,
)
# fmt: on
from kitward import seasonal_pricing
from kitward.errors import KitwardError
from kitward.store import Store

# code -> (daily rate, deposit, status)
ASSETS = {
    "GEN-1": (10000, 50000, "available"),
    "GEN-2": (1050, 2000, "available"),
    "SAW-1": (2500, 10000, "available"),
    "HOIST-1": (5, 100, "available"),
    "PUMP-1": (1, 0, "maintenance"),
    "OLD-1": (7000, 9000, "retired"),
    "GONE-1": (7000, 9000, "lost"),
}
CUSTOMERS = {"ALPHA": 0, "BETA": 0, "GAMMA": 1}  # code -> blocked
PRICEABLE = [code for code, spec in ASSETS.items() if spec[2] in ("available", "maintenance")]
Season = tuple[str, date, date, int]  # name, starts, ends, percent


@pytest.fixture()
def world(store: Store) -> Store:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    for code, blocked in CUSTOMERS.items():
        insert_customer(store, code, blocked=blocked)
    for code, (rate, deposit, status) in ASSETS.items():
        insert_asset(store, code, depot, category, daily_rate_cents=rate,
                     deposit_cents=deposit, status=status)  # fmt: skip
    store.connection.commit()
    return store


def _daily(rate: int, percent: int | None) -> int:
    if percent is None:
        return rate
    adjustment = (rate * abs(percent) + 50) // 100  # half away from zero
    return rate + adjustment if percent > 0 else rate - adjustment


def _calendar(rng: random.Random, seasons: list[Season]) -> dict[str, Any]:
    entries = []
    for name, starts, ends, percent in seasons:
        entries.append({
            "name": f" {name} " if rng.random() < 0.3 else name,
            "starts_on": starts if rng.random() < 0.3 else f" {starts.isoformat()} ",
            "ends_on": ends.isoformat(),
            "percent": percent,
        })  # fmt: skip
    rng.shuffle(entries)
    return {"seasons": entries}


def _random_seasons(rng: random.Random) -> list[Season]:
    seasons: list[Season] = []
    cursor = date(2026, 1, 15) + timedelta(days=rng.randrange(0, 10))
    for index in range(rng.randrange(0, 7)):
        length = rng.randrange(1, 13)
        percent = rng.choice([-90, -50, -33, -20, -1, 1, 10, 25, 33, 50, 200])
        seasons.append((f"s{index}", cursor, cursor + timedelta(days=length), percent))
        cursor += timedelta(days=length + rng.randrange(0, 6))  # touching allowed
    return seasons


def _model(customer: str, codes: list[str], start: datetime, seconds: int,
           seasons: list[Season]) -> dict[str, Any]:  # fmt: skip
    days = max(1, -((7200 - seconds) // 86400))  # two-hour grace, minimum one
    first = start.astimezone(timezone.utc)
    judged = []
    for offset in range(days):
        day = (first + timedelta(days=offset)).date()
        judged.append((day, next((s for s in seasons if s[1] <= day < s[2]), None)))
    season_days = sum(1 for _day, season in judged if season is not None)
    lines, standard_rental, seasonal_rental, deposit = [], 0, 0, 0
    for code in sorted(codes):
        rate, held, _status = ASSETS[code]
        seasonal = sum(_daily(rate, season[3] if season else None) for _day, season in judged)
        lines.append({
            "asset_code": code, "standard_daily_rate_cents": rate,
            "season_days": season_days, "standard_days": days - season_days,
            "standard_cents": days * rate, "seasonal_cents": seasonal,
            "difference_cents": seasonal - days * rate,
        })  # fmt: skip
        standard_rental += days * rate
        seasonal_rental += seasonal
        deposit += held
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    return {
        "customer_code": customer,
        "customer_blocked": bool(CUSTOMERS[customer]),
        "starts_at": first.strftime(stamp),
        "ends_at": (first + timedelta(seconds=seconds)).strftime(stamp),
        "days": days,
        "season_days": season_days,
        "standard_days": days - season_days,
        "day_breakdown": [
            {
                "date": day.isoformat(),
                "season": season[0] if season else None,
                "percent": season[3] if season else None,
            }
            for day, season in judged
        ],
        "lines": lines,
        "standard_rental_cents": standard_rental,
        "seasonal_rental_cents": seasonal_rental,
        "difference_cents": seasonal_rental - standard_rental,
        "deposit_cents": deposit,
        "standard_upfront_cents": standard_rental + deposit,
        "seasonal_upfront_cents": seasonal_rental + deposit,
    }


def test_seeded_preview_walk(world: Store) -> None:
    rng = random.Random(20260202)
    audit_before = audit_count(world)
    seen = {"uplift": 0, "discount": 0, "standard": 0, "blocked": 0,
            "maintenance": 0, "multi": 0, "negative": 0, "positive": 0}  # fmt: skip
    for _step in range(240):
        seasons = _random_seasons(rng)
        calendar = _calendar(rng, seasons)
        untouched = copy.deepcopy(calendar)
        customer = rng.choice(list(CUSTOMERS))
        codes = rng.sample(PRICEABLE, rng.randrange(1, len(PRICEABLE) + 1))
        offset = timezone(timedelta(hours=rng.randrange(-12, 15), minutes=rng.choice([0, 30])))
        start = datetime(2026, 1, 12, tzinfo=timezone.utc) + timedelta(
            days=rng.randrange(0, 55), hours=rng.randrange(0, 24), minutes=rng.randrange(0, 60)
        )
        start = start.astimezone(offset)
        seconds = rng.choice([1, 7200, 93600, 93601, rng.randrange(1, 20 * 86400)])
        named = [f" {code} " if rng.random() < 0.3 else code for code in codes]
        result = seasonal_pricing.price_preview(
            world, f" {customer} ", named, start, start + timedelta(seconds=seconds), calendar
        )
        assert result == _model(customer, codes, start, seconds, seasons)
        assert calendar == untouched  # the caller's calendar is never mutated
        percents = [day["percent"] for day in result["day_breakdown"]]
        seen["uplift"] += any(p is not None and p > 0 for p in percents)
        seen["discount"] += any(p is not None and p < 0 for p in percents)
        seen["standard"] += any(p is None for p in percents)
        seen["blocked"] += result["customer_blocked"]
        seen["maintenance"] += "PUMP-1" in codes
        seen["multi"] += len({day["season"] for day in result["day_breakdown"]} - {None}) > 1
        seen["negative"] += result["difference_cents"] < 0
        seen["positive"] += result["difference_cents"] > 0
    assert all(count >= 5 for count in seen.values()), seen
    assert audit_count(world) == audit_before  # previews write nothing


def test_validate_and_season_on_model() -> None:
    rng = random.Random(77)
    for _step in range(120):
        seasons = _random_seasons(rng)
        calendar = _calendar(rng, seasons)
        expected = {
            "seasons": [
                {
                    "name": name,
                    "starts_on": starts.isoformat(),
                    "ends_on": ends.isoformat(),
                    "percent": percent,
                    "days": (ends - starts).days,
                }
                for name, starts, ends, percent in seasons  # already start-sorted
            ],
            "season_count": len(seasons),
        }
        assert seasonal_pricing.validate_seasonal_calendar(calendar) == expected
        probes = [date(2026, 1, 1), date(2026, 6, 1)]
        for _name, starts, ends, _percent in seasons:
            probes += [starts - timedelta(days=1), starts, ends - timedelta(days=1), ends]
        for probe in probes:
            covering = next((s for s in seasons if s[1] <= probe < s[2]), None)
            found = seasonal_pricing.season_on(calendar, probe)
            if covering is None:
                assert found is None
            else:
                assert found == {
                    "name": covering[0], "starts_on": covering[1].isoformat(),
                    "ends_on": covering[2].isoformat(), "percent": covering[3],
                    "days": (covering[2] - covering[1]).days,
                }  # fmt: skip
    empty = {"seasons": [], "season_count": 0}
    assert seasonal_pricing.validate_seasonal_calendar({}) == empty
    assert seasonal_pricing.validate_seasonal_calendar({"seasons": ()}) == empty
    assert seasonal_pricing.season_on({}, "2026-02-03") is None


def _season(**overrides: Any) -> dict[str, Any]:
    entry = {"name": "peak", "starts_on": "2026-02-03", "ends_on": "2026-02-05", "percent": 25}
    entry.update(overrides)
    return {"seasons": [entry]}


def test_validation_precedence_and_boundaries(world: Store) -> None:
    validate = seasonal_pricing.validate_seasonal_calendar
    cases: list[tuple[Any, str]] = [
        ("peak", "bad_seasonal_calendar"), ({"season": [], "seasons": "x"}, "unknown_field"),
        ({"seasons": "peak"}, "bad_seasonal_calendar"),
        ({"seasons": (entry for entry in [])}, "bad_seasonal_calendar"),
        ({"seasons": ["peak"]}, "bad_seasonal_calendar"),
        ({"seasons": [{"name": "a", "bogus": 1}]}, "unknown_field"),  # unknown before missing
        ({"seasons": [{"name": "a"}]}, "bad_seasonal_calendar"),
        (_season(name=" ", starts_on="bad"), "blank"),  # name before dates
        (_season(name="x" * 81), "too_long"), (_season(name=None), "blank"),
        (_season(starts_on="2026-2-3", ends_on="bad"), "bad_date"),
        (_season(starts_on=datetime(2026, 2, 3, tzinfo=timezone.utc)), "bad_date"),
        (_season(starts_on="2026-02-30"), "bad_date"), (_season(ends_on=20260205), "bad_date"),
        (_season(ends_on="2026-02-03", percent=0), "bad_seasonal_calendar"),  # range first
        (_season(percent=0), "bad_seasonal_calendar"),
        (_season(percent=-91), "bad_int"), (_season(percent=201), "bad_int"),
        (_season(percent=True), "bad_int"), (_season(percent=12.5), "bad_int"),
        (_season(percent="25"), "bad_int"), (_season(percent=10**5000), "bad_int"),
        ({1: {}, "seasons": []}, "unknown_field"),  # mixed-type keys refuse typed
        ({"seasons": [{"name": "a", 1: 2, "bogus": 3}]}, "unknown_field"),
    ]  # fmt: skip
    for calendar, code in cases:
        with raises_code(KitwardError, code):
            validate(calendar)
    # Huge refused values are described, never echoed whole.
    huge = "x" * 5000
    for calendar, code in [
        (huge, "bad_seasonal_calendar"), ({"seasons": huge}, "bad_seasonal_calendar"),
        ({"seasons": [huge]}, "bad_seasonal_calendar"), (_season(starts_on=huge), "bad_date"),
        ({huge: []}, "unknown_field"),
    ]:  # fmt: skip
        with raises_code(KitwardError, code) as caught:
            validate(calendar)
        assert len(str(caught.value)) < 300
    # Duplicate names (after stripping) are judged before overlap.
    duplicate = {"seasons": [
        {"name": " peak ", "starts_on": "2026-02-01", "ends_on": "2026-02-10", "percent": 10},
        {"name": "peak", "starts_on": "2026-02-05", "ends_on": "2026-02-12", "percent": 10},
    ]}  # fmt: skip
    with raises_code(KitwardError, "bad_seasonal_calendar"):
        validate(duplicate)
    overlap = {"seasons": [
        {"name": "a", "starts_on": "2026-02-01", "ends_on": "2026-02-10", "percent": 10},
        {"name": "b", "starts_on": "2026-02-09", "ends_on": "2026-02-12", "percent": 10},
    ]}  # fmt: skip
    with raises_code(KitwardError, "seasonal_overlap"):
        validate(overlap)
    # Exact boundaries admitted: 80-char name, -90/200, 3660-day season, 366 seasons.
    assert validate(_season(name="x" * 80))["season_count"] == 1
    for percent in (-90, 200):
        assert validate(_season(percent=percent))["seasons"][0]["percent"] == percent
    long_season = _season(ends_on=(date(2026, 2, 3) + timedelta(days=3660)).isoformat())
    assert validate(long_season)["seasons"][0]["days"] == 3660
    with raises_code(KitwardError, "bad_seasonal_calendar"):
        validate(_season(ends_on=(date(2026, 2, 3) + timedelta(days=3661)).isoformat()))
    many = {
        "seasons": [
            {
                "name": f"s{i}",
                "starts_on": (date(2026, 1, 1) + timedelta(days=i)).isoformat(),
                "ends_on": (date(2026, 1, 2) + timedelta(days=i)).isoformat(),
                "percent": 10 if i % 2 else -10,
            }
            for i in range(366)
        ]
    }
    assert validate(many)["season_count"] == 366
    with raises_code(KitwardError, "bad_seasonal_calendar"):  # count before entries
        validate({"seasons": ["bad"] * 367})
    # season_on judges the date before the calendar.
    with raises_code(KitwardError, "bad_date"):
        seasonal_pricing.season_on(overlap, "not-a-date")
    with raises_code(KitwardError, "seasonal_overlap"):
        seasonal_pricing.season_on(overlap, "2026-02-04")

    def preview(calendar: Any = None, customer: Any = "ALPHA", assets: Any = None,
                start: Any = None, end: Any = None) -> dict[str, Any]:  # fmt: skip
        return seasonal_pricing.price_preview(
            world,
            customer,
            ["GEN-1"] if assets is None else assets,
            at() if start is None else start,
            at(days=2) if end is None else end,
            _season() if calendar is None else calendar,
        )

    audit_before = audit_count(world)
    preview_cases: list[tuple[dict[str, Any], str]] = [
        ({"calendar": overlap, "customer": "!!"}, "seasonal_overlap"),  # calendar first
        ({"customer": "!!", "start": datetime(2026, 2, 2)}, "bad_code"),  # shape, then window
        ({"start": datetime(2026, 2, 2)}, "bad_time"),
        ({"start": at().replace(tzinfo=OffsetlessTz())}, "bad_time"),
        ({"start": at().replace(tzinfo=BrokenTz())}, "bad_time"),
        ({"start": at().replace(tzinfo=WideTz())}, "bad_time"),
        ({"start": at().replace(microsecond=500000)}, "bad_time"),
        ({"start": "2026-02-02T09:00:00Z"}, "bad_time"),
        ({"end": at()}, "bad_window"), ({"end": at(days=-1)}, "bad_window"),
        ({"assets": "GEN-1"}, "bad_code"), ({"assets": b"GEN-1"}, "bad_code"),
        ({"assets": (code for code in ["GEN-1"])}, "bad_code"),
        ({"assets": []}, "empty_selection"),
        ({"assets": ["GEN-1"] * 1001}, "selection_too_large"),
        ({"assets": ["!!"]}, "bad_code"),
        ({"customer": "NOPE", "assets": ["NOPE"]}, "not_found"),  # customer before assets
        ({"assets": ["NOPE", "OLD-1"]}, "not_found"),  # input order inside expansion
        ({"assets": ["OLD-1", "NOPE"]}, "asset_unavailable"),
        ({"assets": ["GEN-1", " GEN-1 "]}, "duplicate_asset"),
        ({"assets": ["OLD-1", "OLD-1"]}, "asset_unavailable"),
        ({"assets": ["GONE-1"]}, "asset_unavailable"),
    ]  # fmt: skip
    for kwargs, code in preview_cases:
        with raises_code(KitwardError, code):
            preview(**kwargs)
    assert preview(assets=("GEN-1", "PUMP-1"))["days"] == 2  # tuple, maintenance prices
    assert audit_count(world) == audit_before


def test_rounding_grace_and_overflow(world: Store) -> None:
    february = _season(starts_on="2026-02-01", ends_on="2026-03-01", percent=33)
    # Hand figures: 33% rounds half away from zero per asset per day.
    expected = {"PUMP-1": 1, "HOIST-1": 7, "GEN-2": 1397, "SAW-1": 3325}
    for code, daily in expected.items():
        result = seasonal_pricing.price_preview(world, "ALPHA", [code], at(), at(days=1), february)
        assert result["lines"][0]["seasonal_cents"] == daily
    february["seasons"][0]["percent"] = -33
    expected = {"PUMP-1": 1, "HOIST-1": 3, "GEN-2": 703, "SAW-1": 1675}
    for code, daily in expected.items():
        result = seasonal_pricing.price_preview(world, "ALPHA", [code], at(), at(days=1), february)
        assert result["lines"][0]["seasonal_cents"] == daily
    for percent in (-90, -50, -1, 1, 50, 200):
        february["seasons"][0]["percent"] = percent
        for code in PRICEABLE:
            result = seasonal_pricing.price_preview(
                world, "ALPHA", [code], at(), at(days=1), february
            )
            assert result["lines"][0]["seasonal_cents"] == _daily(ASSETS[code][0], percent)
            assert result["deposit_cents"] == ASSETS[code][1]  # deposits never adjusted
    # Grace edges against a season starting on the second block-start date.
    for seconds, days in [(1, 1), (7200, 1), (86400, 1), (93600, 1), (93601, 2),
                          (172800, 2), (180000, 2), (180001, 3)]:  # fmt: skip
        result = seasonal_pricing.price_preview(
            world, "ALPHA", ["GEN-1"], at(), at(seconds=seconds), _season()
        )
        assert result["days"] == days
        assert result["seasonal_rental_cents"] == 10000 + (days - 1) * 12500
    # The same instant spelled in three offsets previews identically.
    instant = datetime(2026, 2, 2, 23, 30, tzinfo=timezone.utc)
    spellings = [instant, instant.astimezone(timezone(timedelta(hours=5, minutes=30))),
                 instant.astimezone(timezone(timedelta(hours=-8)))]  # fmt: skip
    results = [
        seasonal_pricing.price_preview(
            world, "ALPHA", ["GEN-1"], start, start + timedelta(days=3), _season()
        )
        for start in spellings
    ]
    assert results[0] == results[1] == results[2]
    # Preview length cap: 3660 billable days admitted, one more refused.
    result = seasonal_pricing.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=3660), {})
    assert result["days"] == 3660 and len(result["day_breakdown"]) == 3660
    with raises_code(KitwardError, "bad_window"):
        seasonal_pricing.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=3661), {})
    # Storable cap: seasonal and standard totals refuse typed, never wrap.
    with world.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = ? WHERE code = 'GEN-1'", (10**14,))
    surge = _season(starts_on="2026-02-01", ends_on="2026-03-01", percent=200)
    with raises_code(KitwardError, "bad_money"):
        seasonal_pricing.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=1), surge)
    with raises_code(KitwardError, "bad_money"):
        seasonal_pricing.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=2), {})


def test_current_register_attribution(world: Store) -> None:
    calendar = _season()
    before = seasonal_pricing.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=4), calendar)
    assert before["seasonal_rental_cents"] == 45000 and before["customer_blocked"] is False
    with world.transaction() as conn:
        conn.execute(
            "UPDATE assets SET daily_rate_cents = 20000, deposit_cents = 1 WHERE code = 'GEN-1'"
        )
        conn.execute("UPDATE customers SET blocked = 1 WHERE code = 'ALPHA'")
    after = seasonal_pricing.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=4), calendar)
    assert after["seasonal_rental_cents"] == 90000 and after["deposit_cents"] == 1
    assert after["customer_blocked"] is True  # blocked previews, flagged, at current rates
    # The calendar is caller-held: editing it reprices the next preview at once.
    calendar["seasons"][0]["percent"] = -50
    edited = seasonal_pricing.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=4), calendar)
    assert edited["seasonal_rental_cents"] == 20000 + 10000 + 10000 + 20000
    with world.transaction() as conn:
        conn.execute(
            "UPDATE assets SET code = 'GEN-9', status = 'maintenance' WHERE code = 'GEN-1'"
        )
    with raises_code(KitwardError, "not_found"):
        seasonal_pricing.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=1), calendar)
    renamed = seasonal_pricing.price_preview(world, "ALPHA", ["GEN-9"], at(), at(days=1), calendar)
    assert renamed["lines"][0]["asset_code"] == "GEN-9"  # maintenance still prices
    with world.transaction() as conn:
        conn.execute("UPDATE assets SET status = 'retired' WHERE code = 'GEN-9'")
    with raises_code(KitwardError, "asset_unavailable"):
        seasonal_pricing.price_preview(world, "ALPHA", ["GEN-9"], at(), at(days=1), calendar)


def test_cli_seasonal_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "cli.db")
    seed_cli(db, capsys)  # DRILL-1 at 25.00/day, 100.00 deposit; CUST-1
    calendar_file = write_json_file(tmp_path / "calendar.json", _season())
    assert cli_ok(db, capsys, "seasonal", "validate", "--calendar-file", calendar_file) == {
        "seasons": [
            {
                "name": "peak",
                "starts_on": "2026-02-03",
                "ends_on": "2026-02-05",
                "percent": 25,
                "days": 2,
            }
        ],
        "season_count": 1,
    }
    # fmt: off
    preview = cli_ok(db, capsys, "seasonal", "preview", "CUST-1", "DRILL-1",
                     "--from", "2026-02-02T09:00:00Z", "--to", "2026-02-06T09:00:00Z",
                     "--calendar-file", calendar_file)
    # fmt: on
    assert (
        preview["days"],
        preview["season_days"],
        preview["standard_rental_cents"],
        preview["seasonal_rental_cents"],
        preview["difference_cents"],
    ) == (4, 2, 10000, 11250, 1250)  # fmt: skip
    assert (preview["deposit_cents"], preview["seasonal_upfront_cents"]) == (10000, 21250)
    status, document = run_cli_json(
        db, capsys, "seasonal", "on", "2026-02-03", "--calendar-file", calendar_file
    )
    assert status == 0 and document["name"] == "peak" and document["percent"] == 25
    status, document = run_cli_json(
        db, capsys, "seasonal", "on", "2026-02-05", "--calendar-file", calendar_file
    )
    assert status == 1 and document is None  # end date is out of season
    overlap_file = write_json_file(tmp_path / "overlap.json", {"seasons": [
        {"name": "a", "starts_on": "2026-02-01", "ends_on": "2026-02-10", "percent": 10},
        {"name": "b", "starts_on": "2026-02-09", "ends_on": "2026-02-12", "percent": 10},
    ]})  # fmt: skip
    status, document = run_cli_json(db, capsys, "seasonal", "validate",
                                    "--calendar-file", overlap_file)  # fmt: skip
    assert status == 2 and document["error"] == "seasonal_overlap"
    # fmt: off
    status, document = run_cli_json(db, capsys, "seasonal", "preview", "NOPE", "DRILL-1",
                                    "--from", "2026-02-02T09:00:00Z",
                                    "--to", "2026-02-04T09:00:00Z",
                                    "--calendar-file", calendar_file)
    # fmt: on
    assert status == 1 and document["error"] == "not_found"
    list_file = write_json_file(tmp_path / "list.json", [1, 2])
    status, document = run_cli_json(db, capsys, "seasonal", "validate",
                                    "--calendar-file", list_file)  # fmt: skip
    assert status == 2 and document["error"] == "bad_file"
    status, document = run_cli_json(db, capsys, "seasonal", "validate",
                                    "--calendar-file", str(tmp_path / "missing.json"))  # fmt: skip
    assert status == 2 and document["error"] == "bad_file"
