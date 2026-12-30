"""Kit late trend entry: one shaped entry per kit, ranked.

The entry layer behind the kit late trend report: each kit's
monthly tallies turned into its ranked entry -- whole and partial
returns, billable late days and raw overrun, expected and charged
cents with variance beside, share of fleet late, the still-out
figures, the trend reading, per-month rows, and the deterministic
reason flags -- sorted by late then late days then code, rank
assigned. The exact slope and rate ride beside under private keys
for the report's fastest/worst selection, stripped there.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_late_trend import _trend
from kitward.category_demand_trend import _percent, _rounded
from kitward.scoped_trend_support import SEVERE_LATE_DAYS as SEVERE_LATE_DAYS
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_reasons_fn as _rate_reasons_fn

reasons = _rate_reasons_fn(
    kit=True,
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
        (int(e["max_late_days"]) >= SEVERE_LATE_DAYS, "severe_late"),
        (int(e["variance_cents"]) < 0, "fees_waived"),
        (int(e["whole_returns"]) == 0, "never_whole"),
    ),
)


def kit_entries(
    kits: list[Any],
    components: dict[int, list[dict[str, Any]]],
    tallies: dict[int, list[dict[str, Any]]],
    still_out: dict[int, dict[str, int]],
    labels: list[str],
    fleet_late: int,
) -> list[dict[str, Any]]:
    """One shaped entry per kit, sorted by late, rank assigned."""
    entries: list[dict[str, Any]] = []
    for kit in kits:
        kit_id = int(kit["id"])
        members = components[kit_id]
        months = tallies[kit_id]
        trend = _trend(months, labels)
        late = int(trend["late"])
        expected = _total(months, "expected_cents")
        charged = _total(months, "charged_cents")
        whole = _total(months, "whole")
        entry: dict[str, Any] = {**_kit_entry_head(kit, members), "months_touched": len(labels)}
        entry.update(
            whole_returns=whole,
            partial_returns=int(trend["returns"]) - whole,
            whole_late=_total(months, "whole_late"),
            partial_late=late - _total(months, "whole_late"),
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
            **still_out[kit_id],
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                **_month_ints(months[pos], ("returns", "whole")),
                "partial": int(months[pos]["returns"]) - int(months[pos]["whole"]),
                **_month_ints(
                    months[pos], ("late", "whole_late", "within_grace", "early", "on_time")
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
            for pos in range(len(labels))
        ]
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    return _rank_entries(
        entries, lambda entry: (-int(entry["late"]), -int(entry["late_days"]), entry["kit_code"])
    )
