"""Kit profitability over a window: what each bundle actually earned.

Read-only, exact integer cents; percentages are exact fractions
rounded half-up to two decimals only for reporting. Revenue is a
billing-period view: charges created inside the half-open window,
whenever the hire happened, so the window total reconciles cent
for cent with the revenue breakdown. Each charge splits evenly
across its rental's reservation lines, truncating toward zero with
the sign-carrying remainder on the first line ordered by depot
code then asset code -- the house split rule -- and a kit collects
the shares of lines whose asset is a component. A charge on a
rental with no lines is unattributed. Gross and credits keep the
positive and negative shares apart, so net is gross less credits,
by kind as well as in total.

Costs are the three the records attribute without inventing an
allocation: ``done`` maintenance orders starting in the window on
component assets at full cost; depreciation, replacement value
straight-line over ``life_years`` 365-day years for the window's
duration, exact rational rounded half-up once per kit; and
write-offs created in the window, split across their rental's
lines like charges (unlinked write-offs reach no kit). Profit is
net revenue less those three -- contribution after upkeep, capital
wear and bad debt, not full net profit. Deposits are custody and
appear nowhere.

Whole-kit revenue is the attributed share of charges whose lines
include every component; the rest is partial revenue from the kit
broken up. Membership is the current register (no history is
kept) and an asset in several kits counts in each, so kit totals
are kit-attributed cents and can exceed the window fleet total,
reported beside them. An empty kit reports zeros and ``None``
percentages and ranks last. ``limit`` caps the list only.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_report_support import assign_ranks as _assign_ranks
from kitward.errors import NotFoundError
from kitward.kit_profitability_cohort import load as _load
from kitward.kit_profitability_entries import (
    CHARGE_KINDS as _CHARGE_KINDS,
)
from kitward.kit_profitability_entries import (
    kit_entry as _kit_entry,
)
from kitward.kit_profitability_entries import (
    percent as _percent,
)
from kitward.kit_profitability_entries import (
    totals as _totals,
)
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.store import Store
from kitward.timeparse import Instant as Instant
from kitward.timeparse import format_instant
from kitward.trend_support import TrendCall, require_window_cap, single_entry, trend_report
from kitward.trend_support import checked_int as _checked_int
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import moment as _moment
from kitward.trend_support import report_rows as _report_rows
from kitward.trend_support import rounded_cents as _round_half_up
from kitward.trend_support import split_share as _split

__all__ = [
    "Instant",
    "_checked_int",
    "_moment",
    "_percent",
    "_round_half_up",
    "_split",
    "kit_profitability",
    "kit_profitability_report",
    "kit_profitability_rows",
]

_MAX_LIFE_YEARS = 100


@trend_report("life_years", "kit_code", "limit")
def kit_profitability_report(call: TrendCall) -> dict[str, Any]:
    """Ranked kit profitability for charges created in the window.

    Kits rank by exact profit, then net revenue, then code; empty
    kits are unranked and last. ``limit`` caps the list after
    ranking, totals cover every selected kit, ``kit_code`` narrows
    to one kit. Fractional seconds are refused, never truncated.
    Read-only; see the module docstring for definitions.
    """
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    start, end = _ordered_window(starts_at, ends_at, _moment)
    require_window_cap(start, end)
    checked_life = _checked_int(
        call.life_years, field="life_years", minimum=1, maximum=_MAX_LIFE_YEARS
    )
    checked_limit = _checked_limit(call.limit)
    window_seconds = int((end - start).total_seconds())
    start_text, end_text = format_instant(start), format_instant(end)

    cohort = _load(store, start_text, end_text, call.kit_code)
    kits = cohort.kits
    components_by_kit = cohort.components_by_kit
    accumulators = cohort.accumulators
    maintenance_by_asset = cohort.maintenance_by_asset
    window_gross = cohort.window_gross
    window_credits = cohort.window_credits
    unattributed_net = cohort.unattributed_net
    window_writeoff = cohort.window_writeoff

    entries = [
        _kit_entry(
            dict(kit),
            components_by_kit[int(kit["id"])],
            accumulators[int(kit["id"])],
            maintenance_by_asset,
            window_seconds,
            checked_life,
        )
        for kit in kits
    ]
    ranked = sorted(
        (entry for entry in entries if not entry["empty"]),
        key=lambda entry: (
            -int(entry["profit_cents"]),
            -int(entry["net_revenue_cents"]),
            entry["kit_code"],
        ),
    )
    _assign_ranks(ranked)
    ordered = ranked + [entry for entry in entries if entry["empty"]]

    totals = _totals(entries)
    totals["window_gross_cents"] = window_gross
    totals["window_credits_cents"] = window_credits
    totals["window_net_revenue_cents"] = window_gross - window_credits
    totals["window_writeoff_cents"] = window_writeoff
    totals["unattributed_net_cents"] = unattributed_net
    shown = ordered[:checked_limit] if checked_limit is not None else ordered
    return dict(starts_at=start_text, ends_at=end_text, window_seconds=window_seconds,
                life_years=checked_life, kits=shown, totals=totals)  # fmt: skip


def kit_profitability(
    store: Store,
    kit_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    life_years: int = 10,
) -> dict[str, Any]:
    """One kit's entry, keeping its rank; unknown is ``kit_not_found``."""
    return single_entry(
        kit_code,
        field="kit_code",
        report=lambda: kit_profitability_report(store, starts_at, ends_at, life_years=life_years),
        list_key="kits",
        code_key="kit_code",
        header=("starts_at", "ends_at", "window_seconds", "life_years"),
        missing=lambda code: NotFoundError(f"no kit with code {code!r}", code="kit_not_found"),
    )


def kit_profitability_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten to one row per kit; foreign mappings refused."""
    keys = (
        "kit_code",
        "kit_name",
        "rank",
        "component_count",
        "empty",
        "has_unrentable_component",
        "replacement_value_cents",
        "list_daily_rate_cents",
        "rental_count",
        "whole_kit_rentals",
        "partial_rentals",
        "gross_revenue_cents",
        "credits_cents",
        "net_revenue_cents",
        "whole_kit_net_cents",
        "partial_net_cents",
        "whole_kit_share_percent",
        "maintenance_cents",
        "maintenance_orders",
        "depreciation_cents",
        "writeoff_cents",
        "direct_costs_cents",
        "profit_cents",
        "margin_percent",
        "return_on_replacement_percent",
        "revenue_per_kit_day_cents",
        "profit_per_kit_day_cents",
        "payback_years",
        "band",
        *(f"{kind}_cents" for kind in _CHARGE_KINDS),
    )
    return _report_rows(
        report,
        "kits",
        "report must come from kit_profitability_report",
        keys,
        keys,
        join_key="flags",
        join_str=True,
    )
