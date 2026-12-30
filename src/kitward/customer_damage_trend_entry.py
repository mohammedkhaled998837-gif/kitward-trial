"""Customer damage trend entry shaping: per-customer entries."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import _percent, _rounded
from kitward.customer_late_trend import _trend
from kitward.damage_analytics import SEVERITY_BANDS
from kitward.scoped_trend_support import blank_series_fn, rate_reason_tail
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.trend_support import flags

__all__ = ["blank_series", "customer_entries", "damage_trend"]

SERIES_KEYS = (
    "returns",
    "damaged",
    "gross",
    "credits",
    "claims",
    "claimed",
    "assessed",
    "recovery",
)

# The shared trend engine speaks of late returns; rename its keys
# to this report's damage vocabulary, values untouched.
_TREND_RENAMES = {
    "late": "damaged",
    "on_time": "undamaged",
    "late_rate_percent": "damage_rate_percent",
    "late_months": "damage_months",
    "longest_late_streak": "longest_damage_streak",
}


blank_series = blank_series_fn(SERIES_KEYS)


def damage_trend(
    returns: list[int], damaged: list[int], fleet_damaged: list[int], labels: list[str]
) -> dict[str, Any]:
    raw = _trend(returns, damaged, fleet_damaged, labels)
    trend = {_TREND_RENAMES.get(key, key): value for key, value in raw.items()}
    if trend["direction"] == "no_late_returns":
        trend["direction"] = "no_damage"
    return trend


def _band(amount: int) -> str:
    for name, low, high in SEVERITY_BANDS:
        if amount >= low and (high is None or amount < high):
            return name
    return SEVERITY_BANDS[-1][0]  # pragma: no cover


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    direction = str(entry["direction"])
    if direction == "no_returns":
        return ["blocked_customer", "no_returns"] if entry["blocked"] else ["no_returns"]
    rate = entry["damage_rate_percent"]
    checks = [
        (bool(entry["blocked"]), "blocked_customer"),
        (direction in ("strong_worsening", "worsening"), "damage_rate_rising"),
        (direction in ("strong_improving", "improving"), "damage_rate_falling"),
        (rate is not None and rate >= 30, "high_damage_rate"),
        (int(entry["damaged"]) >= 3, "repeat_damage"),
        (int(entry["max_gross_cents"] or 0) >= 200_000, "severe_damage"),
        (int(entry["damage_credits_cents"]) > 0, "credits_present"),
        (int(entry["damaged"]) > 0 and int(entry["claims"]) == 0, "no_claims"),
        *rate_reason_tail(entry, "returned_months"),
    ]
    return flags(checks)


def customer_entries(
    customers: list[tuple[str, bool]],
    by_customer: dict[str, dict[str, list[int]]],
    gross_by_customer: dict[str, list[int]],
    settled_by_customer: dict[str, int],
    fleet_damaged: list[int],
    fleet_total_damaged: int,
    labels: list[str],
    count: int,
) -> list[dict[str, Any]]:
    ranked: list[dict[str, Any]] = []
    for code, blocked in customers:
        series = by_customer.get(code, blank_series(count))
        trend = damage_trend(series["returns"], series["damaged"], fleet_damaged, labels)
        gross, credits = sum(series["gross"]), sum(series["credits"])
        amounts = sorted(gross_by_customer.get(code, []))
        median: float | None = None
        if amounts:
            middle = len(amounts) // 2
            median = (
                float(amounts[middle])
                if len(amounts) % 2
                else float(Fraction(amounts[middle - 1] + amounts[middle], 2))
            )
        severity = {name: 0 for name, _, _ in SEVERITY_BANDS}
        for amount in amounts:
            severity[_band(amount)] += 1
        entry: dict[str, Any] = dict(
            customer_code=code,
            blocked=blocked,
            months_touched=count,
            share_percent=_percent(trend["damaged"], fleet_total_damaged),
            damage_gross_cents=gross,
            damage_credits_cents=credits,
            damage_net_cents=gross - credits,
            mean_gross_cents=(
                _rounded(Fraction(gross, trend["damaged"])) if trend["damaged"] else None
            ),
            median_gross_cents=median,
            max_gross_cents=max(amounts) if amounts else None,
            severity=severity,
            claims=sum(series["claims"]),
            claimed_cents=sum(series["claimed"]),
            assessed_cents=sum(series["assessed"]),
            settled_claims=settled_by_customer.get(code, 0),
            recovery_cents=sum(series["recovery"]),
            recovery_percent=_percent(sum(series["recovery"]), sum(series["claimed"])),
            **trend,
            months=[
                dict(
                    label=labels[pos],
                    returns=series["returns"][pos],
                    damaged=series["damaged"][pos],
                    undamaged=series["returns"][pos] - series["damaged"][pos],
                    damage_rate_percent=_percent(series["damaged"][pos], series["returns"][pos]),
                    share_percent=_percent(series["damaged"][pos], fleet_damaged[pos]),
                    damage_gross_cents=series["gross"][pos],
                    damage_credits_cents=series["credits"][pos],
                    damage_net_cents=series["gross"][pos] - series["credits"][pos],
                    claims=series["claims"][pos],
                    claimed_cents=series["claimed"][pos],
                )
                for pos in range(count)
            ],
        )
        entry["reasons"] = _reasons(entry)
        ranked.append(entry)

    def rank_key(e: dict[str, Any]) -> tuple[int, Fraction, int, str]:
        rate = Fraction(int(e["damaged"]), int(e["returns"])) if int(e["returns"]) else Fraction(-1)
        return (-int(e["damaged"]), -rate, -int(e["damage_net_cents"]), str(e["customer_code"]))

    return _rank_entries(ranked, rank_key)
