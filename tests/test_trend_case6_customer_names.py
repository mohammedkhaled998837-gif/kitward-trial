"""Case 6: a chosen customer never sees another customer's name.

Hand numbers: CUST-1 rents for 100.00 in January 2026 and returns
clean; CUST-2 rents for 300.00 in January and 300.00 in February
and returns damaged in January (damage charge 50.00).  Fleet
revenue is 700.00 and CUST-2 is top customer by net and gross in
the totals and in both fleet months; CUST-2 is also the top damage
customer.  Choosing CUST-1 must mask every one of those names to
None while every amount stays the fleet amount; choosing CUST-2
keeps its own name; no choice changes nothing.
"""

from __future__ import annotations

from datetime import datetime, timezone

from conftest import (
    ensure_depot_category,
    insert_asset,
    insert_charge,
    insert_customer,
    insert_returned_rental,
)
from kitward.store import Store
from kitward.trend.metrics.damage import customer_damage_trend_report
from kitward.trend.metrics.profit import customer_profit_trend_report
from kitward.trend.metrics.revenue import revenue_trend_report

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 3, 1, tzinfo=timezone.utc)


def _seed(store: Store) -> None:
    depot, category = ensure_depot_category(store)
    asset = insert_asset(store, "GEN-1", depot, category)
    cust1 = insert_customer(store, "CUST-1")
    cust2 = insert_customer(store, "CUST-2")
    insert_returned_rental(
        store,
        1,
        cust1,
        [asset],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 1, "rental", 10000, "2026-01-05T09:00:00Z")
    insert_returned_rental(
        store,
        2,
        cust2,
        [asset],
        checked_out_at="2026-01-03T09:00:00Z",
        due_at="2026-01-10T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 2, "rental", 30000, "2026-01-05T09:00:00Z")
    insert_charge(store, 2, "damage", 5000, "2026-01-10T09:00:00Z")
    insert_returned_rental(
        store,
        3,
        cust2,
        [asset],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 3, "rental", 30000, "2026-02-05T09:00:00Z")


def test_revenue_chosen_customer_masks_other_names(store: Store) -> None:
    _seed(store)
    whole = revenue_trend_report(store, START, END)
    assert whole["totals"]["net_cents"] == 75000
    assert whole["totals"]["top_customer"] == "CUST-2"
    assert whole["totals"]["top_gross_customer"] == "CUST-2"
    assert [m["top_gross_customer"] for m in whole["fleet_months"]] == ["CUST-2", "CUST-2"]

    chosen = revenue_trend_report(store, START, END, customer_code="CUST-1")
    assert [row["customer_code"] for row in chosen["customers"]] == ["CUST-1"]
    assert chosen["totals"]["net_cents"] == 75000
    assert chosen["totals"]["top_customer"] is None
    assert chosen["totals"]["top_gross_customer"] is None
    assert [m["top_gross_customer"] for m in chosen["fleet_months"]] == [None, None]
    assert [m["net_cents"] for m in chosen["fleet_months"]] == [45000, 30000]

    own = revenue_trend_report(store, START, END, customer_code="CUST-2")
    assert own["totals"]["top_customer"] == "CUST-2"
    assert own["totals"]["top_gross_customer"] == "CUST-2"
    assert [m["top_gross_customer"] for m in own["fleet_months"]] == ["CUST-2", "CUST-2"]


def test_damage_chosen_customer_masks_other_names(store: Store) -> None:
    _seed(store)
    whole = customer_damage_trend_report(store, START, END)
    assert whole["totals"]["damage_net_cents"] == 5000
    assert whole["totals"]["top_damage_customer"] == "CUST-2"

    chosen = customer_damage_trend_report(store, START, END, customer_code="CUST-1")
    assert [row["customer_code"] for row in chosen["customers"]] == ["CUST-1"]
    assert chosen["totals"]["damage_net_cents"] == 5000
    assert chosen["totals"]["top_damage_customer"] is None
    assert chosen["totals"]["fastest_worsening_customer"] in (None, "CUST-1")
    assert chosen["totals"]["most_improving_customer"] in (None, "CUST-1")

    own = customer_damage_trend_report(store, START, END, customer_code="CUST-2")
    assert own["totals"]["top_damage_customer"] == "CUST-2"


def test_profit_chosen_customer_names_no_other(store: Store) -> None:
    _seed(store)
    whole = customer_profit_trend_report(store, START, END)
    chosen = customer_profit_trend_report(store, START, END, customer_code="CUST-1")
    assert [row["customer_code"] for row in chosen["customers"]] == ["CUST-1"]
    assert chosen["totals"] == whole["totals"]
    assert chosen["months"] == whole["months"]
    named = [
        value
        for section in (chosen["totals"], *chosen["months"])
        for value in section.values()
        if value == "CUST-2"
    ]
    assert named == []
