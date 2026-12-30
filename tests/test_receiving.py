"""Receiving purchase orders: partial and full receipts, refusals, guards.

Split from test_procurement.py; the seeded fixture and order helpers stay
there and are imported so the seeding is defined exactly once.
"""

from __future__ import annotations

import pytest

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
    with pytest.raises(ConflictError) as over:
        receive_purchase_order(
            seeded, actor, po_id, [receipt(gen_line, ["GEN-11", "GEN-12", "GEN-13"])], "MAIN"
        )
    assert over.value.code == "over_receipt"
    # A code already in the fleet poisons the whole receipt.
    with pytest.raises(ConflictError) as duplicate:
        receive_purchase_order(
            seeded,
            actor,
            po_id,
            [receipt(gen_line, ["GEN-11"]), receipt(drill_line, ["GEN-10"])],
            "MAIN",
        )
    assert duplicate.value.code == "duplicate_code"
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
    with pytest.raises(ValidationError) as count:
        receive_purchase_order(
            seeded,
            actor,
            po_id,
            [receipt(gen_line, ["GEN-11"], quantity=2)],
            "MAIN",
        )
    assert count.value.code == "asset_code_count"
    # A line from another order, an unknown depot, a repeated line entry.
    other = placed_order(seeded, actor)
    foreign_line = int(other["lines"][0]["id"])
    with pytest.raises(NotFoundError) as line:
        receive_purchase_order(seeded, actor, po_id, [receipt(foreign_line, ["GEN-11"])], "MAIN")
    assert line.value.code == "line_not_found"
    with pytest.raises(NotFoundError) as depot:
        receive_purchase_order(seeded, actor, po_id, [receipt(gen_line, ["GEN-11"])], "NOPE")
    assert depot.value.code == "depot_not_found"
    with pytest.raises(ValidationError) as repeated:
        receive_purchase_order(
            seeded,
            actor,
            po_id,
            [receipt(gen_line, ["GEN-11"]), receipt(gen_line, ["GEN-12"])],
            "MAIN",
        )
    assert repeated.value.code == "duplicate_receipt_line"
    with pytest.raises(ValidationError) as empty:
        receive_purchase_order(seeded, actor, po_id, [], "MAIN")
    assert empty.value.code == "empty_receipt"

    # Nothing from any refused receipt landed.
    assert asset_count(seeded) == 1
    current = get_purchase_order(seeded, po_id)
    assert current["status"] == "partially_received"
    assert [entry["received_quantity"] for entry in current["lines"]] == [1, 0]


def test_receive_requires_placed_order_and_active_depot(seeded: Store, actor: str) -> None:
    draft = draft_order(seeded, actor)
    line_id = int(draft["lines"][0]["id"])
    with pytest.raises(StateError) as unplaced:
        receive_purchase_order(
            seeded, actor, int(draft["id"]), [receipt(line_id, ["GEN-10"])], "MAIN"
        )
    assert unplaced.value.code == "bad_transition"

    add_depot(seeded, actor, "OLD", "Old depot")
    seeded.connection.execute("UPDATE depots SET active = 0 WHERE code = 'OLD'")
    placed = placed_order(seeded, actor)
    placed_line = int(placed["lines"][0]["id"])
    with pytest.raises(StateError) as depot:
        receive_purchase_order(
            seeded, actor, int(placed["id"]), [receipt(placed_line, ["GEN-10"])], "OLD"
        )
    assert depot.value.code == "depot_inactive"
    assert asset_count(seeded) == 0


def test_huge_receipt_money_is_typed_refusal(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    line_id = int(order["lines"][0]["id"])
    for field in ("daily_rate_cents", "deposit_cents", "replacement_cents"):
        with pytest.raises(ValidationError) as caught:
            receive_purchase_order(
                seeded,
                actor,
                int(order["id"]),
                [receipt(line_id, ["GEN-1"], **{field: 10**30})],
                "MAIN",
            )
        assert caught.value.code == "bad_money"
    assert asset_count(seeded) == 0


def test_receipt_count_is_capped(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    line_id = int(order["lines"][0]["id"])
    with pytest.raises(ValidationError) as caught:
        receive_purchase_order(
            seeded, actor, int(order["id"]), [receipt(line_id, ["G-1"])] * 1001, "MAIN"
        )
    assert caught.value.code == "too_many_receipts"
    assert asset_count(seeded) == 0


def test_received_asset_name_matches_registry_cap(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    line_id = int(order["lines"][0]["id"])
    with pytest.raises(ValidationError) as caught:
        receive_purchase_order(
            seeded, actor, int(order["id"]), [receipt(line_id, ["GEN-1"], name="x" * 201)], "MAIN"
        )
    assert caught.value.code == "too_long"
    assert asset_count(seeded) == 0
    assert get_purchase_order(seeded, int(order["id"]))["status"] == "placed"

    received = receive_purchase_order(
        seeded, actor, int(order["id"]), [receipt(line_id, ["GEN-1"], name="x" * 200)], "MAIN"
    )
    assert received["received_asset_codes"] == ["GEN-1"]
    assert get_asset(seeded, "GEN-1")["name"] == "x" * 200
