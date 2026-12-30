"""Depot late trend entries: per-depot shaping and ranking."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_late_trend import _trend
from kitward.category_demand_trend import _percent, _rounded
from kitward.depot_late_trend_cohort import blank as _blank
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rank_entries as _rank_entries

SEVERE_LATE_DAYS = 8


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one depot's late figures."""
    direction = str(entry["direction"])
    flags: list[str] = []
    if not entry["active"]:
        flags.append("inactive_depot")
    if direction == "no_returns":
        flags.append("no_returns")
        if int(entry["rentable_assets"]) == 0:
            flags.append("no_rentable_assets")
    else:
        rate = entry["_exact_rate"]
        checks = (
            (direction in ("strong_worsening", "worsening"), "rate_worsening"),
            (direction in ("strong_improvement", "improving"), "rate_improving"),
            (int(entry["late"]) == 0, "no_late_returns"),
            (rate is not None and rate >= 25 and int(entry["returns"]) >= 4, "high_late_rate"),
            (int(entry["max_late_days"]) >= SEVERE_LATE_DAYS, "severe_late"),
            (int(entry["variance_cents"]) < 0, "fees_waived"),
            (int(entry["rentable_assets"]) == 0, "no_rentable_assets"),
        )
        flags += [name for applies, name in checks if applies]
    if int(entry["still_out_overdue"]) > 0:
        flags.append("still_out_overdue")
    return flags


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
        late = int(trend["late"])
        expected = _total(months, "expected_cents")
        charged = _total(months, "charged_cents")
        entry: dict[str, Any] = {**shape, "months_touched": len(labels)}
        entry.update(
            within_grace=_total(months, "within_grace"),
            early=_total(months, "early"),
            on_time=_total(months, "on_time"),
            share_of_late_percent=_percent(late, fleet_late),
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
            assets=len(set().union(*(month["assets"] for month in months))),
            lines=_total(months, "lines"),
            **still_out.get(
                code,
                {"still_out_overdue": 0, "still_out_billable": 0, "still_out_max_days": 0},
            ),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                **_month_ints(months[pos], ("returns", "late", "within_grace", "early", "on_time")),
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
                "assets": len(months[pos]["assets"]),
                "lines": int(months[pos]["lines"]),
            }
            for pos in range(len(labels))
        ]
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    return _rank_entries(
        entries, lambda entry: (-int(entry["late"]), -int(entry["late_days"]), entry["depot_code"])
    )
