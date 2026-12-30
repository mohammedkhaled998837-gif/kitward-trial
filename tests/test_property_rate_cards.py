"""Property-style rate-card tests: exact models over seeded worlds.

Random cards, customers, selections and windows are priced against a
first-principles model; validation precedence, current-register
attribution and the CLI law are pinned exactly. Previews write nothing.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations  # noqa: I001

import copy
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

# fmt: off
from conftest import (
    BrokenTz, OffsetlessTz, WideTz, at, audit_count, cli_ok, insert_asset, insert_category,
    insert_customer, insert_depot, run_cli_json, seed_cli, write_json_file,
)
# fmt: on
from kitward import rate_cards
from kitward.errors import KitwardError
from kitward.store import Store

# code -> (category, daily rate, deposit, status)
ASSETS = {
    "GEN-1": ("POWER", 10000, 50000, "available"),
    "GEN-2": ("POWER", 1050, 2000, "available"),
    "SAW-1": ("TOOL", 2500, 10000, "available"),
    "HOIST-1": ("TOOL", 5, 100, "available"),
    "PUMP-1": ("POWER", 1, 0, "maintenance"),
    "OLD-1": ("TOOL", 7000, 9000, "retired"),
    "GONE-1": ("POWER", 7000, 9000, "lost"),
}
CUSTOMERS = {"ALPHA": 0, "BETA": 0, "GAMMA": 1}  # code -> blocked
PRICEABLE = [code for code, spec in ASSETS.items() if spec[3] in ("available", "maintenance")]


@pytest.fixture()
def world(store: Store) -> Store:
    depot = insert_depot(store, "NORTH")
    categories = {code: insert_category(store, code) for code in ("POWER", "TOOL", "EMPTYCAT")}
    for code, blocked in CUSTOMERS.items():
        insert_customer(store, code, blocked=blocked)
    for code, (category, rate, deposit, status) in ASSETS.items():
        insert_asset(
            store,
            code,
            depot,
            categories[category],
            daily_rate_cents=rate,
            deposit_cents=deposit,
            status=status,
        )
    store.connection.commit()
    return store


def _days(seconds: int) -> int:
    """Billable days: whole days plus the two-hour grace, minimum one."""
    return max(1, -((7200 - seconds) // 86400))


def _card_daily(rule: dict[str, Any] | None, standard: int) -> int:
    if rule is None:
        return standard
    if "percent" in rule:
        return standard - (standard * rule["percent"] + 50) // 100
    return int(rule["daily_rate_cents"])


def _model(
    customer: str, codes: list[str], start: datetime, seconds: int, card: dict[str, Any]
) -> dict[str, Any]:
    days = _days(seconds)
    customer_rule = card.get("customers", {}).get(customer)
    lines = []
    for code in sorted(codes):
        category, rate, _deposit, _status = ASSETS[code]
        rule, scope = customer_rule, "customer"
        if rule is None:
            rule, scope = card.get("categories", {}).get(category), "category"
        if rule is None:
            scope = "standard"
        daily = _card_daily(rule, rate)
        lines.append(
            {
                "asset_code": code,
                "category_code": category,
                "standard_daily_rate_cents": rate,
                "card_daily_rate_cents": daily,
                "applied_scope": scope,
                "kind": None
                if rule is None
                else ("percent" if "percent" in rule else "fixed_daily"),
                "percent": None if rule is None else rule.get("percent"),
                "standard_cents": days * rate,
                "card_cents": days * daily,
                "saving_cents": days * (rate - daily),
            }
        )
    standard = sum(line["standard_cents"] for line in lines)
    card_total = sum(line["card_cents"] for line in lines)
    deposit = sum(ASSETS[code][2] for code in codes)
    end = start + timedelta(seconds=seconds)
    return {
        "customer_code": customer,
        "customer_blocked": bool(CUSTOMERS[customer]),
        "starts_at": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ends_at": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "days": days,
        "lines": lines,
        "standard_rental_cents": standard,
        "card_rental_cents": card_total,
        "saving_cents": standard - card_total,
        "deposit_cents": deposit,
        "standard_upfront_cents": standard + deposit,
        "card_upfront_cents": card_total + deposit,
    }


def _random_rule(rng: random.Random) -> dict[str, Any]:
    if rng.random() < 0.5:
        return {"percent": rng.randint(1, 90)}
    return {"daily_rate_cents": rng.choice([0, 1, 999, 3000, 20000, rng.randint(0, 25000)])}


def test_seeded_preview_walk(world: Store) -> None:
    rng = random.Random(20260202)
    counters = dict.fromkeys(
        (
            "customer",
            "category",
            "standard",
            "percent",
            "fixed",
            "negative",
            "blocked",
            "maintenance",
        ),
        0,
    )
    audit_before = audit_count(world)
    for _ in range(240):
        customer = rng.choice(list(CUSTOMERS))
        card: dict[str, Any] = {"customers": {}, "categories": {}}
        for code in [*CUSTOMERS, "GHOST"]:
            if rng.random() < 0.35:
                card["customers"][code] = _random_rule(rng)
        for code in ("POWER", "TOOL", "EMPTYCAT", "NOWHERE"):
            if rng.random() < 0.4:
                card["categories"][code] = _random_rule(rng)
        codes = rng.sample(PRICEABLE, rng.randint(1, len(PRICEABLE)))
        seconds = rng.choice(
            [1, 7200, 86399, 86400, 93600, 93601, 172800, 180000, 180001, rng.randint(1, 900000)]
        )
        start = at(hours=rng.choice([0, 5, 47]))
        untouched = copy.deepcopy(card)
        result = rate_cards.price_preview(
            world,
            f" {customer} " if rng.random() < 0.2 else customer,
            [f" {code} " if rng.random() < 0.2 else code for code in codes],
            start,
            start + timedelta(seconds=seconds),
            card,
        )
        assert result == _model(customer, codes, start, seconds, card)
        assert card == untouched  # the caller's card is never mutated
        for line in result["lines"]:
            counters[line["applied_scope"]] += 1
            if line["kind"] == "percent":
                counters["percent"] += 1
            elif line["kind"] == "fixed_daily":
                counters["fixed"] += 1
            counters["negative"] += line["saving_cents"] < 0
            counters["maintenance"] += line["asset_code"] == "PUMP-1"
        counters["blocked"] += result["customer_blocked"]
    assert all(count >= 5 for count in counters.values()), counters
    assert audit_count(world) == audit_before  # previews write nothing


def test_validate_normalisation_model() -> None:
    rng = random.Random(7)
    for _ in range(120):
        card: dict[str, Any] = {}
        expected: dict[str, dict[str, Any]] = {"customers": {}, "categories": {}}
        for scope, pool in (
            ("customers", ["ALPHA", "BETA", "GHOST-9"]),
            ("categories", ["POWER", "TOOL", "EMPTYCAT"]),
        ):
            if rng.random() < 0.15:
                card[scope] = None  # an absent scope may be spelled None
                continue
            rules = {}
            for code in rng.sample(pool, rng.randint(0, len(pool))):
                rule = _random_rule(rng)
                # The unchosen option may be present as an explicit None.
                if rng.random() < 0.3:
                    rule = {**rule, "daily_rate_cents" if "percent" in rule else "percent": None}
                rules[f" {code} " if rng.random() < 0.3 else code] = rule
                expected[scope][code] = {
                    "kind": "percent"
                    if "percent" in rule and rule["percent"] is not None
                    else "fixed_daily",
                    "percent": rule.get("percent"),
                    "daily_rate_cents": rule.get("daily_rate_cents"),
                }
            card[scope] = rules
        untouched = copy.deepcopy(card)
        normalised = rate_cards.validate_rate_card(card)
        assert normalised == {
            scope: {code: expected[scope][code] for code in sorted(expected[scope])}
            for scope in ("customers", "categories")
        }
        assert list(normalised["customers"]) == sorted(expected["customers"])
        assert card == untouched
    # Exact boundaries are admitted; unknown codes are a standing list.
    card = {
        "customers": {"NOPE": {"percent": 1}, "ALPHA": {"percent": 90}},
        "categories": {"POWER": {"daily_rate_cents": 0}, "TOOL": {"daily_rate_cents": 10**14}},
    }
    assert rate_cards.validate_rate_card(card)["categories"]["TOOL"] == {
        "kind": "fixed_daily",
        "percent": None,
        "daily_rate_cents": 10**14,
    }


def _refused(code: str, call: Any) -> KitwardError:
    with pytest.raises(KitwardError) as caught:
        call()
    assert caught.value.code == code
    return caught.value


def test_validation_precedence_and_boundaries(world: Store) -> None:
    good: dict[str, Any] = {"customers": {"ALPHA": {"percent": 10}}}

    def preview(**overrides: Any) -> Any:
        args: dict[str, Any] = {
            "customer": "ALPHA",
            "assets": ["GEN-1"],
            "start": at(),
            "end": at(days=1),
            "card": good,
        }
        args.update(overrides)
        return rate_cards.price_preview(
            world, args["customer"], args["assets"], args["start"], args["end"], args["card"]
        )

    # The card is judged before the customer, window and selection.
    _refused("unknown_field", lambda: preview(card={"depots": {}}, customer="bad code!"))
    _refused(
        "bad_rate_card",
        lambda: preview(card={"customers": {"ALPHA": {}}}, start=at(days=1), end=at()),
    )
    # Unknown scope before any rule; customers before categories.
    _refused(
        "unknown_field",
        lambda: rate_cards.validate_rate_card({"customers": {"ALPHA": {}}, "depots": {}}),
    )
    # fmt: off
    both = {"customers": {"ALPHA": {"percent": 0}},
            "categories": {"POWER": {"daily_rate_cents": -1}}}
    _refused("bad_int", lambda: rate_cards.validate_rate_card(both))
    # Inside a rule: code, then unknown fields, then exactly-one, then value.
    _refused("bad_code", lambda: rate_cards.validate_rate_card(
        {"customers": {"bad code!": {"note": 1}}}))
    _refused("unknown_field", lambda: rate_cards.validate_rate_card(
        {"customers": {"ALPHA": {"percent": 10, "daily_rate_cents": 1, "note": 1}}}))
    _refused("bad_rate_card", lambda: rate_cards.validate_rate_card(
        {"customers": {"ALPHA": {"percent": None, "daily_rate_cents": None}}}))
    _refused("bad_rate_card", lambda: rate_cards.validate_rate_card(
        {"categories": {"POWER": {"percent": 5}, " POWER ": {"percent": 6}}}))
    # fmt: on
    for rule, code in [
        ({"percent": 91}, "bad_int"),
        ({"percent": True}, "bad_int"),
        ({"percent": 10.0}, "bad_int"),
        ({"percent": "10"}, "bad_int"),
        ({"daily_rate_cents": -1}, "bad_money"),
        ({"daily_rate_cents": 1.5}, "bad_money"),
        ({"daily_rate_cents": 10**14 + 1}, "bad_money"),
    ]:
        _refused(
            code, lambda rule=rule: rate_cards.validate_rate_card({"customers": {"ALPHA": rule}})
        )
    # Absurd magnitudes refuse typed without rendering the value.
    for rule in (
        {"percent": 10**5000},
        {"daily_rate_cents": -(10**5000)},
        {"daily_rate_cents": 10**5000},
    ):
        error = _refused(
            "bad_int" if "percent" in rule else "bad_money",
            lambda rule=rule: rate_cards.validate_rate_card({"customers": {"ALPHA": rule}}),
        )
        assert len(str(error)) < 300
    # Mixed-type keys refuse typed; huge values are described, not echoed.
    # fmt: off
    for card, code in [({1: {}, "x": {}}, "unknown_field"),
                       ({"customers": {"ALPHA": {1: 2, "note": 3}}}, "unknown_field"),
                       ({"customers": {"ALPHA": "x" * 5000}}, "bad_rate_card"),
                       ({"customers": {"ALPHA": {"daily_rate_cents": "x" * 5000}}}, "bad_money")]:
    # fmt: on
        error = _refused(code, lambda card=card: rate_cards.validate_rate_card(card))
        assert len(str(error)) < 300
    # Customer code, then window, then selection shape, then existence.
    _refused("blank", lambda: preview(customer="  ", start=at(days=1), end=at()))
    _refused("bad_time", lambda: preview(start=datetime(2026, 2, 2, 9), assets=[]))
    _refused(
        "bad_time",
        lambda: preview(start=datetime(2026, 2, 2, 9, tzinfo=OffsetlessTz()), end=at(days=1)),
    )
    for bad_tz in (BrokenTz(), WideTz()):
        start = datetime(2026, 2, 2, 9, tzinfo=bad_tz)
        _refused("bad_time", lambda start=start: preview(start=start, end=at(days=1)))
    _refused("bad_time", lambda: preview(end=at(days=1) + timedelta(microseconds=1)))
    _refused("bad_window", lambda: preview(start=at(), end=at()))
    _refused("bad_window", lambda: preview(start=at(days=1), end=at()))
    _refused("bad_code", lambda: preview(assets="GEN-1"))
    _refused("bad_code", lambda: preview(assets=b"GEN-1"))
    _refused("bad_code", lambda: preview(assets=(code for code in ["GEN-1"])))
    _refused("empty_selection", lambda: preview(assets=[]))
    _refused("selection_too_large", lambda: preview(assets=["GEN-1"] * 1001))
    _refused("bad_code", lambda: preview(assets=["GEN-1", "bad code!"]))
    _refused("not_found", lambda: preview(customer="NOPE", assets=["NOPE-1"]))
    _refused("not_found", lambda: preview(assets=["NOPE-1", "GEN-1", "GEN-1"]))
    _refused("duplicate_asset", lambda: preview(assets=["GEN-1", " GEN-1 "]))
    _refused("asset_unavailable", lambda: preview(assets=["OLD-1", "OLD-1"]))
    _refused("asset_unavailable", lambda: preview(assets=["GONE-1"]))
    # A tuple selection is a sequence and prices normally.
    assert preview(assets=("GEN-1",))["card_rental_cents"] == 9000


def test_rounding_grace_and_overflow_exact(world: Store) -> None:
    # Percent rounds half away from zero per day, even on tiny rates.
    # fmt: off
    cases = [("HOIST-1", 10, 4), ("HOIST-1", 90, 0), ("PUMP-1", 90, 0),
             ("GEN-2", 5, 997), ("GEN-2", 15, 892), ("SAW-1", 33, 1675)]
    # fmt: on
    for code, percent, daily in cases:
        result = rate_cards.price_preview(
            world,
            "ALPHA",
            [code],
            at(),
            at(days=2),
            {"categories": {ASSETS[code][0]: {"percent": percent}}},
        )
        assert result["lines"][0]["card_daily_rate_cents"] == daily, (code, percent)
        assert result["card_rental_cents"] == 2 * daily
    # Grace boundaries: 26h bills one day, one second more bills two.
    # fmt: off
    for seconds, days in [(1, 1), (7200, 1), (86400, 1), (93600, 1), (93601, 2),
                          (180000, 2), (180001, 3), (900000, 11)]:
    # fmt: on
        result = rate_cards.price_preview(world, "ALPHA", ["GEN-1"], at(), at(seconds=seconds), {})
        assert result["days"] == days, seconds
        assert result["standard_rental_cents"] == days * 10000
    # An offset spelling of the same window prices identically.
    plus_two = timezone(timedelta(hours=2))
    shifted = rate_cards.price_preview(
        world,
        "ALPHA",
        ["GEN-1"],
        at().astimezone(plus_two),
        at(days=1).astimezone(plus_two),
        {"customers": {"ALPHA": {"percent": 10}}},
    )
    assert (shifted["starts_at"], shifted["card_rental_cents"]) == ("2026-02-02T09:00:00Z", 9000)
    # Totals past the storable cap refuse typed, card side and standard side.
    _refused(
        "bad_money",
        lambda: rate_cards.price_preview(
            world,
            "ALPHA",
            ["GEN-1"],
            at(),
            at(days=2),
            {"customers": {"ALPHA": {"daily_rate_cents": 10**14}}},
        ),
    )
    world.connection.execute(
        "UPDATE assets SET daily_rate_cents = ? WHERE code = 'GEN-1'", (10**14,)
    )
    world.connection.commit()
    _refused(
        "bad_money",
        lambda: rate_cards.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=2), {}),
    )


def test_current_register_attribution(world: Store) -> None:
    card = {"categories": {"POWER": {"percent": 50}, "TOOL": {"daily_rate_cents": 100}}}
    before = rate_cards.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=1), card)
    assert before["lines"][0]["card_daily_rate_cents"] == 5000
    # Recategorising, repricing and re-depositing move the next preview.
    world.connection.execute(
        "UPDATE assets SET category_id = (SELECT id FROM categories WHERE code = 'TOOL'),"
        " daily_rate_cents = 4000, deposit_cents = 123 WHERE code = 'GEN-1'"
    )
    world.connection.execute("UPDATE customers SET blocked = 1 WHERE code = 'ALPHA'")
    world.connection.commit()
    after = rate_cards.price_preview(world, "ALPHA", ["GEN-1"], at(), at(days=1), card)
    assert after["customer_blocked"] is True
    assert (
        after["lines"][0]["category_code"],
        after["lines"][0]["card_daily_rate_cents"],
        after["deposit_cents"],
    ) == ("TOOL", 100, 123)
    # Renaming a category code orphans its rule (ignored, standard price);
    # renaming the customer moves which customer rule applies.
    world.connection.execute("UPDATE categories SET code = 'TOOLS' WHERE code = 'TOOL'")
    world.connection.execute("UPDATE customers SET code = 'ALPHA-2' WHERE code = 'ALPHA'")
    world.connection.commit()
    renamed = rate_cards.price_preview(
        world,
        "ALPHA-2",
        ["GEN-1"],
        at(),
        at(days=1),
        {**card, "customers": {"ALPHA": {"percent": 90}, "ALPHA-2": {"percent": 10}}},
    )
    # fmt: off
    assert (renamed["lines"][0]["applied_scope"],
            renamed["lines"][0]["card_daily_rate_cents"]) == ("customer", 3600)
    orphaned = rate_cards.price_preview(world, "ALPHA-2", ["GEN-1"], at(), at(days=1), card)
    assert (orphaned["lines"][0]["applied_scope"],
            orphaned["card_rental_cents"]) == ("standard", 4000)
    # fmt: on
    # Maintenance prices; retiring the asset then refuses the preview.
    assert rate_cards.price_preview(world, "BETA", ["PUMP-1"], at(), at(days=1), {})["days"] == 1
    world.connection.execute("UPDATE assets SET status = 'retired' WHERE code = 'PUMP-1'")
    world.connection.commit()
    _refused(
        "asset_unavailable",
        lambda: rate_cards.price_preview(world, "BETA", ["PUMP-1"], at(), at(days=1), {}),
    )


def test_cli_rate_card_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "cli.db")
    seed_cli(db, capsys)
    card = {
        "customers": {"CUST-1": {"percent": 10}},
        "categories": {"TOOLS": {"daily_rate_cents": 1000}},
    }
    card_file = write_json_file(tmp_path / "card.json", card)
    assert cli_ok(db, capsys, "rate-card", "validate", "--card-file", card_file) == {
        "customers": {"CUST-1": {"kind": "percent", "percent": 10, "daily_rate_cents": None}},
        "categories": {"TOOLS": {"kind": "fixed_daily", "percent": None, "daily_rate_cents": 1000}},
    }
    # fmt: off
    preview = cli_ok(db, capsys, "rate-card", "preview", "--customer", "CUST-1",
                     "--assets", "DRILL-1", "--from", "2026-02-02T09:00:00Z",
                     "--to", "2026-02-04T09:00:00Z", "--card-file", card_file)
    # fmt: on
    # The customer percent beats the category fixed rate, no stacking.
    # fmt: off
    assert (preview["days"], preview["lines"][0]["applied_scope"],
            preview["lines"][0]["card_daily_rate_cents"]) == (2, "customer", 2250)
    assert (preview["standard_rental_cents"], preview["card_rental_cents"],
            preview["saving_cents"], preview["deposit_cents"]) == (5000, 4500, 500, 10000)
    # fmt: on
    assert (preview["standard_upfront_cents"], preview["card_upfront_cents"]) == (15000, 14500)

    def refused(*args: str) -> tuple[int, Any]:
        return run_cli_json(db, capsys, "rate-card", *args)

    # fmt: off
    window = ("--from", "2026-02-02T09:00:00Z", "--to", "2026-02-04T09:00:00Z",
              "--card-file", card_file)
    # fmt: on
    status, document = refused("preview", "--customer", "NOPE", "--assets", "DRILL-1", *window)
    assert status == 1 and document["error"] == "not_found"
    status, document = refused(
        "preview", "--customer", "CUST-1", "--assets", "DRILL-1", "DRILL-1", *window
    )
    assert status == 2 and document["error"] == "duplicate_asset"
    bad_file = write_json_file(tmp_path / "bad.json", {"customers": {"CUST-1": {"percent": 0}}})
    status, document = refused("validate", "--card-file", bad_file)
    assert status == 2 and document["error"] == "bad_int"
    list_file = write_json_file(tmp_path / "list.json", [1, 2])
    status, document = refused("validate", "--card-file", list_file)
    assert status == 2 and document["error"] == "bad_file"
    status, document = refused("validate", "--card-file", str(tmp_path / "missing.json"))
    assert status == 2 and document["error"] == "bad_file"
