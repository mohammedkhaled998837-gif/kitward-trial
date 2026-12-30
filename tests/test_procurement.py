from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import BrokenTz, WideTz
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.procurement import (
    cancel_purchase_order,
    create_purchase_order,
    get_purchase_order,
    list_purchase_orders,
    place_purchase_order,
    purchase_order_summary,
)
from kitward.receiving import receive_purchase_order
from kitward.registry import add_category, add_depot
from kitward.store import Store
from kitward.vendors import create_vendor, deactivate_vendor

UTC = timezone.utc
ORDERED_AT = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)


@pytest.fixture()
def seeded(store: Store, actor: str) -> Store:
    add_depot(store, actor, "MAIN", "Main depot")
    add_category(store, actor, "GEN", "Generators")
    add_category(store, actor, "DRILL", "Drills")
    create_vendor(
        store, actor, "ACME", "Acme Plant", contact_email="sales@acme.example", lead_time_days=14
    )
    return store


def draft_order(store: Store, actor: str) -> dict[str, Any]:
    """3 generators at 250000 and 2 drills at 40050: total 830100 cents."""
    return create_purchase_order(
        store,
        actor,
        "ACME",
        [
            {
                "category_code": "GEN",
                "description": "Generator 10kVA",
                "quantity": 3,
                "unit_cost_cents": 250_000,
            },
            {
                "category_code": "DRILL",
                "description": "Rotary drill",
                "quantity": 2,
                "unit_cost_cents": 40_050,
            },
        ],
    )


def placed_order(store: Store, actor: str) -> dict[str, Any]:
    order = draft_order(store, actor)
    return place_purchase_order(store, actor, int(order["id"]), ordered_at=ORDERED_AT)


def receipt(line_id: int, codes: list[str], **overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "line_id": line_id,
        "quantity": len(codes),
        "asset_codes": codes,
        "daily_rate_cents": 12_000,
        "deposit_cents": 50_000,
    }
    entry.update(overrides)
    return entry


def asset_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM assets")
    return int(row["n"]) if row else 0


def test_migration_five_creates_procurement_tables(store: Store) -> None:
    tables = {
        str(row["name"])
        for row in store.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {"vendors", "purchase_orders", "purchase_order_lines"} <= tables
    versions = {
        int(row["version"]) for row in store.fetch_all("SELECT version FROM schema_migrations")
    }
    assert 5 in versions


def test_draft_order_totals_and_place_with_lead_time(seeded: Store, actor: str) -> None:
    order = draft_order(seeded, actor)
    assert order["status"] == "draft"
    assert order["vendor_code"] == "ACME"
    assert order["ordered_at"] is None
    assert order["expected_at"] is None
    assert order["total_cents"] == 830_100
    assert order["received_cents"] == 0
    # A draft commits nothing, so nothing is outstanding yet.
    assert order["outstanding_cents"] == 0
    assert [line["line_total_cents"] for line in order["lines"]] == [750_000, 80_100]
    assert [line["category_code"] for line in order["lines"]] == ["GEN", "DRILL"]

    placed = place_purchase_order(seeded, actor, int(order["id"]), ordered_at=ORDERED_AT)
    assert placed["status"] == "placed"
    assert placed["ordered_at"] == "2026-01-01T09:00:00Z"
    # No expected date given: the vendor's 14-day lead time supplies it.
    assert placed["expected_at"] == "2026-01-15T09:00:00Z"
    assert placed["outstanding_cents"] == 830_100

    with pytest.raises(StateError) as again:
        place_purchase_order(seeded, actor, int(order["id"]))
    assert again.value.code == "bad_transition"


def test_explicit_expected_date_is_kept_and_validated(seeded: Store, actor: str) -> None:
    create_vendor(seeded, actor, "FAST", "Fast Supply", lead_time_days=0)
    order = create_purchase_order(
        seeded,
        actor,
        "FAST",
        [
            {
                "category_code": "GEN",
                "description": "Generator",
                "quantity": 1,
                "unit_cost_cents": 100,
            }
        ],
        expected_at=datetime(2026, 2, 1, 9, 0, tzinfo=UTC),
    )
    placed = place_purchase_order(seeded, actor, int(order["id"]), ordered_at=ORDERED_AT)
    assert placed["expected_at"] == "2026-02-01T09:00:00Z"

    early = create_purchase_order(
        seeded,
        actor,
        "FAST",
        [
            {
                "category_code": "GEN",
                "description": "Generator",
                "quantity": 1,
                "unit_cost_cents": 100,
            }
        ],
        expected_at=datetime(2025, 12, 1, 9, 0, tzinfo=UTC),
    )
    with pytest.raises(ValidationError) as backwards:
        place_purchase_order(seeded, actor, int(early["id"]), ordered_at=ORDERED_AT)
    assert backwards.value.code == "bad_time"
    assert get_purchase_order(seeded, int(early["id"]))["status"] == "draft"

    with pytest.raises(ValidationError) as naive:
        create_purchase_order(
            seeded,
            actor,
            "FAST",
            [
                {
                    "category_code": "GEN",
                    "description": "Generator",
                    "quantity": 1,
                    "unit_cost_cents": 100,
                }
            ],
            expected_at=datetime(2026, 2, 1, 9, 0),
        )
    assert naive.value.code == "bad_time"


def test_create_order_refusals(seeded: Store, actor: str) -> None:
    line = {
        "category_code": "GEN",
        "description": "Generator",
        "quantity": 1,
        "unit_cost_cents": 100,
    }
    with pytest.raises(NotFoundError) as vendor:
        create_purchase_order(seeded, actor, "NOPE", [line])
    assert vendor.value.code == "vendor_not_found"
    with pytest.raises(NotFoundError) as category:
        create_purchase_order(seeded, actor, "ACME", [{**line, "category_code": "NOPE"}])
    assert category.value.code == "category_not_found"
    with pytest.raises(ValidationError) as empty:
        create_purchase_order(seeded, actor, "ACME", [])
    assert empty.value.code == "empty_lines"
    with pytest.raises(ValidationError) as unknown:
        create_purchase_order(seeded, actor, "ACME", [{**line, "discount": 5}])
    assert unknown.value.code == "unknown_field"
    with pytest.raises(ValidationError) as missing:
        create_purchase_order(seeded, actor, "ACME", [{"category_code": "GEN"}])
    assert missing.value.code == "missing_field"
    with pytest.raises(ValidationError):
        create_purchase_order(seeded, actor, "ACME", [{**line, "quantity": 0}])
    with pytest.raises(ValidationError) as money:
        create_purchase_order(seeded, actor, "ACME", [{**line, "unit_cost_cents": -1}])
    assert money.value.code == "bad_money"
    assert list_purchase_orders(seeded) == []

    deactivate_vendor(seeded, actor, "ACME")
    with pytest.raises(StateError) as inactive:
        create_purchase_order(seeded, actor, "ACME", [line])
    assert inactive.value.code == "vendor_inactive"


def test_cancel_rules(seeded: Store, actor: str) -> None:
    draft = draft_order(seeded, actor)
    cancelled = cancel_purchase_order(seeded, actor, int(draft["id"]), reason="budget frozen")
    assert cancelled["status"] == "cancelled"
    assert cancelled["note"] == "cancelled: budget frozen"
    assert cancelled["outstanding_cents"] == 0
    with pytest.raises(StateError):
        cancel_purchase_order(seeded, actor, int(draft["id"]))
    with pytest.raises(StateError):
        place_purchase_order(seeded, actor, int(draft["id"]))

    placed = placed_order(seeded, actor)
    assert cancel_purchase_order(seeded, actor, int(placed["id"]))["status"] == "cancelled"

    partial = placed_order(seeded, actor)
    line_id = int(partial["lines"][0]["id"])
    receive_purchase_order(
        seeded, actor, int(partial["id"]), [receipt(line_id, ["GEN-10"])], "MAIN"
    )
    with pytest.raises(StateError) as arrived:
        cancel_purchase_order(seeded, actor, int(partial["id"]))
    assert arrived.value.code == "bad_transition"
    assert get_purchase_order(seeded, int(partial["id"]))["status"] == "partially_received"


def test_list_filters(seeded: Store, actor: str) -> None:
    create_vendor(seeded, actor, "BETA", "Beta Tools")
    first = draft_order(seeded, actor)
    placed = placed_order(seeded, actor)
    create_purchase_order(
        seeded,
        actor,
        "BETA",
        [
            {
                "category_code": "DRILL",
                "description": "Drill",
                "quantity": 1,
                "unit_cost_cents": 500,
            }
        ],
    )
    assert [order["id"] for order in list_purchase_orders(seeded)] == [
        first["id"],
        placed["id"],
        3,
    ]
    assert [order["id"] for order in list_purchase_orders(seeded, status="placed")] == [
        placed["id"]
    ]
    assert [order["vendor_code"] for order in list_purchase_orders(seeded, vendor_code="BETA")] == [
        "BETA"
    ]
    with pytest.raises(NotFoundError):
        list_purchase_orders(seeded, vendor_code="NOPE")
    with pytest.raises(ValidationError):
        list_purchase_orders(seeded, status="shipped")
    with pytest.raises(NotFoundError):
        get_purchase_order(seeded, 999)


def test_summary_exact_cents(seeded: Store, actor: str) -> None:
    create_vendor(seeded, actor, "BETA", "Beta Tools")
    # ACME: one draft (830100, uncommitted), one placed partially received.
    draft_order(seeded, actor)
    placed = placed_order(seeded, actor)
    gen_line = int(placed["lines"][0]["id"])
    receive_purchase_order(
        seeded, actor, int(placed["id"]), [receipt(gen_line, ["GEN-10", "GEN-11"])], "MAIN"
    )
    # BETA: one received order of 2 drills at 500 = 1000, one cancelled 700.
    beta = create_purchase_order(
        seeded,
        actor,
        "BETA",
        [
            {
                "category_code": "DRILL",
                "description": "Drill",
                "quantity": 2,
                "unit_cost_cents": 500,
            }
        ],
    )
    place_purchase_order(seeded, actor, int(beta["id"]), ordered_at=ORDERED_AT)
    beta_line = int(beta["lines"][0]["id"])
    receive_purchase_order(
        seeded, actor, int(beta["id"]), [receipt(beta_line, ["DRILL-20", "DRILL-21"])], "MAIN"
    )
    cancelled = create_purchase_order(
        seeded,
        actor,
        "BETA",
        [
            {
                "category_code": "DRILL",
                "description": "Drill",
                "quantity": 1,
                "unit_cost_cents": 700,
            }
        ],
    )
    cancel_purchase_order(seeded, actor, int(cancelled["id"]))

    summary = purchase_order_summary(seeded)
    assert summary["total_orders"] == 4
    assert summary["by_status"]["draft"] == {
        "count": 1,
        "total_cents": 830_100,
        "received_cents": 0,
        "outstanding_cents": 0,
    }
    assert summary["by_status"]["partially_received"] == {
        "count": 1,
        "total_cents": 830_100,
        "received_cents": 500_000,
        "outstanding_cents": 330_100,
    }
    assert summary["by_status"]["received"]["total_cents"] == 1_000
    assert summary["by_status"]["cancelled"]["total_cents"] == 700
    assert summary["by_status"]["placed"]["count"] == 0
    # Committed spend excludes the draft and the cancelled order.
    assert summary["committed_cents"] == 831_100
    assert summary["received_cents"] == 501_000
    assert summary["outstanding_cents"] == 330_100
    assert summary["by_vendor"] == [
        {
            "vendor_code": "ACME",
            "orders": 2,
            "committed_cents": 830_100,
            "received_cents": 500_000,
            "outstanding_cents": 330_100,
        },
        {
            "vendor_code": "BETA",
            "orders": 2,
            "committed_cents": 1_000,
            "received_cents": 1_000,
            "outstanding_cents": 0,
        },
    ]


def test_audit_trail_for_order_lifecycle(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    line_id = int(order["lines"][0]["id"])
    receive_purchase_order(seeded, actor, int(order["id"]), [receipt(line_id, ["GEN-10"])], "MAIN")
    rows = seeded.fetch_all(
        "SELECT action FROM audit_log WHERE entity = 'purchase_order' AND entity_id = ? "
        "ORDER BY id",
        (order["id"],),
    )
    assert [row["action"] for row in rows] == [
        "purchase_order.create",
        "purchase_order.place",
        "purchase_order.receive",
    ]
    asset_rows = seeded.fetch_all(
        "SELECT action, detail FROM audit_log WHERE entity = 'asset' ORDER BY id"
    )
    assert [row["action"] for row in asset_rows] == ["asset.create"]
    assert "GEN-10" in str(asset_rows[0]["detail"])


def test_received_quantity_constraint_in_schema(seeded: Store, actor: str) -> None:
    order = draft_order(seeded, actor)
    line_id = int(order["lines"][0]["id"])
    with pytest.raises(sqlite3.IntegrityError):
        seeded.connection.execute(
            "UPDATE purchase_order_lines SET received_quantity = 99 WHERE id = ?", (line_id,)
        )


# -- independent review: overflow, deactivation and size guards -------------


def test_huge_unit_cost_is_typed_refusal(seeded: Store, actor: str) -> None:
    with pytest.raises(ValidationError) as caught:
        create_purchase_order(
            seeded,
            actor,
            "ACME",
            [
                {
                    "category_code": "GEN",
                    "description": "Generator",
                    "quantity": 1,
                    "unit_cost_cents": 10**30,
                }
            ],
        )
    assert caught.value.code == "bad_money"
    assert list_purchase_orders(seeded) == []


def test_huge_order_id_is_typed_refusal(seeded: Store, actor: str) -> None:
    for call in (
        lambda: get_purchase_order(seeded, 10**30),
        lambda: place_purchase_order(seeded, actor, 10**30),
        lambda: cancel_purchase_order(seeded, actor, 10**30),
        lambda: receive_purchase_order(seeded, actor, 10**30, [receipt(1, ["GEN-1"])], "MAIN"),
    ):
        with pytest.raises(ValidationError) as caught:
            call()
        assert caught.value.code == "bad_int"


def test_order_line_count_is_capped(seeded: Store, actor: str) -> None:
    line = {
        "category_code": "GEN",
        "description": "Generator",
        "quantity": 1,
        "unit_cost_cents": 100,
    }
    with pytest.raises(ValidationError) as caught:
        create_purchase_order(seeded, actor, "ACME", [line] * 1001)
    assert caught.value.code == "too_many_lines"
    assert list_purchase_orders(seeded) == []


def test_lead_time_past_datetime_max_is_typed_refusal(seeded: Store, actor: str) -> None:
    order = draft_order(seeded, actor)
    with pytest.raises(ValidationError) as caught:
        place_purchase_order(
            seeded, actor, int(order["id"]), ordered_at=datetime(9999, 12, 31, tzinfo=UTC)
        )
    assert caught.value.code == "bad_time"
    assert get_purchase_order(seeded, int(order["id"]))["status"] == "draft"


# -- independent review: fractional instants and hostile magnitudes --------


def test_fractional_expected_and_ordered_instants_are_refused(seeded: Store, actor: str) -> None:
    fractional = datetime(2026, 2, 1, 9, 0, 0, 500_000, tzinfo=UTC)
    with pytest.raises(ValidationError) as caught:
        create_purchase_order(
            seeded,
            actor,
            "ACME",
            [
                {
                    "category_code": "GEN",
                    "description": "Generator",
                    "quantity": 1,
                    "unit_cost_cents": 100,
                }
            ],
            expected_at=fractional,
        )
    assert caught.value.code == "bad_time"
    assert list_purchase_orders(seeded) == []

    order = draft_order(seeded, actor)
    with pytest.raises(ValidationError) as caught:
        place_purchase_order(
            seeded,
            actor,
            int(order["id"]),
            ordered_at=datetime(2026, 1, 1, 9, 0, 0, 1, tzinfo=UTC),
        )
    assert caught.value.code == "bad_time"
    assert get_purchase_order(seeded, int(order["id"]))["status"] == "draft"


def test_absurd_digit_counts_are_typed_refusals(seeded: Store, actor: str) -> None:
    huge = 10**5000
    line = {
        "category_code": "GEN",
        "description": "Generator",
        "quantity": 1,
        "unit_cost_cents": 100,
    }
    for call in (
        lambda: get_purchase_order(seeded, huge),
        lambda: create_vendor(seeded, actor, "BETA", "Beta", lead_time_days=huge),
        lambda: create_purchase_order(seeded, actor, "ACME", [{**line, "quantity": huge}]),
        lambda: create_purchase_order(seeded, actor, "ACME", [{**line, "unit_cost_cents": -huge}]),
    ):
        with pytest.raises(ValidationError) as caught:
            call()
        assert caught.value.code in {"bad_int", "bad_money"}

    order = placed_order(seeded, actor)
    line_id = int(order["lines"][0]["id"])
    for entry in (
        receipt(huge, ["GEN-1"]),
        receipt(line_id, ["GEN-1"], quantity=huge),
        receipt(line_id, ["GEN-1"], daily_rate_cents=-huge),
    ):
        with pytest.raises(ValidationError) as caught:
            receive_purchase_order(seeded, actor, int(order["id"]), [entry], "MAIN")
        assert caught.value.code in {"bad_int", "bad_money", "line_not_found"}
    assert asset_count(seeded) == 0


def test_non_string_line_and_receipt_keys_are_typed_refusals(seeded: Store, actor: str) -> None:
    line: dict[Any, Any] = {
        "category_code": "GEN",
        "description": "Generator",
        "quantity": 1,
        "unit_cost_cents": 100,
        7: "surprise",
    }
    with pytest.raises(ValidationError) as caught:
        create_purchase_order(seeded, actor, "ACME", [line])
    assert caught.value.code == "unknown_field"
    assert list_purchase_orders(seeded) == []

    order = placed_order(seeded, actor)
    entry: dict[Any, Any] = receipt(int(order["lines"][0]["id"]), ["GEN-1"])
    entry[7] = "surprise"
    with pytest.raises(ValidationError) as caught:
        receive_purchase_order(seeded, actor, int(order["id"]), [entry], "MAIN")
    assert caught.value.code == "unknown_field"
    assert asset_count(seeded) == 0


class _Offsetless(tzinfo):
    """A tzinfo whose utcoffset is None: naive in effect, local if read."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None


def test_offsetless_tzinfo_instants_are_refused(seeded: Store, actor: str) -> None:
    line = {
        "category_code": "GEN",
        "description": "Generator",
        "quantity": 1,
        "unit_cost_cents": 100,
    }
    with pytest.raises(ValidationError) as expected:
        create_purchase_order(
            seeded,
            actor,
            "ACME",
            [line],
            expected_at=datetime(2026, 2, 1, 9, 0, tzinfo=_Offsetless()),
        )
    assert expected.value.code == "bad_time"
    assert list_purchase_orders(seeded) == []

    order = draft_order(seeded, actor)
    with pytest.raises(ValidationError) as ordered:
        place_purchase_order(
            seeded,
            actor,
            int(order["id"]),
            ordered_at=datetime(2026, 1, 1, 9, 0, tzinfo=_Offsetless()),
        )
    assert ordered.value.code == "bad_time"
    assert get_purchase_order(seeded, int(order["id"]))["status"] == "draft"


def test_absurd_status_filter_is_typed_refusal(seeded: Store, actor: str) -> None:
    with pytest.raises(ValidationError) as caught:
        list_purchase_orders(seeded, status=10**5000)  # type: ignore[arg-type]
    assert caught.value.code == "bad_choice"


def test_non_text_note_and_reason_are_refused(seeded: Store, actor: str) -> None:
    line = {
        "category_code": "GEN",
        "description": "Generator",
        "quantity": 1,
        "unit_cost_cents": 100,
    }
    for bad in (None, 7, ["note"]):
        with pytest.raises(ValidationError) as caught:
            create_purchase_order(seeded, actor, "ACME", [line], note=bad)  # type: ignore[arg-type]
        assert caught.value.code == "bad_text"
    assert list_purchase_orders(seeded) == []

    order = draft_order(seeded, actor)
    for bad in (None, 7, ["reason"]):
        with pytest.raises(ValidationError) as caught:
            cancel_purchase_order(seeded, actor, int(order["id"]), reason=bad)  # type: ignore[arg-type]
        assert caught.value.code == "bad_text"
    assert get_purchase_order(seeded, int(order["id"]))["status"] == "draft"


class _NonTimedeltaTz(tzinfo):
    """A tzinfo whose offset is not a timedelta: broken, must refuse."""

    def utcoffset(self, dt: datetime | None) -> Any:
        return "UTC+1"


def test_broken_tzinfo_instants_are_refused(seeded: Store, actor: str) -> None:
    line = {
        "category_code": "GEN",
        "description": "Generator",
        "quantity": 1,
        "unit_cost_cents": 100,
    }
    for broken in (BrokenTz(), WideTz(), _NonTimedeltaTz()):
        with pytest.raises(ValidationError) as expected:
            create_purchase_order(
                seeded,
                actor,
                "ACME",
                [line],
                expected_at=datetime(2026, 2, 1, 9, 0, tzinfo=broken),
            )
        assert expected.value.code == "bad_time"
    assert list_purchase_orders(seeded) == []

    order = draft_order(seeded, actor)
    for broken in (BrokenTz(), WideTz(), _NonTimedeltaTz()):
        with pytest.raises(ValidationError) as ordered:
            place_purchase_order(
                seeded,
                actor,
                int(order["id"]),
                ordered_at=datetime(2026, 1, 1, 9, 0, tzinfo=broken),
            )
        assert ordered.value.code == "bad_time"
    assert get_purchase_order(seeded, int(order["id"]))["status"] == "draft"
