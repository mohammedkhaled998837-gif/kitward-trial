"""Per-category entry shaping for the category damage trend report."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_damage_trend import _trend
from kitward.category_damage_trend_cohort import blank_month as _blank_month
from kitward.category_demand_trend import _percent, _rounded
from kitward.scoped_trend_support import month_ints as _month_ints


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one category's damage figures."""
    direction = str(entry["direction"])
    if direction == "no_returns":
        flags = ["no_returns"]
        if int(entry["assets"]) == 0:
            flags.append("empty")
    else:
        rate = entry["_exact_rate"]
        checks = (
            (direction in ("strong_worsening", "worsening"), "rate_worsening"),
            (direction in ("strong_improvement", "improving"), "rate_improving"),
            (int(entry["damaged"]) == 0, "no_damage"),
            (rate is not None and rate >= 25 and int(entry["returns"]) >= 4, "high_damage_rate"),
            (int(entry["severe"]) > 0, "severe_damage"),
            (int(entry["gross_cents"]) > 0 and int(entry["net_cents"]) <= 0, "fully_credited"),
            (int(entry["credits_cents"]) < 0 and int(entry["net_cents"]) > 0, "credits_present"),
        )
        flags = [name for applies, name in checks if applies]
    if int(entry["open_damaged"]) > 0:
        flags.append("open_damage")
    return flags


def category_entries(
    register: Sequence[Mapping[str, Any]],
    by_category: Mapping[str, list[dict[str, Any]]],
    month_count: int,
    labels: Sequence[str],
    attributed_damaged: int,
    attributed_net: int,
    open_damage: Mapping[str, Mapping[str, int]],
) -> list[dict[str, Any]]:
    """One shaped entry per registered category, ranked by damaged."""
    entries: list[dict[str, Any]] = []
    for row in register:
        code = str(row["code"])
        months = by_category.get(code, [_blank_month() for _ in range(month_count)])
        trend = _trend(months, list(labels))
        damaged = int(trend["damaged"])
        net = _total(months, "net_cents")
        entry: dict[str, Any] = {
            "category_code": code,
            "assets": int(row["assets"]),
            "rentable_assets": int(row["rentable"] or 0),
            "months_touched": month_count,
        }
        entry.update(
            lines=_total(months, "lines"),
            charges=_total(months, "charges"),
            share_of_damaged_percent=_percent(damaged, attributed_damaged),
            share_of_net_percent=_percent(net, attributed_net) if attributed_net > 0 else None,
            gross_cents=_total(months, "gross_cents"),
            credits_cents=_total(months, "credits_cents"),
            net_cents=net,
            average_net_per_damaged_cents=_rounded(Fraction(net, damaged)) if damaged else None,
            average_net_per_return_cents=(
                _rounded(Fraction(net, int(trend["returns"]))) if trend["returns"] else None
            ),
            max_net_cents=max(int(month["max_net_cents"]) for month in months),
            severe=_total(months, "severe"),
            customers=len(set().union(*(month["customers"] for month in months))),
            **open_damage.get(code, {"open_damaged": 0, "open_net_cents": 0}),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                **_month_ints(months[pos], ("returns", "lines", "damaged")),
                "clean": int(months[pos]["returns"]) - int(months[pos]["damaged"]),
                "damage_rate_percent": _percent(
                    int(months[pos]["damaged"]), int(months[pos]["returns"])
                ),
                **_month_ints(
                    months[pos],
                    (
                        "charges",
                        "gross_cents",
                        "credits_cents",
                        "net_cents",
                        "max_net_cents",
                        "severe",
                    ),
                ),
                "customers": len(months[pos]["customers"]),
            }
            for pos in range(month_count)
        ]
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    entries.sort(
        key=lambda entry: (-int(entry["damaged"]), -int(entry["net_cents"]), entry["category_code"])
    )
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    return entries
