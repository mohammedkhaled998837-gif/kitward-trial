"""Asset invoice trend reading: trend, decoration and reason flags."""

from __future__ import annotations

from kitward.trend_support import decorate_series_fn as _decorate_fn
from kitward.trend_support import money_reasons_fn as _reasons_fn
from kitward.trend_support import rates_fn as _rates_fn
from kitward.trend_support import series_trend_fn as _series_trend_fn

__all__ = ["decorate", "reasons", "trend"]


trend = _series_trend_fn(value_key="total_cents", count_key="invoice_count", label="total")


_rates = _rates_fn(
    "collection_rate_percent=payments_applied_cents/@",
    "balance_share_percent=balance_due_cents/@",
    "tax_share_percent=tax_cents/@",
    "average_invoice_total_cents=@/#invoice_count",
)


decorate = _decorate_fn("total_cents", "total", _rates)


reasons = _reasons_fn(
    ("invoice_count", "invoicing_growing", "invoicing_declining", "no_invoices"),
    lambda e: (
        (int(e["balance_due_cents"]) > 0, "unpaid_balance"),
        (int(e["balance_due_cents"]) < 0, "overpaid"),
        (int(e["adjustments_cents"]) < 0, "credits_present"),
        (int(e["deposit_remaining_cents"]) > 0, "custody_remaining"),
    ),
    "invoices_after_retirement",
)
