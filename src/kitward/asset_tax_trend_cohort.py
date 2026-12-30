"""Asset tax trend cohort loading: monthly shares and reconciliation."""

from __future__ import annotations

from typing import Any

from kitward.money import percent_of
from kitward.store import Store
from kitward.trend_support import SplitAggregate as _SplitAggregate
from kitward.trend_support import blank_month_fn as _blank_month_fn

KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
TAXABLE = frozenset(KINDS[:-1])
SUM_KEYS = (
    "gross_taxable_cents",
    "taxable_adjustments_cents",
    "net_taxable_cents",
    "taxable_base_cents",
    "non_taxable_cents",
    "charges_total_cents",
    "tax_cents",
    "total_with_tax_cents",
    "charge_count",
    "taxable_charge_count",
    "non_taxable_charge_count",
    "positive_count",
    "negative_count",
    "zero_count",
)


blank_month = _blank_month_fn(SUM_KEYS, ("rental_count", "customer_count"))


def add_share(cell: dict[str, Any], kind: str, share: int) -> None:
    """One charge share into a month cell, before base/tax derivation."""
    if share > 0:
        cell["positive_count"] += 1
    elif share < 0:
        cell["negative_count"] += 1
    else:
        cell["zero_count"] += 1
    if kind in TAXABLE:
        if share > 0:
            cell["gross_taxable_cents"] += share
        elif share < 0:
            cell["taxable_adjustments_cents"] += share
        cell["net_taxable_cents"] += share
        cell["taxable_charge_count"] += 1
    else:
        cell["non_taxable_cents"] += share
        cell["non_taxable_charge_count"] += 1
    cell["charges_total_cents"] += share
    cell["charge_count"] += 1


def finalise(cell: dict[str, Any], tax_percent: int) -> None:
    """Floor the base at zero and model tax for one bucket-month."""
    cell["taxable_base_cents"] = max(int(cell["net_taxable_cents"]), 0)
    cell["tax_cents"] = percent_of(int(cell["taxable_base_cents"]), tax_percent)
    cell["total_with_tax_cents"] = int(cell["charges_total_cents"]) + int(cell["tax_cents"])


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    scope_ids: set[int],
    tax_percent: int,
) -> dict[str, Any]:
    """Per-asset monthly tax shares in scope, plus reconciliation.

    Two set-based queries (charges, their lines ordered depot then
    asset code); shares outside the scope and line-less charges
    totalled beside, each bucket-month floored and taxed on its own
    so the three parts sum to the window exactly.
    """
    # Out-of-scope and line-less shares floor in their own
    # asset-month / rental-month cells, so window tax never depends
    # on which assets a filter happens to scope in.
    split = _SplitAggregate(
        segments,
        blank_month,
        SUM_KEYS,
        scope_ids=scope_ids,
        track_customers=True,
        kind_keys=KINDS,
        count_kinds=True,
        cellular_buckets=True,
    )
    split.feed_charges(store, start_text, end_text, add_share)
    split.finish()
    for cell in (
        *split.monthly.values(),
        *split.stray_cells.values(),
        *split.outside_cells.values(),
    ):
        finalise(cell, tax_percent)
    split.fold_cells()
    # Window base and tax are sums of the floored, rounded cells,
    # never a fresh floor of the window net.
    for key in ("taxable_base_cents", "tax_cents"):
        split.window[key] = (
            sum(int(cell[key]) for cell in split.monthly.values())
            + sum(int(cell[key]) for cell in split.unattributed.values())
            + split.outside[key]
        )
    split.window["total_with_tax_cents"] = (
        split.window["charges_total_cents"] + split.window["tax_cents"]
    )
    return split.result("kinds", "kind_counts")
