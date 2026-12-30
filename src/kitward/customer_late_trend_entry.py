"""Customer late trend entries: cohort accumulation and shaping."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import _percent, _rounded
from kitward.customer_late_trend_reading import reasons as _reasons
from kitward.customer_late_trend_reading import trend as _trend
from kitward.scoped_trend_support import blank_series_fn

SERIES_KEYS = (
    "returns",
    "late",
    "within_grace",
    "early",
    "late_days",
    "late_seconds",
    "charged",
    "expected",
)


blank = blank_series_fn(SERIES_KEYS)


def accumulate(
    entries: Sequence[Mapping[str, Any]],
    month_index: Mapping[tuple[int, int], int],
    count: int,
) -> tuple[dict[str, dict[str, list[int]]], dict[str, list[int]], dict[str, int]]:
    """Per-customer monthly series from the returned-rental cohort."""
    by_customer: dict[str, dict[str, list[int]]] = {}
    late_seconds_by_customer: dict[str, list[int]] = {}
    max_late_days: dict[str, int] = {}
    for rental in entries:
        returned = rental["returned_at"]
        pos = month_index[(returned.year, returned.month)]
        code = str(rental["customer_code"])
        series = by_customer.setdefault(code, blank(count))
        series["returns"][pos] += 1
        series["within_grace"][pos] += 1 if rental["within_grace"] else 0
        series["early"][pos] += 1 if int(rental["early_seconds"]) > 0 else 0
        series["late_days"][pos] += int(rental["late_days"])
        series["late_seconds"][pos] += int(rental["late_seconds"])
        series["charged"][pos] += int(rental["late_charged_cents"])
        series["expected"][pos] += int(rental["late_expected_cents"])
        if rental["late"]:
            series["late"][pos] += 1
            late_seconds_by_customer.setdefault(code, []).append(int(rental["late_seconds"]))
            max_late_days[code] = max(max_late_days.get(code, 0), int(rental["late_days"]))
    return by_customer, late_seconds_by_customer, max_late_days


def customer_entry(
    code: str,
    blocked: bool,
    series: dict[str, list[int]],
    *,
    fleet_late: list[int],
    fleet_total_late: int,
    labels: list[str],
    late_seconds: list[int],
    max_late_days: int | None,
) -> dict[str, Any]:
    """One customer's shaped late-trend entry beside the fleet."""
    count = len(labels)
    trend = _trend(series["returns"], series["late"], fleet_late, labels)
    charged, expected = sum(series["charged"]), sum(series["expected"])
    median: float | None = None
    if late_seconds:
        middle = len(late_seconds) // 2
        median = (
            float(late_seconds[middle])
            if len(late_seconds) % 2
            else float(Fraction(late_seconds[middle - 1] + late_seconds[middle], 2))
        )
    entry: dict[str, Any] = dict(
        customer_code=code,
        blocked=blocked,
        months_touched=count,
        share_percent=_percent(trend["late"], fleet_total_late),
        within_grace_count=sum(series["within_grace"]),
        early_count=sum(series["early"]),
        total_late_days=sum(series["late_days"]),
        mean_late_days=(
            _rounded(Fraction(sum(series["late_days"]), trend["late"])) if trend["late"] else None
        ),
        max_late_days=max_late_days if trend["late"] else None,
        total_late_seconds=sum(series["late_seconds"]),
        mean_late_seconds=(
            _rounded(Fraction(sum(late_seconds), len(late_seconds))) if late_seconds else None
        ),
        median_late_seconds=median,
        max_late_seconds=max(late_seconds) if late_seconds else None,
        late_charged_cents=charged,
        late_expected_cents=expected,
        late_variance_cents=charged - expected,
        **trend,
        months=[
            dict(
                label=labels[pos],
                returns=series["returns"][pos],
                late=series["late"][pos],
                on_time=series["returns"][pos] - series["late"][pos],
                within_grace_count=series["within_grace"][pos],
                late_rate_percent=_percent(series["late"][pos], series["returns"][pos]),
                share_percent=_percent(series["late"][pos], fleet_late[pos]),
                total_late_days=series["late_days"][pos],
                total_late_seconds=series["late_seconds"][pos],
                late_charged_cents=series["charged"][pos],
                late_expected_cents=series["expected"][pos],
            )
            for pos in range(count)
        ],
    )
    entry["reasons"] = _reasons(entry)
    return entry


def rank_key(entry: Mapping[str, Any]) -> tuple[int, Fraction, int, str]:
    rate = (
        Fraction(int(entry["late"]), int(entry["returns"]))
        if int(entry["returns"])
        else Fraction(-1)
    )
    return (-int(entry["late"]), -rate, -int(entry["total_late_days"]), str(entry["customer_code"]))
