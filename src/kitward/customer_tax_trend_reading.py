"""Customer tax trend reading: trend, decoration and reason flags."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_charge_trend import _trend as _series_trend
from kitward.scoped_trend_support import money_decorate_fn, money_reasons, renamed_trend_fn

DIRECTIONS = ("growing", "stable", "declining", "insufficient_data")

__all__ = ["DIRECTIONS", "decorate", "reasons", "trend"]


# Slope, direction, momentum and streaks for monthly tax.
trend = renamed_trend_fn("tax_cents", "charge_count", "tax", _series_trend)


# Cumulative tax, change, rates and trailing average per month.
decorate = money_decorate_fn(
    "tax",
    (
        ("effective_tax_rate_percent", None, "taxable_base_cents"),
        ("taxable_share_percent", "net_taxable_cents", "charges_total_cents"),
        ("non_taxable_share_percent", "non_taxable_cents", "charges_total_cents"),
        ("average_tax_per_taxable_charge_cents", None, "taxable_charge_count"),
    ),
)


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    return money_reasons(
        entry,
        ("tax_growing", "tax_declining", "charge_count", "no_charges"),
        (int(entry["net_taxable_cents"]) < 0, "credits_exceed_taxable"),
        (int(entry["taxable_adjustments_cents"]) < 0, "taxable_adjustments_present"),
        (int(entry["non_taxable_cents"]) != 0, "non_taxable_present"),
        (bool(entry["charge_count"]) and not entry["tax_cents"], "zero_tax"),
        (bool(entry["blocked"]) and bool(entry["charge_count"]), "blocked_customer"),
    )
