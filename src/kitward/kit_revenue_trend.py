"""Kit revenue trend: monthly attributed revenue per bundle over time.

Read-only, exact integer cents; percentages and trend figures are
exact fractions rounded half-up to two decimals only for reporting.
Revenue is a billing-period view: a charge belongs to the UTC month
it was created in, inside the half-open window, so fleet months sum
cent for cent to the window's charges. Each charge splits evenly
across its rental's reservation lines, truncating toward zero with
the sign-carrying remainder on the first line ordered by depot code
then asset code -- the house split rule -- and a kit collects the
shares of lines whose asset is a component. A charge on a rental
with no lines is unattributed; a charge on assets in no kit reaches
no kit. Gross and credits keep positive and negative shares apart,
so net is gross less credits, by kind as well as in total.
Deposits are custody and appear nowhere.

Whole-kit revenue is the attributed share of charges whose lines
include every component; the rest is partial revenue from the kit
broken up. Membership is the current register (no history is kept)
and an asset in several kits counts in each, so kit-attributed
cents can exceed the window fleet total, reported beside them.
Months are zero-filled UTC calendar months, partly covered ones
``complete: False`` and never scaled up; silent months are real
zeros. The trend line is a least-squares fit of monthly net;
direction compares slope with mean absolute monthly net (beyond
five percent per month ``improving``/``declining``, inside
``stable``, fewer than two active months ``insufficient_data``).
An empty kit reports zeros and ``None`` percentages and ranks
last. ``limit`` caps the ranked list only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.kit_revenue_trend_cohort import load as _load
from kitward.kit_revenue_trend_reading import (
    CHARGE_KINDS as _CHARGE_KINDS,
)
from kitward.kit_revenue_trend_reading import (
    MonthAccumulator as _MonthAccumulator,
)
from kitward.kit_revenue_trend_reading import (
    month_row as _month_row,
)
from kitward.kit_revenue_trend_reading import (
    month_segments as _month_segments,
)
from kitward.kit_revenue_trend_reading import (
    percent as _percent,
)
from kitward.kit_revenue_trend_reading import (
    trend as _trend,
)
from kitward.kit_revenue_trend_reading import (
    walk as _walk,
)
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_window as _checked_window
from kitward.trend_support import moment as _moment

Instant = datetime | str

__all__ = ["Instant", "kit_revenue_trend", "kit_revenue_trend_report", "kit_revenue_trend_rows"]

_UNRENTABLE = ("retired", "lost")


def kit_revenue_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked monthly kit revenue trend; read-only.

    Kits rank by net, then gross, then code; empty kits unranked
    last. ``limit`` caps the list only, ``kit_code`` narrows to one.
    """
    start, end, checked_limit = _checked_window(starts_at, ends_at, limit, moment_fn=_moment)
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    month_names = [str(segment["month"]) for segment in segments]

    cohort = _load(store, start_text, end_text, kit_code, month_names)
    kits, components_by_kit = cohort.kits, cohort.components_by_kit
    monthly, fleet = cohort.monthly, cohort.fleet

    entries = [
        _kit_entry(kit, components_by_kit[int(kit["id"])], monthly[int(kit["id"])], segments)
        for kit in kits
    ]
    ranked = _rank_entries(
        [entry for entry in entries if not entry["empty"]],
        lambda entry: (
            -int(entry["net_revenue_cents"]),
            -int(entry["gross_revenue_cents"]),
            entry["kit_code"],
        ),
    )
    ordered = ranked + [entry for entry in entries if entry["empty"]]

    fleet_months = [_month_row(segment, fleet[str(segment["month"])]) for segment in segments]
    for index, (row, segment) in enumerate(zip(fleet_months, segments, strict=True)):
        # Whole/partial on a fleet month are the kit-attributed sums,
        # beside the window net they can exceed through overlap.
        kit_months = [entry["months"][index] for entry in entries]
        row["unattributed_net_cents"] = fleet[str(segment["month"])].unattributed_net_cents
        row["kit_attributed_net_cents"] = sum(int(m["net_cents"]) for m in kit_months)
        row["active_kits"] = sum(1 for m in kit_months if m["charge_count"])
        row["whole_kit_net_cents"] = sum(int(m["whole_kit_net_cents"]) for m in kit_months)
        row["partial_net_cents"] = row["kit_attributed_net_cents"] - row["whole_kit_net_cents"]
        row["whole_kit_share_percent"] = _percent(
            row["whole_kit_net_cents"], row["kit_attributed_net_cents"]
        )
    _walk(fleet_months)

    totals = _totals(entries, fleet_months)
    shown = ordered[:checked_limit] if checked_limit is not None else ordered
    return dict(starts_at=start_text, ends_at=end_text, kits=shown,
                fleet_months=fleet_months, totals=totals)  # fmt: skip


def _kit_entry(
    kit: dict[str, Any],
    components: list[dict[str, Any]],
    monthly: dict[str, _MonthAccumulator],
    segments: list[dict[str, Any]],
) -> dict[str, Any]:
    months = [_month_row(segment, monthly[str(segment["month"])]) for segment in segments]
    _walk(months)
    trend = _trend(months)
    sums = _month_sums(months, ("gross_cents", "credits_cents", "whole_kit_net_cents"))
    gross, credits, whole = sums["gross_cents"], sums["credits_cents"], sums["whole_kit_net_cents"]
    net = gross - credits
    rental_ids: set[int] = set()
    whole_rental_ids: set[int] = set()
    charge_ids: set[int] = set()
    for acc in monthly.values():
        rental_ids |= acc.rental_ids
        whole_rental_ids |= acc.whole_rental_ids
        charge_ids |= acc.charge_ids
    count = len(components)
    flag_checks = (
        ("empty", count == 0),
        ("has_unrentable_component", any(c["status"] in _UNRENTABLE for c in components)),
        ("declining", trend["direction"] == "declining"),
        ("no_revenue", bool(count) and net <= 0),
        ("never_hired_whole", bool(count and rental_ids and not whole_rental_ids)),
        ("mostly_partial", bool(count) and net - whole > whole and net > 0),
        ("silent_latest_month", bool(count and months and not months[-1]["charge_count"])),
    )
    entry: dict[str, Any] = dict(
        kit_code=kit["code"], kit_name=kit["name"], rank=None,
        component_count=count, empty=count == 0,
        has_unrentable_component=any(c["status"] in _UNRENTABLE for c in components),
        gross_revenue_cents=gross, credits_cents=credits, net_revenue_cents=net,
        whole_kit_net_cents=whole, partial_net_cents=net - whole,
        whole_kit_share_percent=_percent(whole, net),
        charge_count=len(charge_ids), rental_count=len(rental_ids),
        whole_kit_rentals=len(whole_rental_ids),
        partial_rentals=len(rental_ids - whole_rental_ids),
        flags=[name for name, applies in flag_checks if applies],
        months=months, **trend,
    )  # fmt: skip
    entry.update(_month_sums(months, (f"{kind}_cents" for kind in _CHARGE_KINDS)))
    return entry


def _totals(entries: list[dict[str, Any]], fleet_months: list[dict[str, Any]]) -> dict[str, Any]:
    trend = _trend(fleet_months)
    fleet_sums = _month_sums(
        fleet_months, ("gross_cents", "credits_cents", "net_cents", "unattributed_net_cents")
    )
    entry_sums = _month_sums(
        entries,
        (
            "net_revenue_cents",
            "gross_revenue_cents",
            "credits_cents",
            "whole_kit_net_cents",
            "partial_net_cents",
        ),
    )
    totals: dict[str, Any] = dict(
        kit_count=len(entries),
        empty_kit_count=sum(1 for e in entries if e["empty"]),
        component_slots=sum(int(e["component_count"]) for e in entries),
        improving_count=sum(1 for e in entries if e["direction"] == "improving"),
        stable_count=sum(1 for e in entries if e["direction"] == "stable"),
        declining_count=sum(1 for e in entries if e["direction"] == "declining"),
        insufficient_data_count=sum(1 for e in entries if e["direction"] == "insufficient_data"),
        window_gross_cents=fleet_sums["gross_cents"],
        window_credits_cents=fleet_sums["credits_cents"],
        window_net_cents=fleet_sums["net_cents"],
        unattributed_net_cents=fleet_sums["unattributed_net_cents"],
        kit_attributed_net_cents=entry_sums["net_revenue_cents"],
        kit_gross_cents=entry_sums["gross_revenue_cents"],
        kit_credits_cents=entry_sums["credits_cents"],
        whole_kit_net_cents=entry_sums["whole_kit_net_cents"],
        partial_net_cents=entry_sums["partial_net_cents"],
        fleet_slope_cents_per_month=trend["slope_cents_per_month"],
        fleet_direction=trend["direction"],
        fleet_mean_monthly_net_cents=trend["mean_monthly_net_cents"],
        fleet_momentum_cents=trend["momentum_cents"],
        fleet_volatility_cents=trend["volatility_cents"],
        fleet_peak_month=trend["peak_month"],
        fleet_trough_month=trend["trough_month"],
    )  # fmt: skip
    totals["whole_kit_share_percent"] = _percent(
        totals["whole_kit_net_cents"], totals["kit_attributed_net_cents"]
    )
    return totals


kit_revenue_trend = _rate_single_fn(kit_revenue_trend_report, {}, pick=True)


_ROW_KEYS = (
    "month", "month_start", "month_end", "complete", "gross_cents", "credits_cents",
    "net_cents", "whole_kit_net_cents", "partial_net_cents", "whole_kit_share_percent",
    "charge_count", "rental_count", "whole_kit_rentals", "partial_rentals",
    "cumulative_net_cents", "change_cents", "change_percent",
    *(f"{kind}_cents" for kind in _CHARGE_KINDS),
)  # fmt: skip
kit_revenue_trend_rows = _scoped_rows_fn(
    "kit",
    "report must come from kit_revenue_trend_report",
    _ROW_KEYS,
    entry_fields=("kit_code",),
    required_entry_keys=("kit_code",),
    required_period_keys=_ROW_KEYS,
)
