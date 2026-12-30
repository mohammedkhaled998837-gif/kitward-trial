"""Asset tax trend reading: trend, decoration and reason flags."""

from __future__ import annotations

from kitward.trend_support import decorate_series_fn as _decorate_fn
from kitward.trend_support import money_reasons_fn as _reasons_fn
from kitward.trend_support import rates_fn as _rates_fn
from kitward.trend_support import series_trend_fn as _series_trend_fn

__all__ = ["decorate", "reasons", "trend"]


trend = _series_trend_fn(value_key="tax_cents", count_key="charge_count", label="tax")


_rates = _rates_fn(
    "effective_tax_rate_percent=@/taxable_base_cents",
    "tax_share_of_charges_percent=@/charges_total_cents",
    "non_taxable_share_percent=non_taxable_cents/charges_total_cents",
    "adjustment_rate_percent=-taxable_adjustments_cents/gross_taxable_cents",
    "average_tax_per_taxable_charge_cents=@/#taxable_charge_count",
)


decorate = _decorate_fn("tax_cents", "tax", _rates)


reasons = _reasons_fn(
    ("charge_count", "tax_growing", "tax_declining", "no_charges"),
    lambda e: (
        (bool(e["charge_count"]) and not e["tax_cents"], "no_tax_due"),
        (int(e["taxable_adjustments_cents"]) < 0, "adjustments_present"),
        (bool(e["non_taxable_charge_count"]), "non_taxable_present"),
        (any(int(m["net_taxable_cents"]) < 0 for m in e["months"]), "base_floored"),
    ),
    "charges_after_retirement",
)
