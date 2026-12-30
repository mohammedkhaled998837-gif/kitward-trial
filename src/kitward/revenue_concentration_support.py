"""Concentration metrics behind :mod:`kitward.revenue_concentration`.

Exact-fraction presentation, HHI bands, the Gini coefficient and
one dimension's ranked entities with its concentration summary.
The counting rules live in the report module's docstring.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

TOP_COUNTS = (1, 3, 5, 10)
PARETO_PERCENTS = (50, 80, 90)


def band(hhi: Fraction | None) -> str:
    if hhi is None:
        return "no_revenue"
    if hhi < 1500:
        return "unconcentrated"
    if hhi <= 2500:
        return "moderately_concentrated"
    return "highly_concentrated"


def gini_percent(gross_values: list[int], gross_total: int) -> float | None:
    """Gini over every shown entity's gross, as a percentage.

    Zero-revenue entities are included on purpose (see the report
    module's docstring); with no gross revenue there is nothing to
    distribute and the coefficient is ``None``, never an invented
    zero.
    """
    count = len(gross_values)
    if count == 0 or gross_total <= 0:
        return None
    ordered = sorted(gross_values)
    weighted = sum((index + 1) * value for index, value in enumerate(ordered))
    gini = Fraction(2 * weighted, count * gross_total) - Fraction(count + 1, count)
    return rounded(gini * 100)


def dimension(
    name: str,
    entities: list[dict[str, Any]],
    *,
    registered_count: int,
    limit: int | None,
) -> tuple[dict[str, Any], Fraction | None]:
    """One dimension's ranked entities and concentration metrics."""
    ranked = sorted(
        entities,
        key=lambda row: (-int(row["gross_cents"]), -int(row["net_cents"]), str(row["code"])),
    )
    gross_total = sum(int(row["gross_cents"]) for row in ranked)
    credits_total = sum(int(row["credits_cents"]) for row in ranked)
    net_total = sum(int(row["net_cents"]) for row in ranked)
    active = [row for row in ranked if int(row["gross_cents"]) > 0]

    cumulative = 0
    for position, row in enumerate(ranked, start=1):
        cumulative += int(row["gross_cents"])
        row["rank"] = position
        row["gross_share_percent"] = percent(int(row["gross_cents"]), gross_total)
        row["cumulative_gross_share_percent"] = percent(cumulative, gross_total)
        row["net_share_percent"] = percent(int(row["net_cents"]), net_total)

    hhi: Fraction | None = None
    if gross_total > 0:
        hhi = Fraction(
            sum(int(row["gross_cents"]) ** 2 for row in ranked) * 10000,
            gross_total**2,
        )
    if net_total <= 0:
        net_hhi, net_hhi_reason = None, "non_positive_total"
    elif any(int(row["net_cents"]) < 0 for row in ranked):
        net_hhi, net_hhi_reason = None, "negative_entity_net"
    else:
        net_hhi = rounded(
            Fraction(sum(int(row["net_cents"]) ** 2 for row in ranked) * 10000, net_total**2)
        )
        net_hhi_reason = None

    if hhi is None:
        effective = None
        normalised = None
    else:
        share_squares = hhi / 10000
        effective = rounded(1 / share_squares)
        if len(active) <= 1:
            normalised = 100.0
        else:
            floor = Fraction(1, len(active))
            normalised = rounded((share_squares - floor) / (1 - floor) * 100)

    top: dict[str, Any] = {}
    for count in TOP_COUNTS:
        leaders = ranked[:count]
        leader_gross = sum(int(row["gross_cents"]) for row in leaders)
        top[f"top_{count}"] = {
            "entity_count": len(leaders),
            "codes": [str(row["code"]) for row in leaders],
            "gross_cents": leader_gross,
            "gross_share_percent": percent(leader_gross, gross_total),
        }
    pareto: dict[str, int | None] = {}
    for pareto_percent in PARETO_PERCENTS:
        needed: int | None = None
        if gross_total > 0:
            running = 0
            for position, row in enumerate(ranked, start=1):
                running += int(row["gross_cents"])
                if Fraction(running, gross_total) >= Fraction(pareto_percent, 100):
                    needed = position
                    break
        pareto[f"entities_to_{pareto_percent}_percent"] = needed

    shown = ranked if limit is None else ranked[:limit]
    summary = {
        "dimension": name,
        "registered_count": registered_count,
        "entity_count": len(ranked),
        "active_count": len(active),
        "zero_gross_count": sum(1 for row in ranked if int(row["gross_cents"]) == 0),
        "negative_net_count": sum(1 for row in ranked if int(row["net_cents"]) < 0),
        "gross_cents": gross_total,
        "credits_cents": credits_total,
        "net_cents": net_total,
        "hhi": None if hhi is None else rounded(hhi),
        "band": band(hhi),
        "effective_entity_count": effective,
        "normalised_hhi_percent": normalised,
        "gini_percent": gini_percent([int(row["gross_cents"]) for row in ranked], gross_total),
        "net_hhi": net_hhi,
        "net_hhi_reason": net_hhi_reason,
        "top": top,
        "pareto": pareto,
        "entities": shown,
        "shown_count": len(shown),
        "truncated": len(shown) < len(ranked),
    }
    return summary, hhi
