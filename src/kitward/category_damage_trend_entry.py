"""Per-category entry shaping for the category damage trend report."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_damage_trend import _trend
from kitward.category_damage_trend_cohort import blank_month as _blank_month
from kitward.category_demand_trend import _rounded
from kitward.scoped_trend_support import damage_entry_fields, damage_entry_months
from kitward.scoped_trend_support import rate_reasons_fn as _rate_reasons_fn

reasons = _rate_reasons_fn(
    kit=False,
    tail_key="open_damaged",
    tail_label="open_damage",
    checks=lambda e, direction: (
        (direction in ("strong_worsening", "worsening"), "rate_worsening"),
        (direction in ("strong_improvement", "improving"), "rate_improving"),
        (int(e["damaged"]) == 0, "no_damage"),
        (
            e["_exact_rate"] is not None and e["_exact_rate"] >= 25 and int(e["returns"]) >= 4,
            "high_damage_rate",
        ),
        (int(e["severe"]) > 0, "severe_damage"),
        (int(e["gross_cents"]) > 0 and int(e["net_cents"]) <= 0, "fully_credited"),
        (int(e["credits_cents"]) < 0 and int(e["net_cents"]) > 0, "credits_present"),
    ),
)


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
            damage_entry_fields(
                months,
                trend,
                attributed_damaged,
                attributed_net,
                open_damage.get(code, {"open_damaged": 0, "open_net_cents": 0}),
                _rounded(Fraction(net, damaged)) if damaged else None,
                lines_first=True,
                with_assets=False,
            )
        )
        entry["months"] = damage_entry_months(months, labels, lines_in_head=True, with_assets=False)
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    entries.sort(
        key=lambda entry: (-int(entry["damaged"]), -int(entry["net_cents"]), entry["category_code"])
    )
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    return entries
