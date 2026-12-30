"""Customer booking trend reading: figures, trend and flags."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import _percent, _rounded, _slope
from kitward.category_demand_trend import _trend as _demand_trend
from kitward.customer_booking_trend_cohort import STATUSES
from kitward.customer_booking_trend_cohort import blank as _blank
from kitward.scoped_trend_support import series_reason_flags

THIRTY_DAYS = 30 * 86400


def figures(bucket: Mapping[str, Any]) -> dict[str, Any]:
    """Presentation figures for one aggregate bucket."""
    bookings = int(bucket["bookings"])
    converted = int(bucket["confirmed"]) + int(bucket["fulfilled"])
    lost = int(bucket["cancelled"]) + int(bucket["expired"])

    def average(total: int, scale: int = 1, places: str = "0.01") -> float | None:
        return _rounded(Fraction(total, scale * bookings), places) if bookings else None

    result: dict[str, Any] = dict(
        bookings=bookings,
        converted=converted,
        lost=lost,
        conversion_percent=_percent(converted, bookings),
        lost_percent=_percent(lost, bookings),
    )
    result.update(
        quoted_cents=int(bucket["quoted_cents"]),
        converted_quoted_cents=int(bucket["converted_quoted_cents"]),
        deposit_cents=int(bucket["deposit_cents"]),
        lines=int(bucket["lines"]),
        assets=len(bucket["assets"]),
        average_quoted_cents=average(int(bucket["quoted_cents"])),
        average_lead_days=average(int(bucket["lead_seconds"]), 86400, "0.0001"),
        short_lead_bookings=int(bucket["short_lead_bookings"]),
        average_duration_days=average(int(bucket["duration_seconds"]), 86400, "0.0001"),
        line_days=_rounded(Fraction(int(bucket["line_seconds"]), 86400), "0.0001"),
    )
    result.update({status: int(bucket[status]) for status in STATUSES})
    return result


def sum_buckets(buckets: list[dict[str, Any]]) -> dict[str, Any]:
    total = _blank()
    for bucket in buckets:
        for key in total:
            if key == "assets":
                total[key].update(bucket[key])
            elif key == "last_created":
                if bucket[key] is not None and (total[key] is None or bucket[key] > total[key]):
                    total[key] = bucket[key]
            else:
                total[key] += bucket[key]
    return total


def trend(
    counts: list[int],
    quoted: list[int],
    exposure: list[int],
    fleet_counts: list[int],
    labels: list[str],
    buckets: list[dict[str, Any]],
) -> dict[str, Any]:
    """Booking-rate trend; direction/halves/momentum reuse demand machinery."""
    raw = _demand_trend(counts, exposure, fleet_counts, labels)
    rates = [Fraction(c * THIRTY_DAYS, s) for c, s in zip(counts, exposure, strict=True)]
    quoted_rates = [Fraction(c * THIRTY_DAYS, s) for c, s in zip(quoted, exposure, strict=True)]
    mean_rate = Fraction(sum(counts) * THIRTY_DAYS, sum(exposure)) if exposure else Fraction(0)
    slope = _slope(rates)[0] if rates else Fraction(0)
    quoted_slope = _slope(quoted_rates)[0] if rates else Fraction(0)
    half = len(counts) // 2

    def conversion_over(positions: list[int]) -> Fraction | None:
        placed = sum(counts[p] for p in positions)
        if not positions or placed <= 0:
            return None
        converted = sum(
            int(buckets[p]["confirmed"]) + int(buckets[p]["fulfilled"]) for p in positions
        )
        return Fraction(converted * 100, placed)

    first = conversion_over(list(range(half)))
    second = conversion_over(list(range(len(counts) - half, len(counts))))
    direction = "no_bookings" if raw["direction"] == "no_demand" else raw["direction"]
    result: dict[str, Any] = dict(
        mean_bookings_per_30_days=_rounded(mean_rate, "0.0001"),
        slope_bookings_per_month=_rounded(slope, "0.0001"),
        slope_percent_of_mean=raw["slope_percent_of_mean"],
        quoted_slope_cents_per_month=_rounded(quoted_slope),
        direction=direction,
        active_months=raw["active_months"],
        longest_active_streak=raw["longest_active_streak"],
        longest_silent_streak=raw["longest_silent_streak"],
    )
    result.update(
        half_rate_change_percent=raw["half_rate_change_percent"],
        first_half_share_percent=raw["first_half_share_percent"],
        second_half_share_percent=raw["second_half_share_percent"],
        share_shift_points=raw["share_shift_points"],
        first_half_conversion_percent=_rounded(first) if first is not None else None,
        second_half_conversion_percent=_rounded(second) if second is not None else None,
        conversion_shift_points=(
            _rounded(second - first) if first is not None and second is not None else None
        ),
        recent_momentum_percent=raw["recent_momentum_percent"],
        coefficient_of_variation_percent=raw["coefficient_of_variation_percent"],
        peak_month=raw["peak_month"],
        trough_month=raw["trough_month"],
        _exact_slope_share=raw["_exact_slope_share"],
        _exact_share_shift=raw["_exact_share_shift"],
    )
    return result


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one customer's trend figures."""
    direction = str(entry["direction"])
    if direction == "no_bookings":
        return ["blocked_customer", "no_bookings"] if entry["blocked"] else ["no_bookings"]
    share = entry["share_percent"]
    lost, conversion = entry["lost_percent"], entry["conversion_percent"]
    flags = ["blocked_customer"] if entry["blocked"] else []
    return flags + series_reason_flags(
        entry,
        growing_name="bookings_growing",
        declining_name="bookings_declining",
        before_sparse=((share is not None and share >= 50, "majority_of_bookings"),),
        after_sparse=(
            (lost is not None and lost >= 50, "high_cancellation"),
            (int(entry["converted"]) == 0, "no_conversion"),
            (conversion is not None and 0 < conversion < 50, "low_conversion"),
            (int(entry["draft"]) * 2 >= int(entry["bookings"]), "draft_heavy"),
        ),
    )
