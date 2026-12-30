"""Customer loyalty tiers: thresholds, placement and upgrade candidates."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import insert_customer, raises_code
from kitward import customer_tiers
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = datetime(2026, 3, 15, 9, 0, tzinfo=timezone.utc)
CREATED = "2026-01-01T00:00:00Z"
TIERS: dict[str, Any] = {
    "tiers": [
        {"name": "gold", "min_rentals": 4, "min_spend_cents": 200000},
        {"name": "silver", "min_rentals": 2, "min_spend_cents": 50000},
        {"name": "platinum", "min_rentals": 8, "min_spend_cents": 1000000},
    ]
}


def _rental(
    store: Store,
    customer_id: int,
    *,
    checked_out_at: str,
    returned_at: str | None,
    charges: list[tuple[str, int, str]],
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, ?)",
        (customer_id, checked_out_at, "2026-12-31T00:00:00Z", CREATED),
    )
    reservation_id = int(cursor.lastrowid or 0)
    status = "returned" if returned_at is not None else "out"
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (reservation_id, checked_out_at, "2026-12-31T00:00:00Z", returned_at, status, CREATED),
    )
    rental_id = int(cursor.lastrowid or 0)
    for kind, amount, created_at in charges:
        store.connection.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
            (rental_id, kind, amount, created_at),
        )
    return rental_id


def _completed(store: Store, customer_id: int, count: int, spend_cents: int) -> None:
    """``count`` returned rentals in January carrying ``spend_cents`` total."""
    per_rental, remainder = divmod(spend_cents, count)
    for index in range(count):
        amount = per_rental + (remainder if index == 0 else 0)
        _rental(
            store,
            customer_id,
            checked_out_at=f"2026-01-{index + 1:02d}T09:00:00Z",
            returned_at=f"2026-01-{index + 1:02d}T17:00:00Z",
            charges=[("rental", amount, f"2026-01-{index + 1:02d}T17:00:00Z")],
        )


@pytest.fixture()
def world(store: Store) -> Store:
    gold = insert_customer(store, "GOLD-1")
    _completed(store, gold, 4, 210000)
    # A charge recorded after as_of is invisible to the report.
    _rental(
        store,
        gold,
        checked_out_at="2026-02-01T09:00:00Z",
        returned_at="2026-02-02T09:00:00Z",
        charges=[("damage", 50000, "2026-04-01T09:00:00Z")],
    )
    silver = insert_customer(store, "SILVER-1")
    _completed(store, silver, 3, 100000)
    # A damage credit nets against spend, exactly as against balance.
    _rental(
        store,
        silver,
        checked_out_at="2026-02-03T09:00:00Z",
        returned_at=None,
        charges=[("damage", -10000, "2026-02-03T10:00:00Z")],
    )
    near = insert_customer(store, "NEAR-1")
    _completed(store, near, 2, 48000)
    close = insert_customer(store, "CLOSE-1")
    _completed(store, close, 2, 45000)
    insert_customer(store, "NEW-1")
    blocked = insert_customer(store, "BLOCKED-1", blocked=1)
    _completed(store, blocked, 4, 200000)
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["customer_code"]: row for row in report["customers"]}


def test_validate_tiers_sorts_the_ladder() -> None:
    normalised = customer_tiers.validate_tiers(TIERS)
    assert normalised == {
        "tiers": [
            {"name": "silver", "min_rentals": 2, "min_spend_cents": 50000},
            {"name": "gold", "min_rentals": 4, "min_spend_cents": 200000},
            {"name": "platinum", "min_rentals": 8, "min_spend_cents": 1000000},
        ],
        "tier_count": 3,
    }


def test_placement_exact(world: Store) -> None:
    report = customer_tiers.tier_report(world, TIERS, as_of=AS_OF)
    rows = _by_code(report)
    # The fifth GOLD-1 rental returned in February, so it completes;
    # only its April charge is invisible.
    assert rows["GOLD-1"]["completed_rentals"] == 5
    assert rows["GOLD-1"]["spend_cents"] == 210000
    assert rows["GOLD-1"]["tier"] == "gold"
    assert rows["GOLD-1"]["next_tier"] == "platinum"
    assert rows["GOLD-1"]["rentals_needed"] == 3
    assert rows["GOLD-1"]["spend_needed_cents"] == 790000
    assert rows["GOLD-1"]["progress_percent"] == 21.0
    assert rows["GOLD-1"]["upgrade_candidate"] is False

    assert rows["SILVER-1"]["completed_rentals"] == 3
    assert rows["SILVER-1"]["rentals_out"] == 1
    assert rows["SILVER-1"]["spend_cents"] == 90000
    assert rows["SILVER-1"]["tier"] == "silver"
    assert rows["SILVER-1"]["progress_percent"] == 45.0

    # Exactly on both gold thresholds qualifies.
    assert rows["BLOCKED-1"]["tier"] == "gold"
    assert rows["BLOCKED-1"]["blocked"] is True

    assert rows["NEW-1"]["tier"] is None
    assert rows["NEW-1"]["completed_rentals"] == 0
    assert rows["NEW-1"]["spend_cents"] == 0
    assert rows["NEW-1"]["first_rental_at"] is None
    assert rows["NEW-1"]["progress_percent"] == 0.0


def test_both_thresholds_must_be_met(store: Store) -> None:
    rich = insert_customer(store, "RICH-1")
    _completed(store, rich, 1, 900000)
    frequent = insert_customer(store, "FREQ-1")
    _completed(store, frequent, 9, 40000)
    rows = _by_code(customer_tiers.tier_report(store, TIERS, as_of=AS_OF))
    # Spend alone does not buy a tier; the weaker ratio is progress.
    assert rows["RICH-1"]["tier"] is None
    assert rows["RICH-1"]["progress_percent"] == 50.0
    assert rows["RICH-1"]["rentals_needed"] == 1
    assert rows["RICH-1"]["spend_needed_cents"] == 0
    assert rows["FREQ-1"]["tier"] is None
    assert rows["FREQ-1"]["progress_percent"] == 80.0
    assert rows["FREQ-1"]["upgrade_candidate"] is True


def test_tier_rollup_and_totals_reconcile(world: Store) -> None:
    report = customer_tiers.tier_report(world, TIERS, as_of=AS_OF)
    assert report["tiers"] == [
        {
            "name": "silver",
            "min_rentals": 2,
            "min_spend_cents": 50000,
            "customer_count": 1,
            "customer_codes": ["SILVER-1"],
            "completed_rentals": 3,
            "spend_cents": 90000,
        },
        {
            "name": "gold",
            "min_rentals": 4,
            "min_spend_cents": 200000,
            "customer_count": 2,
            "customer_codes": ["BLOCKED-1", "GOLD-1"],
            "completed_rentals": 9,
            "spend_cents": 410000,
        },
        {
            "name": "platinum",
            "min_rentals": 8,
            "min_spend_cents": 1000000,
            "customer_count": 0,
            "customer_codes": [],
            "completed_rentals": 0,
            "spend_cents": 0,
        },
    ]
    assert report["untiered"] == {
        "customer_count": 3,
        "customer_codes": ["CLOSE-1", "NEAR-1", "NEW-1"],
        "completed_rentals": 4,
        "spend_cents": 93000,
    }
    assert report["totals"] == {
        "customer_count": 6,
        "tiered_count": 3,
        "untiered_count": 3,
        "completed_rentals": 16,
        "rentals_out": 1,
        "spend_cents": 593000,
        "upgrade_candidate_count": 2,
    }


def test_upgrade_candidates_closest_first(world: Store) -> None:
    report = customer_tiers.tier_report(world, TIERS, as_of=AS_OF)
    assert report["upgrade_candidates"] == [
        {
            "customer_code": "NEAR-1",
            "tier": None,
            "next_tier": "silver",
            "progress_percent": 96.0,
            "rentals_needed": 0,
            "spend_needed_cents": 2000,
        },
        {
            "customer_code": "CLOSE-1",
            "tier": None,
            "next_tier": "silver",
            "progress_percent": 90.0,
            "rentals_needed": 0,
            "spend_needed_cents": 5000,
        },
    ]
    strict = customer_tiers.tier_report(world, TIERS, as_of=AS_OF, upgrade_threshold_percent=95)
    assert [row["customer_code"] for row in strict["upgrade_candidates"]] == ["NEAR-1"]


def test_as_of_reproduces_the_past(world: Store) -> None:
    january = customer_tiers.tier_report(world, TIERS, as_of="2026-01-02T18:00:00Z")
    rows = _by_code(january)
    # Two January rentals back by then, the first carrying the remainder.
    assert rows["GOLD-1"]["completed_rentals"] == 2
    assert rows["GOLD-1"]["spend_cents"] == 105000
    assert rows["GOLD-1"]["tier"] == "silver"
    assert rows["SILVER-1"]["completed_rentals"] == 2
    assert rows["SILVER-1"]["spend_cents"] == 66667
    assert rows["NEW-1"]["tier"] is None


def test_customer_tier_single(world: Store) -> None:
    placed = customer_tiers.customer_tier(world, TIERS, "NEAR-1", as_of=AS_OF)
    assert placed["as_of"] == "2026-03-15T09:00:00Z"
    assert placed["tier"] is None
    assert placed["next_tier"] == "silver"
    assert placed["upgrade_candidate"] is True
    with raises_code(NotFoundError, "customer_not_found"):
        customer_tiers.customer_tier(world, TIERS, "NOPE-1", as_of=AS_OF)


def test_top_tier_has_no_next(store: Store) -> None:
    top = insert_customer(store, "TOP-1")
    _completed(store, top, 8, 1000000)
    row = customer_tiers.customer_tier(store, TIERS, "TOP-1", as_of=AS_OF)
    assert row["tier"] == "platinum"
    assert row["next_tier"] is None
    assert row["progress_percent"] is None
    assert row["rentals_needed"] is None
    assert row["spend_needed_cents"] is None
    assert row["upgrade_candidate"] is False


def test_zero_threshold_axis_is_already_met(store: Store) -> None:
    spender = insert_customer(store, "SPEND-1")
    _completed(store, spender, 1, 60000)
    tiers = {"tiers": [{"name": "spender", "min_rentals": 0, "min_spend_cents": 50000}]}
    row = customer_tiers.customer_tier(store, tiers, "SPEND-1", as_of=AS_OF)
    assert row["tier"] == "spender"


def test_report_is_read_only(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    customer_tiers.tier_report(world, TIERS, as_of=AS_OF)
    customer_tiers.customer_tier(world, TIERS, "GOLD-1", as_of=AS_OF)
    assert world.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == before


def test_empty_store(store: Store) -> None:
    report = customer_tiers.tier_report(store, TIERS, as_of=AS_OF)
    assert report["customers"] == []
    assert report["totals"]["customer_count"] == 0
    assert [tier["customer_count"] for tier in report["tiers"]] == [0, 0, 0]


def test_tier_rows_flatten_and_refuse_foreign(world: Store) -> None:
    report = customer_tiers.tier_report(world, TIERS, as_of=AS_OF)
    rows = customer_tiers.tier_rows(report)
    assert [row["customer_code"] for row in rows] == [
        "BLOCKED-1",
        "CLOSE-1",
        "GOLD-1",
        "NEAR-1",
        "NEW-1",
        "SILVER-1",
    ]
    assert rows[2]["tier"] == "gold"
    assert rows[2]["spend_cents"] == 210000
    with raises_code(ValidationError, "bad_report"):
        customer_tiers.tier_rows({"customers": [{"customer_code": "X-1"}]})
    with raises_code(ValidationError, "bad_report"):
        customer_tiers.tier_rows({})


@pytest.mark.parametrize(
    ("tiers", "code"),
    [
        ({"tiers": []}, "bad_tiers"),
        ({"tiers": "silver"}, "bad_tiers"),
        ({}, "bad_tiers"),
        ({"tiers": [], "extra": 1}, "unknown_field"),
        ({"tiers": [{"name": "silver", "min_rentals": 2}]}, "bad_tiers"),
        (
            {
                "tiers": [
                    {
                        "name": "silver",
                        "min_rentals": 2,
                        "min_spend_cents": 50000,
                        "discount": 5,
                    }
                ]
            },
            "unknown_field",
        ),
        (
            {"tiers": [{"name": "silver", "min_rentals": 0, "min_spend_cents": 0}]},
            "bad_tiers",
        ),
        (
            {"tiers": [{"name": "silver", "min_rentals": -1, "min_spend_cents": 1}]},
            "bad_int",
        ),
        (
            {"tiers": [{"name": "silver", "min_rentals": True, "min_spend_cents": 1}]},
            "bad_int",
        ),
        (
            {"tiers": [{"name": "silver", "min_rentals": 1, "min_spend_cents": -1}]},
            "bad_money",
        ),
        (
            {"tiers": [{"name": "silver", "min_rentals": 1, "min_spend_cents": 10**30}]},
            "bad_money",
        ),
        (
            {
                "tiers": [
                    {"name": "silver", "min_rentals": 2, "min_spend_cents": 50000},
                    {"name": "silver", "min_rentals": 4, "min_spend_cents": 90000},
                ]
            },
            "duplicate_tier",
        ),
        (
            {
                "tiers": [
                    {"name": "silver", "min_rentals": 2, "min_spend_cents": 50000},
                    {"name": "gold", "min_rentals": 2, "min_spend_cents": 50000},
                ]
            },
            "tier_order",
        ),
        (
            {
                "tiers": [
                    {"name": "silver", "min_rentals": 2, "min_spend_cents": 50000},
                    {"name": "gold", "min_rentals": 1, "min_spend_cents": 90000},
                ]
            },
            "tier_order",
        ),
        ({"tiers": [{"name": "bad name", "min_rentals": 1, "min_spend_cents": 1}]}, "bad_code"),
    ],
)
def test_bad_tier_definitions_refused(tiers: dict[str, Any], code: str) -> None:
    with raises_code(ValidationError, code):
        customer_tiers.validate_tiers(tiers)


@pytest.mark.parametrize("threshold", [0, 101, True, "80"])
def test_bad_upgrade_threshold_refused(world: Store, threshold: Any) -> None:
    with raises_code(ValidationError, "bad_int"):
        customer_tiers.tier_report(world, TIERS, as_of=AS_OF, upgrade_threshold_percent=threshold)


def test_bad_as_of_refused(world: Store) -> None:
    with raises_code(ValidationError, "bad_time"):
        customer_tiers.tier_report(world, TIERS, as_of=datetime(2026, 3, 15, 9, 0))
