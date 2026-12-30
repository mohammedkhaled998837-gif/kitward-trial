"""Per-category entry shaping for the category late trend report."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_late_trend import _trend
from kitward.category_late_trend_cohort import blank_month as _blank_month
from kitward.scoped_trend_support import late_entry_fields, late_entry_months
from kitward.scoped_trend_support import rate_reasons_fn as _rate_reasons_fn

_SEVERE_LATE_DAYS = 8


reasons = _rate_reasons_fn(
    kit=False,
    tail_key="still_out_overdue",
    tail_label="still_out_overdue",
    checks=lambda e, direction: (
        (direction in ("strong_worsening", "worsening"), "rate_worsening"),
        (direction in ("strong_improvement", "improving"), "rate_improving"),
        (int(e["late"]) == 0, "no_late_returns"),
        (
            e["_exact_rate"] is not None and e["_exact_rate"] >= 25 and int(e["returns"]) >= 4,
            "high_late_rate",
        ),
        (int(e["max_late_days"]) >= _SEVERE_LATE_DAYS, "severe_late"),
        (int(e["variance_cents"]) < 0, "fees_waived"),
    ),
)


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
        entry: dict[str, Any] = {
            "category_code": code,
            "assets": int(row["assets"]),
            "rentable_assets": int(row["rentable"] or 0),
            "months_touched": month_count,
        }
        entry.update(
            late_entry_fields(
                months,
                trend,
                attributed_late,
                still_out.get(
                    code, {"still_out_overdue": 0, "still_out_billable": 0, "still_out_max_days": 0}
                ),
                lines_first=True,
                with_assets=False,
            )
        )
        entry["months"] = late_entry_months(months, labels, lines_in_head=True, with_assets=False)
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    entries.sort(
        key=lambda entry: (-int(entry["late"]), -int(entry["late_days"]), entry["category_code"])
    )
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    return entries
