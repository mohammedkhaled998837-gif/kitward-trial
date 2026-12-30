"""Asset payment trend reading: slope, decoration and flags."""

from __future__ import annotations

from kitward.trend_support import decorate_series_fn as _decorate_fn
from kitward.trend_support import money_reasons_fn as _reasons_fn
from kitward.trend_support import rates_fn as _rates_fn
from kitward.trend_support import series_trend_fn as _series_trend_fn

trend = _series_trend_fn(
    value_key="net_cash_cents",
    count_key="settlement_count",
    label="net_cash",
    annualised_key="annualised_run_rate_cents",
)


decorate = _decorate_fn(
    "net_cash_cents",
    "net_cash",
    _rates_fn("refund_rate_percent=refunds_cents/payments_cents"),
)


reasons = _reasons_fn(
    ("settlement_count", None, "declining_cash", "no_cash_collected"),
    lambda e: (
        (
            int(e["payments_cents"]) > 0
            and int(e["refunds_cents"]) * 10 > int(e["payments_cents"]),
            "refunds_heavy",
        ),
        (bool(e["writeoff_cents"]), "writeoffs_present"),
    ),
    "cash_after_retirement",
)
