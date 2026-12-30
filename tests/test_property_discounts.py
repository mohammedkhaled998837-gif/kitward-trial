"""Property laws for discounts: codes, caps, stacking, pricing rules."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    cli_ok,
    insert_customer,
    run_cli_json,
    seed_cli,
    write_json_file,
)
from kitward import discount_codes, pricing
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.pricing import PricingRule
from kitward.store import Store

UTC = timezone.utc
NOW = datetime(2026, 2, 15, 9, 0, tzinfo=UTC)
MAX_CENTS = 10**14


def percent_of(cents: int, percent: int) -> int:
    """Half away from zero, from first principles (amounts are positive)."""
    value = Fraction(cents * percent, 100)
    whole = value.numerator // value.denominator
    return whole + (1 if value - whole >= Fraction(1, 2) else 0)


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_seeded_preview_matches_the_first_principles_model() -> None:
    rng = random.Random(20260215)
    counters = {"percent": 0, "fixed": 0, "capped": 0, "half": 0}
    refusals = {"discount_not_started": 0, "discount_expired": 0, "discount_min_spend": 0}
    for case in range(420):
        kind = rng.choice(["percent", "fixed"])
        definition: dict[str, Any] = {}
        if kind == "percent":
            definition["percent"] = rng.randint(1, 90)
        else:
            definition["fixed_cents"] = rng.choice([1, 99, 2500, rng.randint(1, 200_000)])
        min_spend = rng.choice([0, 0, 1, 5000, rng.randint(0, 50_000)])
        if min_spend:
            definition["min_spend_cents"] = min_spend
        valid_from = expires_at = None
        if rng.random() < 0.6:
            valid_from = NOW + timedelta(days=rng.randint(-40, 5))
            definition["valid_from"] = stamp(valid_from)
        if rng.random() < 0.6:
            base = valid_from or NOW - timedelta(days=40)
            expires_at = base + timedelta(days=rng.randint(1, 60))
            definition["expires_at"] = stamp(expires_at)
        if rng.random() < 0.4:
            definition["max_uses"] = rng.randint(1, 5)
        quoted = rng.choice([1, 50, 1050, 4999, 5000, rng.randint(1, 120_000)])
        moment = NOW + timedelta(days=rng.randint(-45, 45), seconds=rng.choice([0, 1, 86399]))
        codes = {f"code{case}": definition, "OTHER": {"percent": 5}}
        expected_error = None
        if valid_from is not None and moment < valid_from:
            expected_error = "discount_not_started"
        elif expires_at is not None and moment >= expires_at:
            expected_error = "discount_expired"
        elif quoted < min_spend:
            expected_error = "discount_min_spend"
        if expected_error is not None:
            refusals[expected_error] += 1
            with pytest.raises(StateError) as caught:
                discount_codes.preview_discount(codes, f"CODE{case}", quoted, now=moment)
            assert caught.value.code == expected_error
            assert caught.value.exit_status == 1
            continue
        if kind == "percent":
            discount = percent_of(quoted, definition["percent"])
            if (quoted * definition["percent"]) % 100 == 50:
                counters["half"] += 1
        else:
            discount = min(definition["fixed_cents"], quoted)
            counters["capped"] += discount == quoted < definition["fixed_cents"]
        counters[kind] += 1
        result = discount_codes.preview_discount(codes, f" code{case} ", quoted, now=moment)
        assert result == {
            "code": f"CODE{case}",
            "kind": kind,
            "percent": definition.get("percent"),
            "fixed_cents": definition.get("fixed_cents"),
            "quoted_cents": quoted,
            "discount_cents": discount,
            "total_cents": quoted - discount,
            "min_spend_cents": min_spend,
            "valid_from": stamp(valid_from) if valid_from else None,
            "expires_at": stamp(expires_at) if expires_at else None,
            "evaluated_at": stamp(moment),
        }
        assert 0 <= result["total_cents"] <= quoted
    assert counters["percent"] > 80 and counters["fixed"] > 80
    assert counters["capped"] > 0 and counters["half"] > 0
    assert all(count > 0 for count in refusals.values())


def test_discount_monotonicity_and_sequential_stacking() -> None:
    rng = random.Random(77)
    for _ in range(160):
        quoted = rng.randint(1, 500_000)
        percents = sorted(rng.sample(range(1, 91), 6))
        totals = [
            discount_codes.preview_discount({"P": {"percent": p}}, "P", quoted, now=NOW)[
                "total_cents"
            ]
            for p in percents
        ]
        assert totals == sorted(totals, reverse=True)
        fixed = sorted(rng.sample(range(1, 600_000), 6))
        totals = [
            discount_codes.preview_discount({"F": {"fixed_cents": f}}, "F", quoted, now=NOW)[
                "total_cents"
            ]
            for f in fixed
        ]
        assert totals == sorted(totals, reverse=True)
        assert totals[-1] == max(0, quoted - fixed[-1])
        # Stacking is sequential: two percents never add up to their sum.
        first, second = rng.randint(1, 90), rng.randint(1, 90)
        codes = {"A": {"percent": first}, "B": {"percent": second}}
        step = discount_codes.preview_discount(codes, "A", quoted, now=NOW)
        stacked = (
            discount_codes.preview_discount(codes, "B", step["total_cents"], now=NOW)["total_cents"]
            if step["total_cents"]
            else 0
        )
        modelled = quoted - percent_of(quoted, first)
        modelled -= percent_of(modelled, second)
        assert stacked == modelled
        if first + second <= 90 and quoted > 1000:
            additive = quoted - percent_of(quoted, first + second)
            assert stacked >= additive


def test_seeded_apply_walk_matches_the_usage_model(store: Store, actor: str) -> None:
    rng = random.Random(4242)
    customers = [f"CUST-{index}" for index in range(1, 7)]
    for customer in customers:
        insert_customer(store, customer)
    codes: dict[str, dict[str, Any]] = {
        "PCT10": {"percent": 10, "max_uses": 9},
        "FLAT": {"fixed_cents": 777, "min_spend_cents": 1000},
        "ONCE": {"percent": 50, "max_uses": 1},
        "FEB": {
            "percent": 20,
            "valid_from": "2026-02-01T00:00:00Z",
            "expires_at": "2026-03-01T00:00:00Z",
            "max_uses": 4,
        },
    }
    uses = dict.fromkeys(codes, 0)
    recorded: list[tuple[str, str, int, int, int]] = []
    outcomes = {"applied": 0, "discount_exhausted": 0, "state": 0, "not_found": 0}
    for _ in range(220):
        code = rng.choice([*codes, "NOPE"])
        customer = rng.choice([*customers, "GHOST"])
        quoted = rng.choice([500, 999, 1000, 1050, rng.randint(1, 80_000)])
        moment = NOW + timedelta(days=rng.choice([-30, -14, 0, 13, 14, 30]))
        definition = codes.get(code)
        error: tuple[type[Exception], str] | None = None
        if definition is None:
            error = (NotFoundError, "discount_not_found")
        elif code == "FEB" and moment < datetime(2026, 2, 1, tzinfo=UTC):
            error = (StateError, "discount_not_started")
        elif code == "FEB" and moment >= datetime(2026, 3, 1, tzinfo=UTC):
            error = (StateError, "discount_expired")
        elif quoted < definition.get("min_spend_cents", 0):
            error = (StateError, "discount_min_spend")
        elif customer == "GHOST":
            error = (NotFoundError, "not_found")
        elif definition.get("max_uses") is not None and uses[code] >= definition["max_uses"]:
            error = (ConflictError, "discount_exhausted")
        before = len(discount_codes.list_usage(store, limit=1000))
        if error is not None:
            with pytest.raises(error[0]) as caught:
                discount_codes.apply_discount(
                    store, actor, customer, codes, code, quoted, now=moment
                )
            assert caught.value.code == error[1]  # type: ignore[attr-defined]
            key = (
                error[1]
                if error[1] == "discount_exhausted"
                else ("state" if error[0] is StateError else "not_found")
            )
            outcomes[key] += 1
            assert len(discount_codes.list_usage(store, limit=1000)) == before
            continue
        assert definition is not None
        discount = (
            percent_of(quoted, definition["percent"])
            if "percent" in definition
            else min(definition["fixed_cents"], quoted)
        )
        result = discount_codes.apply_discount(
            store, actor, customer, codes, code.lower(), quoted, now=moment
        )
        uses[code] += 1
        outcomes["applied"] += 1
        recorded.append((code, customer, quoted, discount, quoted - discount))
        assert result["discount_cents"] == discount
        assert result["total_cents"] == quoted - discount
        assert result["uses"] == uses[code]
        cap = definition.get("max_uses")
        assert result["remaining_uses"] == (None if cap is None else cap - uses[code])
    assert all(count > 0 for count in outcomes.values())
    usage = discount_codes.list_usage(store, limit=1000)
    assert [
        (
            row["code"],
            row["customer_code"],
            row["quoted_cents"],
            row["discount_cents"],
            row["total_cents"],
        )
        for row in usage
    ] == recorded
    assert [row["id"] for row in usage] == sorted(row["id"] for row in usage)
    for code in codes:
        filtered = discount_codes.list_usage(store, code=code.lower(), limit=1000)
        assert [row["code"] for row in filtered] == [code] * uses[code]
    for customer in customers:
        filtered = discount_codes.list_usage(store, customer_code=customer, limit=1000)
        assert [row["customer_code"] for row in filtered] == [
            row[1] for row in recorded if row[1] == customer
        ]
    assert discount_codes.list_usage(store, limit=3) == usage[:3]


def test_validation_precedence_is_pinned(store: Store, actor: str) -> None:
    insert_customer(store, "CUST-1")
    cases: list[tuple[Any, str]] = [
        # Registry shape, then code text, then duplicate, then definition.
        ([("A", {"percent": 10})], "bad_discount_code"),
        ({"!!": {"bogus": 1}}, "bad_code"),
        ({"a": {"percent": 10}, "A": {"bogus": 1}}, "bad_discount_code"),
        # Inside a definition: unknown field, kind, amount, bounds, cap.
        ({"A": {"bogus": 1}}, "unknown_field"),
        ({"A": {1: "x", "bogus": 1, "percent": 10}}, "unknown_field"),
        ({"A": {"fixed_cents": -(10**5000)}}, "bad_money"),
        ({"A": {"percent": 0, "fixed_cents": 5, "bogus": 1}}, "unknown_field"),
        ({"A": {"percent": 0, "fixed_cents": 5}}, "bad_discount_code"),
        ({"A": {"percent": 0, "min_spend_cents": -1}}, "bad_int"),
        ({"A": {"fixed_cents": 0, "min_spend_cents": -1}}, "bad_money"),
        ({"A": {"percent": 10, "min_spend_cents": -1, "max_uses": 0}}, "bad_money"),
        ({"A": {"percent": 10, "valid_from": "soon", "max_uses": 0}}, "bad_time"),
        (
            {
                "A": {
                    "percent": 10,
                    "valid_from": "2026-03-01T00:00:00Z",
                    "expires_at": "2026-03-01T00:00:00Z",
                    "max_uses": 0,
                }
            },
            "bad_window",
        ),
        ({"A": {"percent": 10, "max_uses": 0}}, "bad_int"),
        ({"A": {"percent": None, "fixed_cents": None}}, "bad_discount_code"),
        ({"A": {"percent": None, "fixed_cents": 500}}, None),
    ]
    for codes, code in cases:
        if code is None:
            assert discount_codes.validate_codes(codes)["A"]["kind"] == "fixed"
            continue
        with pytest.raises(ValidationError) as caught:
            discount_codes.validate_codes(codes)
        assert caught.value.code == code, codes
    codes = {"FEB": {"percent": 10, "min_spend_cents": 5000, "valid_from": "2026-02-01T00:00:00Z"}}
    # Preview: registry, lookup, quoted, moment, window, min spend.
    preview_cases = [
        ({"A": {"bogus": 1}}, "!!", 0, None, "unknown_field"),
        (codes, "NOPE", 0, None, "discount_not_found"),
        (codes, "FEB", 0, datetime(2026, 2, 15), "bad_money"),
        (codes, "FEB", 100, datetime(2026, 2, 15), "bad_time"),
        (codes, "FEB", 100, datetime(2026, 1, 15, tzinfo=UTC), "discount_not_started"),
        (codes, "FEB", 100, NOW, "discount_min_spend"),
    ]
    for registry, code_text, quoted, moment, code in preview_cases:
        with pytest.raises(Exception) as caught:
            discount_codes.preview_discount(registry, code_text, quoted, now=moment)
        assert caught.value.code == code  # type: ignore[attr-defined]
    # Apply: actor, lookup/quote/moment, customer, cap; failures record nothing.
    capped = {"ONCE": {"percent": 10, "max_uses": 1}}
    discount_codes.apply_discount(store, actor, "CUST-1", capped, "ONCE", 1000, now=NOW)
    apply_cases = [
        ("  ", capped, "ONCE", "!!", "blank"),
        (actor, capped, "NOPE", "!!", "discount_not_found"),
        (actor, capped, "ONCE", "!!", "bad_code"),
        (actor, capped, "ONCE", "GHOST", "not_found"),
        (actor, capped, "ONCE", "CUST-1", "discount_exhausted"),
    ]
    for who, registry, code_text, customer, code in apply_cases:
        with pytest.raises(Exception) as caught:
            discount_codes.apply_discount(store, who, customer, registry, code_text, 1000, now=NOW)
        assert caught.value.code == code  # type: ignore[attr-defined]
    assert len(discount_codes.list_usage(store)) == 1


def test_boundaries_offsets_and_fractional_evaluation() -> None:
    codes = {
        "ONE": {"percent": 1},
        "NINETY": {"percent": 90},
        "MAX": {"fixed_cents": MAX_CENTS, "min_spend_cents": MAX_CENTS},
        "OFFSET": {
            "percent": 10,
            "valid_from": "2026-02-01T02:00:00+02:00",
            "expires_at": datetime(2026, 3, 1, 2, 0, tzinfo=timezone(timedelta(hours=2))),
        },
    }
    assert discount_codes.preview_discount(codes, "ONE", 50, now=NOW)["discount_cents"] == 1
    assert discount_codes.preview_discount(codes, "NINETY", 1050, now=NOW)["total_cents"] == 105
    priced = discount_codes.preview_discount(codes, "MAX", MAX_CENTS, now=NOW)
    assert (priced["discount_cents"], priced["total_cents"]) == (MAX_CENTS, 0)
    for quoted in (MAX_CENTS + 1, 10**5000, -(10**5000)):
        with pytest.raises(ValidationError) as caught:
            discount_codes.preview_discount(codes, "ONE", quoted, now=NOW)
        assert caught.value.code == "bad_money"
        assert len(str(caught.value)) < 200
    # Bounds normalise to UTC; half-open edges judge the truncated second.
    start = datetime(2026, 2, 1, tzinfo=UTC)
    priced = discount_codes.preview_discount(codes, "OFFSET", 1000, now=start)
    assert priced["valid_from"] == "2026-02-01T00:00:00Z"
    last = datetime(2026, 2, 28, 23, 59, 59, 999999, tzinfo=UTC)
    assert discount_codes.preview_discount(codes, "OFFSET", 1000, now=last)["total_cents"] == 900
    early = datetime(2026, 1, 31, 23, 59, 59, 999999, tzinfo=UTC)
    with pytest.raises(StateError) as caught:
        discount_codes.preview_discount(codes, "OFFSET", 1000, now=early)
    assert caught.value.code == "discount_not_started"
    # Offset-less/broken/wide tzinfo refuse typed, never read as local time.
    for zone in (OffsetlessTz(), BrokenTz(), WideTz()):
        moment = datetime(2026, 2, 15, tzinfo=zone)
        with pytest.raises(ValidationError) as caught:
            discount_codes.preview_discount(codes, "ONE", 1000, now=moment)
        assert caught.value.code == "bad_time"
        with pytest.raises(ValidationError) as caught:
            discount_codes.validate_codes({"A": {"percent": 10, "expires_at": moment}})
        assert caught.value.code == "bad_time"
    # Code text: stripped, case-insensitive, 64 characters admitted.
    long_code = "A" * 64
    registry = {long_code.lower(): {"percent": 10, "max_uses": 10**30}}
    normalised = discount_codes.validate_codes(registry)
    assert normalised[long_code]["max_uses"] == 10**30
    with pytest.raises(ValidationError) as caught:
        discount_codes.validate_codes({"A" * 65: {"percent": 10}})
    assert caught.value.code == "too_long"


def test_marker_listing_prefixes_and_corrupt_rows(store: Store, actor: str) -> None:
    for customer in ("CUST-1", "CUST-10"):
        insert_customer(store, customer)
    codes = {"SAVE": {"percent": 10}, "SAVE10": {"percent": 20}}
    discount_codes.apply_discount(store, actor, "CUST-10", codes, "SAVE10", 1000, now=NOW)
    discount_codes.apply_discount(store, actor, "CUST-1", codes, "SAVE", 1000, now=NOW)
    with store.transaction() as conn:
        for detail in (
            "garbage",
            "code SAVE customer CUST-1 quoted_cents x",
            "code SAVE customer CUST-1 quoted_cents 5 discount_cents 1 total_cents 4 extra",
        ):
            conn.execute(
                "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
                "VALUES (?, ?, 'customer', 1, ?, '2026-02-01T00:00:00Z')",
                (actor, discount_codes.DISCOUNT_ACTION, detail),
            )
    # Prefix filters respect the separating space (SAVE vs SAVE10);
    # corrupt rows surface raw with None amounts.
    by_save = discount_codes.list_usage(store, code="save", limit=1000)
    assert [row["code"] for row in by_save] == ["SAVE", None, None]
    assert by_save[1]["detail"] == "code SAVE customer CUST-1 quoted_cents x"
    assert by_save[1]["quoted_cents"] is None
    by_customer = discount_codes.list_usage(store, customer_code="CUST-1", limit=1000)
    assert [row["customer_code"] for row in by_customer] == ["CUST-1", None, None]
    everything = discount_codes.list_usage(store, limit=1000)
    assert len(everything) == 5
    assert everything[2]["code"] is None and everything[2]["detail"] == "garbage"
    assert discount_codes.list_usage(store, code="SAVE", customer_code="CUST-10") == []
    for bad_limit in (0, 1001, True, 10**5000):
        with pytest.raises(ValidationError) as caught:
            discount_codes.list_usage(store, limit=bad_limit)
        assert caught.value.code == "bad_int"
        assert len(str(caught.value)) < 200


def test_seeded_pricing_rule_discounts_match_the_model() -> None:
    rng = random.Random(20260206)
    monday = datetime(2026, 2, 9, 9, 0, tzinfo=UTC)
    counters = {"threshold": 0, "weekend": 0, "both": 0}
    for _ in range(320):
        starts = monday + timedelta(days=rng.randint(-10, 20), hours=rng.randint(0, 23))
        seconds = rng.choice([3600, 93600, 93601, rng.randint(1, 14 * 86400)])
        ends = starts + timedelta(seconds=seconds)
        rates = [
            rng.choice([0, 333, 1050, rng.randint(0, 30000)]) for _ in range(rng.randint(1, 4))
        ]
        deposits = [rng.randint(0, 90000) for _ in rates]
        rule = PricingRule(
            weekend_uplift_percent=rng.choice([0, 5, 25, 200]),
            long_rental_threshold_days=rng.choice([None, 2, 3, 7]),
            long_rental_discount_percent=rng.choice([0, 10, 50, 90]),
            customer_discount_percent=rng.choice([0, 5, 10, 90]),
        )
        days = max(1, (seconds - 7200 + 86399) // 86400)
        daily = sum(rates)
        base = days * daily
        weekend = sum(1 for index in range(days) if (starts + timedelta(days=index)).weekday() >= 5)
        uplift = weekend * percent_of(daily, rule.weekend_uplift_percent)
        subtotal = base + uplift
        threshold = rule.long_rental_threshold_days
        long_discount = (
            percent_of(subtotal, rule.long_rental_discount_percent)
            if threshold is not None and days >= threshold
            else 0
        )
        customer_discount = percent_of(subtotal - long_discount, rule.customer_discount_percent)
        result = pricing.quote_window(starts, ends, rates, deposits, rule=rule)
        expected = {
            "days": days,
            "base_cents": base,
            "weekend_uplift_cents": uplift,
            "discount_cents": long_discount + customer_discount,
            "rental_cents": subtotal - long_discount - customer_discount,
            "deposit_cents": sum(deposits),
        }
        if rule.weekend_uplift_percent:
            # pricing.py: a quote with an uplift names which days it
            # priced as weekend; an unnamed shop weekend is the named
            # Saturday/Sunday-in-UTC limit, never a silent assumption.
            expected["weekend_definition"] = (
                "Saturday and Sunday in UTC (named limit: name your shop "
                "weekend days and timezone, or the wrong days may be priced)"
            )
        assert result == expected
        assert result["rental_cents"] >= 0
        counters["threshold"] += long_discount > 0
        counters["weekend"] += uplift > 0
        counters["both"] += long_discount > 0 and customer_discount > 0
        # Raising either percent never raises the rental; deposit is fixed.
        for field in ("long_rental_discount_percent", "customer_discount_percent"):
            raised = PricingRule(
                weekend_uplift_percent=rule.weekend_uplift_percent,
                long_rental_threshold_days=rule.long_rental_threshold_days,
                long_rental_discount_percent=(
                    90
                    if field == "long_rental_discount_percent"
                    else rule.long_rental_discount_percent
                ),
                customer_discount_percent=(
                    90 if field == "customer_discount_percent" else rule.customer_discount_percent
                ),
            )
            again = pricing.quote_window(starts, ends, rates, deposits, rule=raised)
            assert again["rental_cents"] <= result["rental_cents"]
            assert again["deposit_cents"] == result["deposit_cents"]
    assert all(count > 20 for count in counters.values())


def test_cli_discount_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    registry = {
        "save10": {"percent": 10, "min_spend_cents": 5000, "max_uses": 1},
        "FLAT": {"fixed_cents": 2500},
    }
    codes = write_json_file(tmp_path / "codes.json", registry)
    at = ("--at", "2026-02-15T09:00:00Z")

    def run(action: str, *extra: str) -> Any:
        return cli_ok(db, capsys, "discount-code", action, *extra)

    def refused(action: str, *extra: str) -> tuple[int, Any]:
        return run_cli_json(db, capsys, "discount-code", action, *extra)

    validated = run("validate", "--codes-file", codes)
    assert sorted(validated) == ["FLAT", "SAVE10"]
    assert validated["SAVE10"]["kind"] == "percent"
    preview = run("preview", "SAVE10", "--codes-file", codes, "--quoted", "100.00", *at)
    assert (preview["discount_cents"], preview["total_cents"]) == (1000, 9000)
    assert run("usage") == []
    applied = run(
        "apply", "save10", "--customer", "CUST-1", "--codes-file", codes, "--quoted", "100.00", *at
    )
    assert applied["remaining_uses"] == 0
    status, document = refused(
        "apply", "SAVE10", "--customer", "CUST-1", "--codes-file", codes, "--quoted", "100.00", *at
    )
    assert status == 1 and document["error"] == "discount_exhausted"
    status, document = refused("preview", "SAVE10", "--codes-file", codes, "--quoted", "49.99", *at)
    assert status == 1 and document["error"] == "discount_min_spend"
    usage = run("usage", "--customer", "CUST-1")
    assert len(usage) == 1 and usage[0]["total_cents"] == 9000
