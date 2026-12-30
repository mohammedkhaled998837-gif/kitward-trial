"""Receiving purchase orders: partial and full receipts, refusals, guards.

Split from test_procurement.py; the seeded fixture and order helpers stay
there and are imported so the seeding is defined exactly once.
"""

from __future__ import annotations

import pytest

from conftest import raises_code
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.procurement import get_purchase_order
from kitward.receiving import receive_purchase_order
from kitward.registry import add_depot, get_asset
from kitward.store import Store
from test_procurement import asset_count, draft_order, placed_order, receipt, seeded

__all__ = ["seeded"]


def test_partial_then_full_receipt_creates_assets(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    gen_line, drill_line = (int(line["id"]) for line in order["lines"])

    partial = receive_purchase_order(
        seeded, actor, int(order["id"]), [receipt(gen_line, ["GEN-10", "GEN-11"])], "MAIN"
    )
    assert partial["status"] == "partially_received"
    assert partial["received_asset_codes"] == ["GEN-10", "GEN-11"]
    assert partial["received_cents"] == 500_000
    assert partial["outstanding_cents"] == 330_100
    assert partial["lines"][0]["received_quantity"] == 2
    assert partial["lines"][0]["outstanding_quantity"] == 1

    asset = get_asset(seeded, "GEN-10")
    assert asset["status"] == "available"
    assert asset["depot_code"] == "MAIN"
    assert asset["category_code"] == "GEN"
    assert asset["name"] == "Generator 10kVA"
    assert asset["daily_rate_cents"] == 12_000
    assert asset["deposit_cents"] == 50_000
    # Replacement defaults to what was paid: the line's unit cost.
    assert asset["replacement_cents"] == 250_000

    complete = receive_purchase_order(
        seeded,
        actor,
        int(order["id"]),
        [
            receipt(gen_line, ["GEN-12"]),
            receipt(
                drill_line,
                ["DRILL-10", "DRILL-11"],
                daily_rate_cents=3_000,
                deposit_cents=10_000,
                replacement_cents=45_000,
                name="Rotary drill SDS",
            ),
        ],
        "MAIN",
    )
    assert complete["status"] == "received"
    assert complete["received_cents"] == 830_100
    assert complete["outstanding_cents"] == 0
    drill = get_asset(seeded, "DRILL-10")
    assert drill["name"] == "Rotary drill SDS"
    assert drill["replacement_cents"] == 45_000
    assert asset_count(seeded) == 5

    with pytest.raises(StateError):
        receive_purchase_order(
            seeded, actor, int(order["id"]), [receipt(gen_line, ["GEN-13"])], "MAIN"
        )


def test_receipt_refusals_are_atomic(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    gen_line, drill_line = (int(line["id"]) for line in order["lines"])
    po_id = int(order["id"])
    receive_purchase_order(seeded, actor, po_id, [receipt(gen_line, ["GEN-10"])], "MAIN")
    assert asset_count(seeded) == 1

    # Over-receiving a line: 2 remain, 3 offered.
    with raises_code(ConflictError, "over_receipt"):
        receive_purchase_order(
            seeded, actor, po_id, [receipt(gen_line, ["GEN-11", "GEN-12", "GEN-13"])], "MAIN"
        )
    # A code already in the fleet poisons the whole receipt.
    with raises_code(ConflictError, "duplicate_code"):
        receive_purchase_order(
            seeded,
            actor,
            po_id,
            [receipt(gen_line, ["GEN-11"]), receipt(drill_line, ["GEN-10"])],
            "MAIN",
        )
    # The same new code twice in one receipt.
    with pytest.raises(ConflictError):
        receive_purchase_order(
            seeded,
            actor,
            po_id,
            [receipt(gen_line, ["GEN-11"]), receipt(drill_line, ["GEN-11"])],
            "MAIN",
        )
    # Quantity and named codes must agree.
    with raises_code(ValidationError, "asset_code_count"):
        receive_purchase_order(
            seeded, actor, po_id, [receipt(gen_line, ["GEN-11"], quantity=2)], "MAIN"
        )
    # A line from another order, an unknown depot, a repeated line entry.
    other = placed_order(seeded, actor)
    foreign_line = int(other["lines"][0]["id"])
    with raises_code(NotFoundError, "line_not_found"):
        receive_purchase_order(seeded, actor, po_id, [receipt(foreign_line, ["GEN-11"])], "MAIN")
    with raises_code(NotFoundError, "depot_not_found"):
        receive_purchase_order(seeded, actor, po_id, [receipt(gen_line, ["GEN-11"])], "NOPE")
    with raises_code(ValidationError, "duplicate_receipt_line"):
        receive_purchase_order(
            seeded,
            actor,
            po_id,
            [receipt(gen_line, ["GEN-11"]), receipt(gen_line, ["GEN-12"])],
            "MAIN",
        )
    with raises_code(ValidationError, "empty_receipt"):
        receive_purchase_order(seeded, actor, po_id, [], "MAIN")

    # Nothing from any refused receipt landed.
    assert asset_count(seeded) == 1
    current = get_purchase_order(seeded, po_id)
    assert current["status"] == "partially_received"
    assert [entry["received_quantity"] for entry in current["lines"]] == [1, 0]


def test_receive_requires_placed_order_and_active_depot(seeded: Store, actor: str) -> None:
    draft = draft_order(seeded, actor)
    line_id = int(draft["lines"][0]["id"])
    with raises_code(StateError, "bad_transition"):
        receive_purchase_order(
            seeded, actor, int(draft["id"]), [receipt(line_id, ["GEN-10"])], "MAIN"
        )

    add_depot(seeded, actor, "OLD", "Old depot")
    seeded.connection.execute("UPDATE depots SET active = 0 WHERE code = 'OLD'")
    placed = placed_order(seeded, actor)
    placed_line = int(placed["lines"][0]["id"])
    with raises_code(StateError, "depot_inactive"):
        receive_purchase_order(
            seeded, actor, int(placed["id"]), [receipt(placed_line, ["GEN-10"])], "OLD"
        )
    assert asset_count(seeded) == 0


def test_huge_receipt_money_is_typed_refusal(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    line_id = int(order["lines"][0]["id"])
    for field in ("daily_rate_cents", "deposit_cents", "replacement_cents"):
        with raises_code(ValidationError, "bad_money"):
            receive_purchase_order(
                seeded,
                actor,
                int(order["id"]),
                [receipt(line_id, ["GEN-1"], **{field: 10**30})],
                "MAIN",
            )
    assert asset_count(seeded) == 0


def test_receipt_count_is_capped(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    line_id = int(order["lines"][0]["id"])
    with raises_code(ValidationError, "too_many_receipts"):
        receive_purchase_order(
            seeded, actor, int(order["id"]), [receipt(line_id, ["G-1"])] * 1001, "MAIN"
        )
    assert asset_count(seeded) == 0


def test_received_asset_name_matches_registry_cap(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    line_id = int(order["lines"][0]["id"])
    with raises_code(ValidationError, "too_long"):
        receive_purchase_order(
            seeded, actor, int(order["id"]), [receipt(line_id, ["GEN-1"], name="x" * 201)], "MAIN"
        )
    assert asset_count(seeded) == 0
    assert get_purchase_order(seeded, int(order["id"]))["status"] == "placed"

    received = receive_purchase_order(
        seeded, actor, int(order["id"]), [receipt(line_id, ["GEN-1"], name="x" * 200)], "MAIN"
    )
    assert received["received_asset_codes"] == ["GEN-1"]
    assert get_asset(seeded, "GEN-1")["name"] == "x" * 200
