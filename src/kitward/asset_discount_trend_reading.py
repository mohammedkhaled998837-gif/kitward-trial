"""Asset discount trend reading: trend, decoration and reason flags."""

from __future__ import annotations

from kitward.trend_support import decorate_series_fn as _decorate_fn
from kitward.trend_support import money_reasons_fn as _reasons_fn
from kitward.trend_support import rates_fn as _rates_fn
from kitward.trend_support import series_trend_fn as _series_trend_fn

__all__ = ["decorate", "reasons", "trend"]


trend = _series_trend_fn(
    value_key="discount_cents", count_key="reservation_count", label="discount"
)


_rates = _rates_fn(
    "discount_percent=@/list_cents",
    "gross_discount_percent=gross_discount_cents/list_cents",
    "quoted_share_of_list_percent=quoted_cents/list_cents",
    "average_discount_per_reservation_cents=@/#reservation_count",
    "discount_per_line_day_cents=@/#line_days",
    "conversion_percent=converted_count/reservation_count",
)


decorate = _decorate_fn("discount_cents", "discount", _rates)


reasons = _reasons_fn(
    ("reservation_count", "discount_growing", "discount_declining", "no_reservations"),
    lambda e: (
        (bool(e["deep_count"]), "deep_discounts_present"),
        (bool(e["extreme_count"]), "extreme_discounts_present"),
        (bool(e["premium_count"]), "premium_present"),
        (bool(e["no_list_count"]), "no_list_present"),
        (
            int(e["reservation_count"]) >= 3
            and int(e["converted_count"]) * 2 < int(e["reservation_count"]),
            "low_conversion",
        ),
    ),
    "discounts_after_retirement",
    after_key="gross_discount_cents",
)
