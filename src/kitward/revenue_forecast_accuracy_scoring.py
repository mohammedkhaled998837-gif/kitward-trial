"""Scoring layer for the revenue forecast accuracy backtest.

Exact accuracy metrics over forecast/actual entries, plus the
half-away-from-zero presentation helpers the report shares. See
:mod:`kitward.revenue_forecast_accuracy` for the definitions.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

BANDS = ("excellent", "good", "fair", "poor", "unrated")


def weighted(cents: int, yield_fraction: Fraction | None) -> int:
    """Open quoted cents at the historical yield, half-up to cents."""
    if yield_fraction is None or cents == 0:
        return 0
    exact = Fraction(cents) * yield_fraction
    return (exact.numerator * 2 + exact.denominator) // (2 * exact.denominator)


def metrics(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Exact accuracy metrics over forecast/actual entries."""
    count = len(entries)
    forecast = sum(int(entry["forecast_cents"]) for entry in entries)
    committed = sum(int(entry["committed_cents"]) for entry in entries)
    actual = sum(int(entry["actual_cents"]) for entry in entries)
    errors = [int(entry["error_cents"]) for entry in entries]
    absolute = [abs(error) for error in errors]
    committed_absolute = [
        abs(int(entry["actual_cents"]) - int(entry["committed_cents"])) for entry in entries
    ]
    baseline_absolute = [
        abs(int(entry["actual_cents"]) - int(entry["baseline_cents"])) for entry in entries
    ]
    rated = [entry for entry in entries if int(entry["actual_cents"]) > 0]
    mape = (
        None
        if not rated
        else sum(
            (Fraction(abs(int(e["error_cents"])) * 100, int(e["actual_cents"])) for e in rated),
            Fraction(0),
        )
        / len(rated)
    )
    smape_terms = [
        Fraction(
            abs(int(e["error_cents"])) * 200,
            abs(int(e["actual_cents"])) + abs(int(e["forecast_cents"])),
        )
        for e in entries
        if abs(int(e["actual_cents"])) + abs(int(e["forecast_cents"])) > 0
    ]
    within_10 = sum(1 for e in rated if abs(int(e["error_cents"])) * 10 <= int(e["actual_cents"]))
    within_25 = sum(1 for e in rated if abs(int(e["error_cents"])) * 4 <= int(e["actual_cents"]))
    mae = Fraction(sum(absolute), count) if count else Fraction(0)
    baseline_mae = Fraction(sum(baseline_absolute), count) if count else Fraction(0)
    rmse = (
        None
        if not count
        else float(
            (Decimal(sum(error * error for error in errors)) / Decimal(count))
            .sqrt()
            .quantize(Decimal("0.01"), ROUND_HALF_UP)
        )
    )
    if mape is None:
        band = "unrated"
    elif mape <= 10:
        band = "excellent"
    elif mape <= 20:
        band = "good"
    elif mape <= 35:
        band = "fair"
    else:
        band = "poor"
    return {
        "entries": count,
        "forecast_cents": forecast,
        "committed_cents": committed,
        "expected_open_cents": forecast - committed,
        "actual_cents": actual,
        "error_cents": actual - forecast,
        "bias_cents": None if not count else rounded(Fraction(sum(errors), count)),
        "bias_percent": percent(actual - forecast, actual) if actual > 0 else None,
        "mae_cents": None if not count else rounded(mae),
        "rmse_cents": rmse,
        "mape_percent": None if mape is None else rounded(mape),
        "smape_percent": (
            None if not smape_terms else rounded(sum(smape_terms, Fraction(0)) / len(smape_terms))
        ),
        "rated_entries": len(rated),
        "unrated_entries": count - len(rated),
        "within_10_percent_count": within_10,
        "within_10_percent": percent(within_10, len(rated)),
        "within_25_percent_count": within_25,
        "within_25_percent": percent(within_25, len(rated)),
        "committed_only_mae_cents": (
            None if not count else rounded(Fraction(sum(committed_absolute), count))
        ),
        "baseline_mae_cents": None if not count else rounded(baseline_mae),
        "skill_percent": (None if baseline_mae <= 0 else rounded((1 - mae / baseline_mae) * 100)),
        "band": band,
    }
