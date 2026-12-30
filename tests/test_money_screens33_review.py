"""Review of money-screens33: the case-variant code door in the other kinds.

Hand figures, worked before running. The screens33 fix closed the
case-variant second account for customer, asset, depot, category and
kit through the one ``check_duplicate``. The same door stood open for
the other four registered codes, each splitting one identity in two:

- vendor ``SUP-1`` (lead 14 days) beside ``sup-1`` (lead 0): purchase
  orders and what is owed the supplier split across two rows.
- operator ``ADA`` (viewer) beside ``ada`` (admin): one person, two
  audit identities, the variant carrying the stronger role.
- consumable ``FUEL-1`` at 5.00 with 10 on the shelf beside
  ``fuel-1`` at 0.01 with 99: counter sales split price and stock.
- spare part ``BELT-1``, 3 at 20.00 cost (60.00 on the shelf),
  beside ``belt-1``, 50 at 0.01: stock value splits.

Each variant must refuse ``duplicate_code`` naming the stored code,
write zero rows, and leave the one row's figures standing; a truly
new code (``SUP-2``, ``GRACE``, ``OIL-1``, ``CHAIN-1``) still
registers.
"""

from __future__ import annotations

import pytest

from conftest import raises_code
from kitward.consumables import add_consumable, list_consumables
from kitward.errors import ConflictError
from kitward.operators import create_operator, list_operators
from kitward.spare_parts import add_spare_part, list_spare_parts
from kitward.store import Store
from kitward.vendors import create_vendor, list_vendors


def test_case_variant_code_refused_for_every_registered_kind(store: Store, actor: str) -> None:
    create_vendor(store, actor, "SUP-1", "Supplier", lead_time_days=14)
    create_operator(store, actor, "ADA", "Ada", role="viewer")
    add_consumable(store, actor, "FUEL-1", "Fuel", price_cents=500, stock_qty=10)
    add_spare_part(store, actor, "BELT-1", "Belt", stock=3, unit_cost_cents=2000)

    with raises_code(ConflictError, "duplicate_code") as vendor_raised:
        create_vendor(store, actor, "sup-1", "Supplier Two", lead_time_days=0)
    assert "'SUP-1'" in vendor_raised.value.message
    with raises_code(ConflictError, "duplicate_code") as operator_raised:
        create_operator(store, actor, "ada", "Ada Two", role="admin")
    assert "'ADA'" in operator_raised.value.message
    with raises_code(ConflictError, "duplicate_code") as consumable_raised:
        add_consumable(store, actor, "fuel-1", "Fuel Two", price_cents=1, stock_qty=99)
    assert "'FUEL-1'" in consumable_raised.value.message
    with raises_code(ConflictError, "duplicate_code") as part_raised:
        add_spare_part(store, actor, "belt-1", "Belt Two", stock=50, unit_cost_cents=1)
    assert "'BELT-1'" in part_raised.value.message

    # Zero rows from the refusals; the one row of each kind stands.
    vendors = list_vendors(store, include_inactive=True)
    assert [(row["code"], row["lead_time_days"]) for row in vendors] == [("SUP-1", 14)]
    operators = list_operators(store, include_inactive=True)
    assert [(row["code"], row["role"]) for row in operators] == [("ADA", "viewer")]
    consumables = list_consumables(store, include_inactive=True)
    assert [(row["code"], row["price_cents"], row["stock_qty"]) for row in consumables] == [
        ("FUEL-1", 500, 10)
    ]
    parts = list_spare_parts(store)
    assert [(row["code"], row["stock"], row["stock_value_cents"]) for row in parts] == [
        ("BELT-1", 3, 6000)
    ]

    # A truly new code of each kind still registers.
    create_vendor(store, actor, "SUP-2", "Second Supplier", lead_time_days=7)
    create_operator(store, actor, "GRACE", "Grace", role="operator")
    add_consumable(store, actor, "OIL-1", "Oil", price_cents=750, stock_qty=4)
    add_spare_part(store, actor, "CHAIN-1", "Chain", stock=2, unit_cost_cents=1500)
    assert [row["code"] for row in list_vendors(store, include_inactive=True)] == [
        "SUP-1",
        "SUP-2",
    ]
    assert [row["code"] for row in list_operators(store, include_inactive=True)] == [
        "ADA",
        "GRACE",
    ]
    assert [row["code"] for row in list_consumables(store, include_inactive=True)] == [
        "FUEL-1",
        "OIL-1",
    ]
    assert [row["code"] for row in list_spare_parts(store)] == ["BELT-1", "CHAIN-1"]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
