"""Revenue concentration: exact HHI, shares, bands and reconciliation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    raises_code,
)
from kitward import reports, revenue_concentration
from kitward.errors import ValidationError
from kitward.store import Store

START = datetime(2026, 2, 1, tzinfo=timezone.utc)
END = datetime(2026, 3, 1, tzinfo=timezone.utc)


def _rental(store: Store, rental_id: int, customer_id: int, asset_ids: list[int]) -> None:
    insert_returned_rental(
        store,
        rental_id,
        customer_id,
        asset_ids,
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=0,
    )


@pytest.fixture()
def world(store: Store) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    insert_category(store, "EMPTY")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA")
    insert_customer(store, "QUIET")

    _rental(store, 1, alpha, [gen])
    insert_charge(store, 1, "rental", 60000, "2026-02-05T09:00:00Z")
    insert_charge(store, 1, "damage", -10000, "2026-02-06T09:00:00Z")
    _rental(store, 2, beta, [saw])
    insert_charge(store, 2, "rental", 30000, "2026-02-05T09:00:00Z")
    # Outside the half-open window on both sides: never counted.
    insert_charge(store, 2, "rental", 999999, "2026-01-31T23:59:59Z")
    insert_charge(store, 2, "rental", 888888, "2026-03-01T00:00:00Z")
    # Cross-depot, cross-category: 10,001 splits 5,001 to the first
    # line (NORTH/GEN-1) and 5,000 to SOUTH/SAW-1.
    _rental(store, 3, gamma, [gen, saw])
    insert_charge(store, 3, "rental", 10001, "2026-02-10T09:00:00Z")
    # No lines: unattributed for category and depot, whole for ALPHA.
    _rental(store, 4, alpha, [])
    insert_charge(store, 4, "other", 777, "2026-02-11T09:00:00Z")
    return store


def _codes(dimension: dict[str, Any]) -> list[str]:
    return [row["code"] for row in dimension["entities"]]


def test_customer_concentration_exact(world: Store) -> None:
    report = revenue_concentration.concentration_report(world, START, END)
    assert report["starts_at"] == "2026-02-01T00:00:00Z"
    assert report["ends_at"] == "2026-03-01T00:00:00Z"
    assert report["totals"] == {
        "gross_cents": 100778,
        "credits_cents": 10000,
        "net_cents": 90778,
        "charge_count": 5,
        "rental_count": 4,
        "unattributed_cents": 777,
    }
    customer = report["dimensions"]["customer"]
    assert customer["registered_count"] == 4
    assert customer["entity_count"] == 4
    assert customer["active_count"] == 3
    assert customer["zero_gross_count"] == 1
    assert customer["negative_net_count"] == 0
    assert customer["gross_cents"] == 100778
    assert customer["credits_cents"] == 10000
    assert customer["net_cents"] == 90778
    assert customer["hhi"] == 4621.67
    assert customer["band"] == "highly_concentrated"
    assert customer["effective_entity_count"] == 2.16
    assert customer["normalised_hhi_percent"] == 19.33
    assert customer["gini_percent"] == 50.19
    assert customer["net_hhi"] == 4342.29
    assert customer["net_hhi_reason"] is None
    assert _codes(customer) == ["ALPHA", "BETA", "GAMMA", "QUIET"]
    alpha, beta, gamma, quiet = customer["entities"]
    assert alpha["rank"] == 1
    assert alpha["gross_cents"] == 60777
    assert alpha["credits_cents"] == 10000
    assert alpha["net_cents"] == 50777
    assert alpha["gross_share_percent"] == 60.31
    assert alpha["cumulative_gross_share_percent"] == 60.31
    assert alpha["net_share_percent"] == 55.94
    assert alpha["charge_count"] == 3
    assert alpha["rental_count"] == 2
    assert beta["gross_share_percent"] == 29.77
    assert beta["cumulative_gross_share_percent"] == 90.08
    assert beta["net_share_percent"] == 33.05
    assert gamma["gross_cents"] == 10001
    assert gamma["gross_share_percent"] == 9.92
    assert gamma["cumulative_gross_share_percent"] == 100.0
    assert quiet["gross_cents"] == 0
    assert quiet["gross_share_percent"] == 0.0
    assert customer["top"]["top_1"] == {
        "entity_count": 1,
        "codes": ["ALPHA"],
        "gross_cents": 60777,
        "gross_share_percent": 60.31,
    }
    assert customer["top"]["top_3"]["codes"] == ["ALPHA", "BETA", "GAMMA"]
    assert customer["top"]["top_3"]["gross_cents"] == 100778
    assert customer["top"]["top_3"]["gross_share_percent"] == 100.0
    assert customer["top"]["top_10"]["entity_count"] == 4
    assert customer["pareto"] == {
        "entities_to_50_percent": 1,
        "entities_to_80_percent": 2,
        "entities_to_90_percent": 2,
    }
    assert customer["truncated"] is False


def test_category_and_depot_concentration_exact(world: Store) -> None:
    report = revenue_concentration.concentration_report(world, START, END)
    category = report["dimensions"]["category"]
    assert category["registered_count"] == 3
    assert category["entity_count"] == 4  # unattributed included
    assert category["active_count"] == 3
    assert category["hhi"] == 5366.9
    assert category["band"] == "highly_concentrated"
    assert category["effective_entity_count"] == 1.86
    assert category["normalised_hhi_percent"] == 30.5
    assert category["gini_percent"] == 56.86
    assert category["net_hhi"] == 5158.23
    assert _codes(category) == ["POWER", "LIFT", "unattributed", "EMPTY"]
    power, lift, unattributed, empty = category["entities"]
    assert power["gross_cents"] == 65001
    assert power["credits_cents"] == 10000
    assert power["net_cents"] == 55001
    assert power["gross_share_percent"] == 64.5
    assert power["net_share_percent"] == 60.59
    assert lift["gross_cents"] == 35000
    assert lift["gross_share_percent"] == 34.73
    assert lift["cumulative_gross_share_percent"] == 99.23
    assert unattributed["gross_cents"] == 777
    assert unattributed["name"] == "Unattributed"
    assert empty["gross_cents"] == 0
    assert category["top"]["top_3"]["gross_cents"] == 100778
    assert category["pareto"]["entities_to_90_percent"] == 2

    depot = report["dimensions"]["depot"]
    assert depot["registered_count"] == 2
    assert depot["entity_count"] == 3
    assert depot["hhi"] == 5366.9
    # Same gross split as category, but no zero entity: Gini differs.
    assert depot["gini_percent"] == 42.49
    assert _codes(depot) == ["NORTH", "SOUTH", "unattributed"]
    assert depot["entities"][0]["active"] is True
    assert depot["entities"][2]["active"] is None
    # Category and depot tie exactly; the earlier dimension wins.
    assert report["most_concentrated_dimension"] == "category"
    for dimension in report["dimensions"].values():
        assert dimension["gross_cents"] == report["totals"]["gross_cents"]
        assert dimension["credits_cents"] == report["totals"]["credits_cents"]
        assert dimension["net_cents"] == report["totals"]["net_cents"]


def test_reconciles_with_revenue_report(world: Store) -> None:
    report = revenue_concentration.concentration_report(world, START, END)
    revenue = reports.revenue(world, START, END)
    assert report["totals"]["net_cents"] == revenue["total_cents"] == 90778
    assert report["totals"]["charge_count"] == revenue["charge_count"] == 5


def test_equal_shares_band_boundaries(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    for index in range(1, 11):
        customer = insert_customer(store, f"CUST-{index}")
        _rental(store, index, customer, [asset])
        insert_charge(store, index, "rental", 10000, "2026-02-05T09:00:00Z")
    report = revenue_concentration.concentration_report(store, START, END)
    customer_dim = report["dimensions"]["customer"]
    assert customer_dim["hhi"] == 1000.0
    assert customer_dim["band"] == "unconcentrated"
    assert customer_dim["effective_entity_count"] == 10.0
    assert customer_dim["normalised_hhi_percent"] == 0.0
    assert customer_dim["gini_percent"] == 0.0
    assert customer_dim["pareto"] == {
        "entities_to_50_percent": 5,
        "entities_to_80_percent": 8,
        "entities_to_90_percent": 9,
    }
    # One category and one depot hold everything.
    assert report["dimensions"]["category"]["hhi"] == 10000.0
    assert report["dimensions"]["category"]["normalised_hhi_percent"] == 100.0
    assert report["dimensions"]["depot"]["band"] == "highly_concentrated"
    assert report["most_concentrated_dimension"] == "category"


def test_four_equal_customers_are_moderately_concentrated(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    for index in range(1, 5):
        customer = insert_customer(store, f"CUST-{index}")
        _rental(store, index, customer, [asset])
        insert_charge(store, index, "rental", 25000, "2026-02-05T09:00:00Z")
    dimension = revenue_concentration.dimension_concentration(store, "customer", START, END)
    assert dimension["dimension"] == "customer"
    assert dimension["hhi"] == 2500.0
    assert dimension["band"] == "moderately_concentrated"
    assert dimension["effective_entity_count"] == 4.0
    assert dimension["totals"]["net_cents"] == 100000


def test_negative_net_entity_blocks_net_hhi(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")
    _rental(store, 1, alpha, [asset])
    insert_charge(store, 1, "rental", 10000, "2026-02-05T09:00:00Z")
    _rental(store, 2, beta, [asset])
    insert_charge(store, 2, "damage", -3000, "2026-02-06T09:00:00Z")
    report = revenue_concentration.concentration_report(store, START, END)
    customer = report["dimensions"]["customer"]
    assert customer["gross_cents"] == 10000
    assert customer["net_cents"] == 7000
    assert customer["hhi"] == 10000.0
    assert customer["net_hhi"] is None
    assert customer["net_hhi_reason"] == "negative_entity_net"
    assert customer["negative_net_count"] == 1
    alpha_row, beta_row = customer["entities"]
    assert alpha_row["net_share_percent"] == 142.86
    assert beta_row["net_cents"] == -3000
    assert beta_row["net_share_percent"] == -42.86
    assert beta_row["gross_share_percent"] == 0.0


def test_credit_only_window_has_no_hhi(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    alpha = insert_customer(store, "ALPHA")
    _rental(store, 1, alpha, [asset])
    insert_charge(store, 1, "damage", -5000, "2026-02-06T09:00:00Z")
    report = revenue_concentration.concentration_report(store, START, END)
    assert report["totals"]["gross_cents"] == 0
    assert report["totals"]["net_cents"] == -5000
    assert report["most_concentrated_dimension"] is None
    for dimension in report["dimensions"].values():
        assert dimension["hhi"] is None
        assert dimension["band"] == "no_revenue"
        assert dimension["effective_entity_count"] is None
        assert dimension["normalised_hhi_percent"] is None
        assert dimension["gini_percent"] is None
        assert dimension["net_hhi"] is None
        assert dimension["net_hhi_reason"] == "non_positive_total"
        assert dimension["pareto"]["entities_to_50_percent"] is None
        assert dimension["top"]["top_1"]["gross_share_percent"] is None
    alpha_row = report["dimensions"]["customer"]["entities"][0]
    assert alpha_row["gross_share_percent"] is None
    assert alpha_row["net_share_percent"] is None


def test_empty_store(store: Store) -> None:
    report = revenue_concentration.concentration_report(store, START, END)
    assert report["totals"]["net_cents"] == 0
    assert report["most_concentrated_dimension"] is None
    for dimension in report["dimensions"].values():
        assert dimension["entity_count"] == 0
        assert dimension["entities"] == []
        assert dimension["hhi"] is None
        assert dimension["band"] == "no_revenue"
    assert revenue_concentration.concentration_rows(report) == []


def test_limit_caps_rows_not_metrics(world: Store) -> None:
    report = revenue_concentration.concentration_report(world, START, END, limit=2)
    customer = report["dimensions"]["customer"]
    assert _codes(customer) == ["ALPHA", "BETA"]
    assert customer["shown_count"] == 2
    assert customer["truncated"] is True
    assert customer["hhi"] == 4621.67
    assert customer["gross_cents"] == 100778
    assert customer["top"]["top_10"]["gross_cents"] == 100778


def test_rows_flatten_and_foreign_refusal(world: Store) -> None:
    report = revenue_concentration.concentration_report(world, START, END)
    rows = revenue_concentration.concentration_rows(report)
    assert len(rows) == 4 + 4 + 3
    assert rows[0]["dimension"] == "customer"
    assert rows[0]["code"] == "ALPHA"
    assert rows[4]["dimension"] == "category"
    assert rows[8]["dimension"] == "depot"
    with raises_code(ValidationError, "bad_report"):
        revenue_concentration.concentration_rows({"dimensions": {}})
    with raises_code(ValidationError, "bad_report"):
        revenue_concentration.concentration_rows({})


def test_offset_text_equivalence_and_read_only(world: Store) -> None:
    before = audit_count(world)
    by_datetime = revenue_concentration.concentration_report(world, START, END)
    by_offset = revenue_concentration.concentration_report(
        world, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"
    )
    assert by_offset == by_datetime
    assert audit_count(world) == before


def test_validation_matrix(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        revenue_concentration.concentration_report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        revenue_concentration.concentration_report(world, START, START)
    with raises_code(ValidationError, "bad_time"):
        revenue_concentration.concentration_report(world, START + timedelta(microseconds=1), END)
    with raises_code(ValidationError, "bad_time"):
        revenue_concentration.concentration_report(world, "2026-02-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        revenue_concentration.concentration_report(
            world,
            datetime(2026, 2, 1),
            END,  # naive
        )
    for bad_limit in (0, -1, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            revenue_concentration.concentration_report(
                world,
                START,
                END,
                limit=bad_limit,  # type: ignore[arg-type]
            )
    with raises_code(ValidationError, "bad_choice"):
        revenue_concentration.dimension_concentration(world, "asset", START, END)
