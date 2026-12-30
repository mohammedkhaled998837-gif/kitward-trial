"""Per-category entry shaping for the category late trend report."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_late_trend import _trend
from kitward.category_demand_trend import _percent, _rounded
from kitward.category_late_trend_cohort import blank_month as _blank_month
from kitward.scoped_trend_support import month_ints as _month_ints

_SEVERE_LATE_DAYS = 8


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one category's late figures."""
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
            (int(entry["late"]) == 0, "no_late_returns"),
            (rate is not None and rate >= 25 and int(entry["returns"]) >= 4, "high_late_rate"),
            (int(entry["max_late_days"]) >= _SEVERE_LATE_DAYS, "severe_late"),
            (int(entry["variance_cents"]) < 0, "fees_waived"),
        )
        flags = [name for applies, name in checks if applies]
    if int(entry["still_out_overdue"]) > 0:
        flags.append("still_out_overdue")
    return flags


def category_entries(
    register: list[dict[str, Any]],
    by_category: Mapping[str, list[dict[str, Any]]],
    month_count: int,
    labels: list[str],
    attributed_late: int,
    still_out: Mapping[str, dict[str, int]],
) -> list[dict[str, Any]]:
    """One shaped entry per registered category, ranked by late."""
    entries: list[dict[str, Any]] = []
    for row in register:
        code = str(row["code"])
        months = by_category.get(code, [_blank_month() for _ in range(month_count)])
        trend = _trend(months, labels)
        late = int(trend["late"])
        expected = _total(months, "expected_cents")
        charged = _total(months, "charged_cents")
        entry: dict[str, Any] = {
            "category_code": code,
            "assets": int(row["assets"]),
            "rentable_assets": int(row["rentable"] or 0),
            "months_touched": month_count,
        }
        entry.update(
            lines=_total(months, "lines"),
            within_grace=_total(months, "within_grace"),
            early=_total(months, "early"),
            on_time=_total(months, "on_time"),
            share_of_late_percent=_percent(late, attributed_late),
            late_days=_total(months, "late_days"),
            late_seconds=_total(months, "late_seconds"),
            average_late_days=(
                _rounded(Fraction(_total(months, "late_days"), late)) if late else None
            ),
            max_late_days=max(int(month["max_late_days"]) for month in months),
            expected_cents=expected,
            charged_cents=charged,
            variance_cents=charged - expected,
            customers=len(set().union(*(month["customers"] for month in months))),
            **still_out.get(
                code,
                {"still_out_overdue": 0, "still_out_billable": 0, "still_out_max_days": 0},
            ),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                **_month_ints(
                    months[pos], ("returns", "lines", "late", "within_grace", "early", "on_time")
                ),
                "late_rate_percent": _percent(
                    int(months[pos]["late"]), int(months[pos]["returns"])
                ),
                **_month_ints(
                    months[pos],
                    (
                        "late_days",
                        "late_seconds",
                        "max_late_days",
                        "expected_cents",
                        "charged_cents",
                    ),
                ),
                "customers": len(months[pos]["customers"]),
            }
            for pos in range(month_count)
        ]
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    entries.sort(
        key=lambda entry: (-int(entry["late"]), -int(entry["late_days"]), entry["category_code"])
    )
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    return entries
