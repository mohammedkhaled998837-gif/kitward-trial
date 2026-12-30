"""Depot late trend entries: per-depot shaping and ranking."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_late_trend import _trend
from kitward.depot_late_trend_cohort import blank as _blank
from kitward.scoped_trend_support import SEVERE_LATE_DAYS as SEVERE_LATE_DAYS
from kitward.scoped_trend_support import late_entry_fields, late_entry_months
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_reasons_fn as _rate_reasons_fn


def _checks(entry: Mapping[str, Any], direction: str) -> tuple[tuple[bool, str], ...]:
    rate = entry["_exact_rate"]
    return (
        (direction in ("strong_worsening", "worsening"), "rate_worsening"),
        (direction in ("strong_improvement", "improving"), "rate_improving"),
        (int(entry["late"]) == 0, "no_late_returns"),
        (rate is not None and rate >= 25 and int(entry["returns"]) >= 4, "high_late_rate"),
        (int(entry["max_late_days"]) >= SEVERE_LATE_DAYS, "severe_late"),
        (int(entry["variance_cents"]) < 0, "fees_waived"),
        (int(entry["rentable_assets"]) == 0, "no_rentable_assets"),
    )


reasons = _rate_reasons_fn(
    kit=False,
    checks=_checks,
    tail_key="still_out_overdue",
    tail_label="still_out_overdue",
    depot=True,
)


def depot_entries(
    shapes: list[dict[str, Any]],
    cohort: Mapping[str, list[dict[str, Any]]],
    still_out: Mapping[str, dict[str, Any]],
    labels: list[str],
    fleet_late: int,
) -> list[dict[str, Any]]:
    """One shaped, ranked entry per depot shape."""
    entries: list[dict[str, Any]] = []
    for shape in shapes:
        code = str(shape["depot_code"])
        months = cohort.get(code, [_blank() for _ in labels])
        trend = _trend(months, labels)
        entry: dict[str, Any] = {**shape, "months_touched": len(labels)}
        entry.update(
            late_entry_fields(
                months,
                trend,
                fleet_late,
                still_out.get(
                    code, {"still_out_overdue": 0, "still_out_billable": 0, "still_out_max_days": 0}
                ),
                lines_first=False,
                with_assets=True,
            )
        )
        entry["months"] = late_entry_months(months, labels, lines_in_head=False, with_assets=True)
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    return _rank_entries(
        entries, lambda entry: (-int(entry["late"]), -int(entry["late_days"]), entry["depot_code"])
    )
