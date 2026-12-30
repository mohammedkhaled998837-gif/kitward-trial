"""Asset revenue trend reading: trend, decoration and reason flags."""

from __future__ import annotations

from kitward.trend_support import decorate_series_fn as _decorate_fn
from kitward.trend_support import money_reasons_fn as _reasons_fn
from kitward.trend_support import rates_fn as _rates_fn
from kitward.trend_support import series_trend_fn as _series_trend_fn

__all__ = ["decorate", "reasons", "trend"]


trend = _series_trend_fn(
    value_key="net_revenue_cents",
    count_key="charge_count",
    label="net",
    annualised_key="annualised_run_rate_cents",
)


decorate = _decorate_fn(
    "net_revenue_cents",
    "net",
    _rates_fn("credit_rate_percent=credits_cents/gross_revenue_cents"),
)


reasons = _reasons_fn(
    ("charge_count", None, "declining_revenue", "no_revenue"),
    lambda e: (
        (
            int(e["gross_revenue_cents"]) > 0
            and int(e["credits_cents"]) * 10 > int(e["gross_revenue_cents"]),
            "credits_heavy",
        ),
    ),
    "revenue_after_retirement",
)
