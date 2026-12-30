"""Customer rate cards: exact card-vs-standard previews, no table."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from conftest import at, insert_asset, insert_category, seed_fleet
from kitward import rate_cards
from kitward.errors import KitwardError
from kitward.store import Store


@pytest.fixture()
def fleet(store: Store) -> Store:
    seed_fleet(store)
    return store


def preview(
    store: Store,
    card: dict[str, Any],
    *,
    customer: str = "CUST-1",
    assets: list[str] | None = None,
    days: float = 3,
) -> dict[str, Any]:
    return rate_cards.price_preview(
        store,
        customer,
        assets if assets is not None else ["GEN-1", "DRILL-1"],
        at(),
        at(days=days),
        card,
    )


# -- exact pricing -----------------------------------------------------------


def test_customer_percent_preview_exact(fleet: Store) -> None:
    result = preview(fleet, {"customers": {"CUST-1": {"percent": 10}}})
    assert result["customer_code"] == "CUST-1"
    assert result["customer_blocked"] is False
    assert result["starts_at"] == "2026-02-02T09:00:00Z"
    assert result["ends_at"] == "2026-02-05T09:00:00Z"
    assert result["days"] == 3
    assert result["lines"] == [
        {
            "asset_code": "DRILL-1",
            "category_code": "POWER",
            "standard_daily_rate_cents": 4000,
            "card_daily_rate_cents": 3600,
            "applied_scope": "customer",
            "kind": "percent",
            "percent": 10,
            "standard_cents": 12000,
            "card_cents": 10800,
            "saving_cents": 1200,
        },
        {
            "asset_code": "GEN-1",
            "category_code": "POWER",
            "standard_daily_rate_cents": 10000,
            "card_daily_rate_cents": 9000,
            "applied_scope": "customer",
            "kind": "percent",
            "percent": 10,
            "standard_cents": 30000,
            "card_cents": 27000,
            "saving_cents": 3000,
        },
    ]
    assert result["standard_rental_cents"] == 42000
    assert result["card_rental_cents"] == 37800
    assert result["saving_cents"] == 4200
    # Deposits are held, not earned: the card never touches them.
    assert result["deposit_cents"] == 70000
    assert result["standard_upfront_cents"] == 112000
    assert result["card_upfront_cents"] == 107800


def test_category_fixed_daily_override_exact(fleet: Store) -> None:
    result = preview(
        fleet,
        {"categories": {"POWER": {"daily_rate_cents": 3000}}},
        assets=["GEN-1", "SAW-1"],
        days=2,
    )
    lines = {line["asset_code"]: line for line in result["lines"]}
    assert lines["GEN-1"]["card_daily_rate_cents"] == 3000
    assert lines["GEN-1"]["applied_scope"] == "category"
    assert lines["GEN-1"]["kind"] == "fixed_daily"
    assert lines["GEN-1"]["percent"] is None
    assert lines["GEN-1"]["saving_cents"] == 14000
    # A fixed override above an asset's standard rate prices above it,
    # and the saving says so with a negative number, not a clamp.
    assert lines["SAW-1"]["standard_cents"] == 5000
    assert lines["SAW-1"]["card_cents"] == 6000
    assert lines["SAW-1"]["saving_cents"] == -1000
    assert result["standard_rental_cents"] == 25000
    assert result["card_rental_cents"] == 12000
    assert result["saving_cents"] == 13000
    assert result["deposit_cents"] == 60000


def test_customer_rule_beats_category_rule_without_stacking(fleet: Store) -> None:
    card = {
        "customers": {"CUST-1": {"percent": 10}},
        "categories": {"POWER": {"daily_rate_cents": 3000}},
    }
    result = preview(fleet, card, assets=["GEN-1"], days=1)
    line = result["lines"][0]
    assert line["applied_scope"] == "customer"
    assert line["card_daily_rate_cents"] == 9000
    assert result["card_rental_cents"] == 9000


def test_category_rule_applies_to_customers_without_their_own(fleet: Store) -> None:
    card = {
        "customers": {"CUST-1": {"percent": 10}},
        "categories": {"POWER": {"percent": 25}},
    }
    result = preview(fleet, card, customer="CUST-2", assets=["GEN-1"], days=2)
    line = result["lines"][0]
    assert line["applied_scope"] == "category"
    assert line["card_daily_rate_cents"] == 7500
    assert result["standard_rental_cents"] == 20000
    assert result["card_rental_cents"] == 15000
    assert result["saving_cents"] == 5000


def test_empty_card_prices_at_standard(fleet: Store) -> None:
    result = preview(fleet, {}, assets=["GEN-2"], days=2)
    line = result["lines"][0]
    assert line["applied_scope"] == "standard"
    assert line["kind"] is None
    assert line["percent"] is None
    assert line["card_daily_rate_cents"] == 15000
    assert result["standard_rental_cents"] == result["card_rental_cents"] == 30000
    assert result["saving_cents"] == 0


def test_unused_rules_are_ignored(fleet: Store) -> None:
    # A standing price list legitimately names other customers and
    # categories this preview does not touch.
    card = {
        "customers": {"CUST-2": {"percent": 50}},
        "categories": {"LIFT": {"percent": 50}},
    }
    result = preview(fleet, card, assets=["GEN-1"], days=1)
    assert result["lines"][0]["applied_scope"] == "standard"
    assert result["card_rental_cents"] == 10000


def test_percent_rounds_per_asset_per_day(fleet: Store) -> None:
    # 5% of 1050 is 52.5, rounded half away from zero to 53, so the
    # card daily rate is 997 and two days cost exactly 1994.
    category_id = insert_category(fleet, "LIFT")
    insert_asset(fleet, "HOIST-1", 1, category_id, daily_rate_cents=1050, deposit_cents=2000)
    result = preview(fleet, {"categories": {"LIFT": {"percent": 5}}}, assets=["HOIST-1"], days=2)
    line = result["lines"][0]
    assert line["category_code"] == "LIFT"
    assert line["card_daily_rate_cents"] == 997
    assert line["standard_cents"] == 2100
    assert line["card_cents"] == 1994
    assert line["saving_cents"] == 106


def test_grace_days_match_standard_quoting(fleet: Store) -> None:
    card = {"customers": {"CUST-1": {"percent": 10}}}
    one_day = rate_cards.price_preview(fleet, "CUST-1", ["GEN-1"], at(), at(hours=26), card)
    assert one_day["days"] == 1
    assert one_day["standard_rental_cents"] == 10000
    assert one_day["card_rental_cents"] == 9000
    two_days = rate_cards.price_preview(
        fleet, "CUST-1", ["GEN-1"], at(), at(hours=26, seconds=1), card
    )
    assert two_days["days"] == 2
    assert two_days["card_rental_cents"] == 18000


def test_blocked_customer_is_priced_and_flagged(fleet: Store) -> None:
    result = preview(
        fleet, {"customers": {"CUST-BAD": {"percent": 10}}}, customer="CUST-BAD", days=1
    )
    assert result["customer_blocked"] is True
    assert result["card_rental_cents"] == 12600


def test_preview_writes_nothing(fleet: Store) -> None:
    before = fleet.fetch_one(
        "SELECT (SELECT COUNT(*) FROM audit_log) AS audit, "
        "(SELECT COUNT(*) FROM reservations) AS reservations"
    )
    preview(fleet, {"customers": {"CUST-1": {"percent": 10}}})
    after = fleet.fetch_one(
        "SELECT (SELECT COUNT(*) FROM audit_log) AS audit, "
        "(SELECT COUNT(*) FROM reservations) AS reservations"
    )
    assert before == after


# -- validation --------------------------------------------------------------


def test_validate_rate_card_normalises() -> None:
    card = {
        "categories": {"POWER": {"daily_rate_cents": 8000}},
        "customers": {"CUST-2": {"percent": 5}, "CUST-1": {"percent": 10}},
    }
    assert rate_cards.validate_rate_card(card) == {
        "customers": {
            "CUST-1": {"kind": "percent", "percent": 10, "daily_rate_cents": None},
            "CUST-2": {"kind": "percent", "percent": 5, "daily_rate_cents": None},
        },
        "categories": {
            "POWER": {"kind": "fixed_daily", "percent": None, "daily_rate_cents": 8000},
        },
    }
    assert rate_cards.validate_rate_card({}) == {"customers": {}, "categories": {}}


@pytest.mark.parametrize(
    ("card", "code"),
    [
        ("not-a-card", "bad_rate_card"),
        ({"depots": {}}, "unknown_field"),
        ({"customers": [("CUST-1", {"percent": 10})]}, "bad_rate_card"),
        ({"customers": {"CUST-1": 10}}, "bad_rate_card"),
        ({"customers": {"CUST-1": {"percent": 10, "note": "vip"}}}, "unknown_field"),
        ({"customers": {"CUST-1": {}}}, "bad_rate_card"),
        ({"customers": {"CUST-1": {"percent": 10, "daily_rate_cents": 100}}}, "bad_rate_card"),
        ({"customers": {"CUST-1": {"percent": 0}}}, "bad_int"),
        ({"customers": {"CUST-1": {"percent": 91}}}, "bad_int"),
        ({"customers": {"CUST-1": {"percent": True}}}, "bad_int"),
        ({"customers": {"CUST-1": {"percent": 10.5}}}, "bad_int"),
        ({"categories": {"POWER": {"daily_rate_cents": -1}}}, "bad_money"),
        ({"categories": {"POWER": {"daily_rate_cents": True}}}, "bad_money"),
        ({"customers": {"CUST-1": {"percent": 10}, " CUST-1 ": {"percent": 5}}}, "bad_rate_card"),
        ({"customers": {"bad code!": {"percent": 10}}}, "bad_code"),
    ],
)
def test_invalid_cards_are_refused(card: Any, code: str) -> None:
    with pytest.raises(KitwardError) as caught:
        rate_cards.validate_rate_card(card)
    assert caught.value.code == code
    assert caught.value.exit_status == 2


def test_preview_refusals(fleet: Store) -> None:
    card: dict[str, Any] = {"customers": {"CUST-1": {"percent": 10}}}
    cases: list[tuple[dict[str, Any], str]] = [
        ({"customer": "NOPE"}, "not_found"),
        ({"assets": ["NOPE-1"]}, "not_found"),
        ({"assets": ["GEN-1", "GEN-1"]}, "duplicate_asset"),
        ({"assets": []}, "empty_selection"),
    ]
    for overrides, code in cases:
        with pytest.raises(KitwardError) as caught:
            preview(fleet, card, **overrides)
        assert caught.value.code == code, overrides

    with pytest.raises(KitwardError) as caught:
        rate_cards.price_preview(fleet, "CUST-1", "GEN-1", at(), at(days=1), card)  # type: ignore[arg-type]
    assert caught.value.code == "bad_code"

    with pytest.raises(KitwardError) as caught:
        rate_cards.price_preview(
            fleet, "CUST-1", ["GEN-1"], at(), at(days=1) + timedelta(microseconds=1), card
        )
    assert caught.value.code == "bad_time"

    with pytest.raises(KitwardError) as caught:
        rate_cards.price_preview(fleet, "CUST-1", ["GEN-1"], at(days=1), at(), card)
    assert caught.value.exit_status == 2


def test_retired_asset_cannot_be_previewed(fleet: Store) -> None:
    fleet.connection.execute("UPDATE assets SET status = 'retired' WHERE code = 'GEN-1'")
    with pytest.raises(KitwardError) as caught:
        preview(fleet, {}, assets=["GEN-1"], days=1)
    assert caught.value.code == "asset_unavailable"
    assert caught.value.exit_status == 1
