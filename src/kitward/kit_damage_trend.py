"""Kit damage trend: are whole kits coming back damaged more often?

Of rentals returned in each UTC month that touched a kit, what
share came back damaged, and is it rising or falling, money beside
the rate? A rental touches a kit when any line names a component;
whole when its lines include every component, partial otherwise.
Membership is the current register, so a shared component counts
in every kit containing it: fleet returns are kit-attributed and
``distinct_returns`` counts each rental touching any kit once.

A return is ``damaged`` when its rental carries a positive
``damage`` charge, whenever recorded -- a later credit shows beside
the gross, never erasing the incident. Gross, credits (negative
charges) and net split evenly across lines, sign-carrying remainder
on the first line by depot then asset code, the house split rule;
the kit collects its component shares. Claims on a component asset
sit beside the charges, never summed with them. Damage on rentals
still out at the window end counts beside the trend, never in it.

Trend reads the monthly damage rate in percentage points over
returned months only (no returns, no rate), exact least-squares
slope by calendar month: ``strong_worsening`` at five points a
month, ``worsening`` at one, improvements mirrored, ``stable``
between, under three returned months ``insufficient_data``, never
returned ``no_returns``. Every kit zero-filled, empty included;
``kit_code`` lists one kit at fleet rank, totals cover all.
Ten-year cap; ``limit`` caps the list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_late_trend import DIRECTIONS
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
)
from kitward.kit_damage_trend_cohort import blank_month as _blank_month
from kitward.kit_damage_trend_cohort import cohort as _cohort
from kitward.kit_damage_trend_cohort import open_damage as _open_damage
from kitward.kit_damage_trend_entry import kit_entries as _kit_entries
from kitward.kit_damage_trend_entry import trend_of as _trend_of
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import cohort_fleet_months as _cohort_fleet_months
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

Instant = datetime | str

__all__ = ["Instant", "kit_damage_trend", "kit_damage_trend_report", "kit_damage_trend_rows"]


def kit_damage_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Damage trend per kit; read-only, zero-filled, ranked by damaged."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    cap = _checked_limit(limit)
    wanted = require_code(kit_code, field="kit_code") if kit_code is not None else None
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    tallies, distinct, distinct_damaged = _cohort(
        store, starts, ends, month_index, components, kits_of_asset
    )
    open_damage, distinct_open = _open_damage(store, ends, components, kits_of_asset)

    fleet_months = _cohort_fleet_months(
        _blank_month,
        tallies.values(),
        segments,
        union_keys=("customers",),
        max_keys=("max_net_cents",),
    )
    fleet_trend = _trend_of(fleet_months, labels)
    entries = _kit_entries(
        kits, components, tallies, open_damage, labels, int(fleet_trend["damaged"])
    )
    fastest, worst = _finish_exact(
        entries, slope_key="_exact_slope", rate_key="_exact_rate", event_key="damaged"
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    shown, _truncated = _select_entries(entries, code_key="kit_code", wanted=wanted, limit=cap)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "kit_code": wanted,
        "months": [
            {
                **_month_head(year, month, labels, exposure, pos),
                "returns": int(fleet_months[pos]["returns"]),
                "distinct_returns": distinct[pos],
                "damaged": int(fleet_months[pos]["damaged"]),
                "distinct_damaged": distinct_damaged[pos],
                "damage_rate_percent": _percent(
                    int(fleet_months[pos]["damaged"]), int(fleet_months[pos]["returns"])
                ),
                **_month_ints(
                    fleet_months[pos], ("gross_cents", "credits_cents", "net_cents", "claims")
                ),
                "active_kits": sum(1 for e in entries if int(e["months"][pos]["returns"]) > 0),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "kits": shown,
        "totals": {
            "returns": fleet_trend["returns"],
            "distinct_returns": sum(distinct),
            "damaged": fleet_trend["damaged"],
            "distinct_damaged": sum(distinct_damaged),
            "undamaged": int(fleet_trend["returns"]) - int(fleet_trend["damaged"]),
            "damage_rate_percent": fleet_trend["damage_rate_percent"],
            **{
                key: _total(entries, key)
                for key in (
                    "charges",
                    "gross_cents",
                    "credits_cents",
                    "net_cents",
                    "severe",
                    "claims",
                    "claimed_cents",
                    "open_damaged",
                    "open_net_cents",
                )
            },
            "distinct_open_damaged": distinct_open,
            "months_touched": len(segments),
            "complete_months": sum(_complete_flags(segments)),
            "kits": len(entries),
            "kits_with_damage": sum(1 for e in entries if int(e["damaged"]) > 0),
            "empty_kits": sum(1 for e in entries if e["empty"]),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_points_per_month": fleet_trend["slope_points_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_kit": str(fastest["kit_code"]) if fastest else None,
            "highest_rate_kit": str(worst["kit_code"]) if worst else None,
        },
    }


kit_damage_trend = _rate_single_fn(
    kit_damage_trend_report, {"fleet_damaged": "damaged"}, exists=True
)


kit_damage_trend_rows = _scoped_rows_fn(
    "kit",
    "report is not a kit damage trend report",
    (
        "label",
        "customers",
        "returns",
        "whole",
        "partial",
        "damaged",
        "whole_damaged",
        "damage_rate_percent",
        "charges",
        "gross_cents",
        "credits_cents",
        "net_cents",
        "severe",
        "claims",
        "claimed_cents",
    ),
    entry_fields=("components", "empty", "rank", "kit_code", "direction"),
)
