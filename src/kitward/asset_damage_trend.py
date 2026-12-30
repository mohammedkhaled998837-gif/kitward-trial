"""Asset damage trend: is each machine coming back damaged more often?

The damage report reads damage charges in aggregate over a window.
This joins it per machine over calendar months: of the rentals
returned in each UTC month, what share came back with a positive
damage charge for each asset, and is that share rising or falling,
with the money beside the rate. The cohort is rentals whose
``returned_at`` falls in the half-open window, whenever they were
checked out; every reservation line counts once for its asset, so a
two-asset hire is one return for each machine. A return is
``damaged`` when its rental carries at least one positive ``damage``
charge, whenever that charge was recorded -- the cohort reads the
ledger as it stands now, so a charge booked after the window for a
return inside it still counts, and a later credit shows beside the
gross rather than erasing the incident. Gross, credits (negative
damage charges) and net stay apart. Each figure splits evenly across
the rental's lines, truncating division with the sign-carrying
remainder on the first line by depot then asset code, the house
split rule the damage report uses, so asset shares sum to the fleet
exactly. Damage already charged on rentals still out at the window
end is counted per asset beside the trend -- open exposure, not
history -- and never enters the rate. Trend reads the monthly
damage rate in percentage points over returned months only -- a
month with no returns has no rate, never zero percent -- with an
exact least-squares slope against calendar month index, so gaps
count: ``strong_worsening`` at five points a month, ``worsening`` at
one, improvements mirrored, ``stable`` between, under three returned
months ``insufficient_data``, never returned ``no_returns``. Halves
and momentum pool damaged over returns. Every asset appears
zero-filled, retired and lost included; depot/category are current
register values and the filters narrow the fleet itself. Ten-year
cap; ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_damage_trend_cohort import DAMAGE_SUMS as _DAMAGE_SUMS
from kitward.asset_damage_trend_cohort import SEVERE_NET_CENTS as _SEVERE_NET_CENTS
from kitward.asset_damage_trend_cohort import blank_month as _blank_month
from kitward.asset_damage_trend_cohort import cohort as _cohort
from kitward.asset_damage_trend_cohort import open_damage as _open_damage
from kitward.asset_damage_trend_cohort import split as _split
from kitward.asset_damage_trend_reading import DIRECTIONS
from kitward.asset_damage_trend_reading import reasons as _reasons
from kitward.asset_damage_trend_reading import trend as _trend
from kitward.category_demand_trend import (
    _moment,
    _month_segments,
    _percent,
)
from kitward.store import Store
from kitward.timeparse import require_window
from kitward.trend_support import finish_rate_report as _finish
from kitward.trend_support import month_customers as _month_customers
from kitward.trend_support import month_ints as _month_ints
from kitward.trend_support import month_max as _month_max
from kitward.trend_support import month_sums as _month_sums
from kitward.trend_support import per_count as _per_count
from kitward.trend_support import rate_asset_single_fn as _single_fn
from kitward.trend_support import rate_entries as _rate_entries
from kitward.trend_support import rate_extremes as _extremes
from kitward.trend_support import rate_flat_rows_fn as _flat_rows_fn
from kitward.trend_support import rate_month_head as _month_head
from kitward.trend_support import rate_scaffold_fn as _scaffold_fn
from kitward.trend_support import rate_totals_tail as _totals_tail

Instant = datetime | str

__all__ = [
    "DIRECTIONS",
    "_DAMAGE_SUMS",
    "_SEVERE_NET_CENTS",
    "Instant",
    "_blank_month",
    "_split",
    "_trend",
    "asset_damage_trend",
    "asset_damage_trend_report",
    "asset_damage_trend_rows",
]


_scaffold = _scaffold_fn(
    lambda store, s: _cohort(store, s.starts, s.ends, s.month_index),
    _blank_month,
    _trend,
    moment_fn=_moment,
    require_window_fn=require_window,
    month_segments_fn=_month_segments,
    extra_fn=lambda store, s: _open_damage(store, s.ends),
    max_key="max_net_cents",
)


def asset_damage_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Damage trend per asset; read-only, zero-filled, ranked by damaged."""
    scope, assets, cohort, fleet_months, fleet_trend, open_damage = _scaffold(
        store, starts_at, ends_at, depot_code, category_code, limit
    )
    segments, labels = scope.segments, scope.labels
    fleet_net = _total(fleet_months, "net_cents")

    def build(asset: dict[str, Any], code: str, months: list[dict[str, Any]]) -> dict[str, Any]:
        trend = _trend(months, labels)
        damaged = int(trend["damaged"])
        net = _total(months, "net_cents")
        entry: dict[str, Any] = {**asset, "months_touched": len(segments)}
        entry.update(
            charges=_total(months, "charges"),
            share_of_damaged_percent=_percent(damaged, int(fleet_trend["damaged"])),
            share_of_net_percent=_percent(net, fleet_net) if fleet_net > 0 else None,
            gross_cents=_total(months, "gross_cents"),
            credits_cents=_total(months, "credits_cents"),
            net_cents=net,
            average_net_per_damaged_cents=_per_count(net, damaged),
            average_net_per_return_cents=_per_count(net, int(trend["returns"])),
            max_net_cents=_month_max(months, "max_net_cents"),
            severe=_total(months, "severe"),
            customers=_month_customers(months),
            **open_damage.get(code, {"open_damaged": 0, "open_net_cents": 0}),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                **_month_ints(months[pos], "returns damaged"),
                "clean": int(months[pos]["returns"]) - int(months[pos]["damaged"]),
                "damage_rate_percent": _percent(
                    int(months[pos]["damaged"]), int(months[pos]["returns"])
                ),
                **_month_ints(
                    months[pos],
                    "charges gross_cents credits_cents net_cents max_net_cents severe",
                ),
                "customers": len(months[pos]["customers"]),
            }
            for pos in range(len(segments))
        ]
        return entry

    entries = _rate_entries(
        assets,
        cohort,
        segments,
        _blank_month,
        build,
        _reasons,
        lambda entry: (-int(entry["damaged"]), -int(entry["net_cents"]), entry["asset_code"]),
    )
    extremes = _extremes(entries, DIRECTIONS, "damaged")
    months = [
        {
            **_month_head(scope, pos),
            **_month_ints(fleet_months[pos], "returns damaged"),
            "damage_rate_percent": _percent(
                int(fleet_months[pos]["damaged"]), int(fleet_months[pos]["returns"])
            ),
            **_month_ints(fleet_months[pos], "gross_cents credits_cents net_cents"),
        }
        for pos in range(len(segments))
    ]
    return _finish(
        scope,
        months,
        entries,
        {
            "returns": fleet_trend["returns"],
            "damaged": fleet_trend["damaged"],
            "clean": fleet_trend["clean"],
            "damage_rate_percent": fleet_trend["damage_rate_percent"],
            **_month_sums(
                entries,
                (
                    "charges",
                    "gross_cents",
                    "credits_cents",
                    "net_cents",
                    "severe",
                    "open_damaged",
                    "open_net_cents",
                ),
            ),
            **_totals_tail(
                scope,
                assets,
                entries,
                fleet_trend,
                extremes,
                "damaged",
                "assets_with_damage",
            ),
        },
        severe_net_cents=_SEVERE_NET_CENTS,
    )


asset_damage_trend = _single_fn(asset_damage_trend_report, "fleet_damaged", "damaged")


asset_damage_trend_rows = _flat_rows_fn(
    "damage",
    "returns damaged clean damage_rate_percent charges gross_cents "
    "credits_cents net_cents max_net_cents severe",
)
