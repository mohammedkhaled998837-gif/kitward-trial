"""Category damage trend: which kinds of kit keep coming back damaged?

The asset damage trend reads the damaged-return share per machine
and the category late trend reads late returns per category. This
joins the two per category: of the rentals returned in each UTC
month, what share came back with a positive damage charge for each
category, and is that share rising or falling, with the money
beside the rate. The cohort is rentals whose ``returned_at`` falls
in the half-open window, whenever they were checked out. A rental
counts once per category it touches and once in the fleet month,
so a generator-and-drill hire is one return for each category and
one for the fleet; ``lines`` beside the count is the asset lines
behind it. Line-less returned rentals are unattributed, never
invented into a category. A return is ``damaged`` when its rental
carries at least one positive ``damage`` charge, whenever that
charge was recorded -- the cohort reads the ledger as it stands
now, so a charge booked after the window for a return inside it
still counts, and a later credit shows beside the gross rather
than erasing the incident. Gross, credits (negative damage
charges) and net stay apart. Each figure splits evenly across the
rental's lines, truncating division with the sign-carrying
remainder on the first line by depot then asset code, the house
split rule, and a category collects its lines' shares, so category
shares plus the unattributed figure reconcile to the fleet.
``charges`` counts damage charge rows once per category touched.
Damage already charged on rentals still out at the window end is
counted per category beside the trend -- open exposure, not
history -- and never enters the rate. Trend reads the monthly
damage rate in percentage points over returned months only -- a
month with no returns has no rate, never zero percent -- with an
exact least-squares slope against calendar month index, so gaps
count: ``strong_worsening`` at five points a month, ``worsening``
at one, improvements mirrored, ``stable`` between, under three
returned months ``insufficient_data``, never returned
``no_returns``. Halves and momentum pool damaged over returns.
Every category appears zero-filled; category/depot are current
register values and the depot filter narrows to rentals with a
line homed there. Ten-year cap; ``limit`` caps the ranked list
only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_damage_trend import _SEVERE_NET_CENTS, DIRECTIONS, _trend
from kitward.category_damage_trend_cohort import collect as _collect
from kitward.category_damage_trend_cohort import open_damage as _open_damage
from kitward.category_damage_trend_entry import category_entries as _category_entries
from kitward.category_demand_trend import (
    MONTH_NAMES,
    _checked_limit,
    _full_month_seconds,
    _percent,
)
from kitward.scoped_trend_support import depot_filter as _depot_filter
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.store import Store
from kitward.timeparse import format_instant

Instant = datetime | str

__all__ = [
    "Instant",
    "category_damage_trend",
    "category_damage_trend_report",
    "category_damage_trend_rows",
]


def category_damage_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Damage trend per category; read-only, zero-filled, ranked by damaged."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    depot = _depot_filter(store, depot_code)
    cap = _checked_limit(limit)
    by_category, fleet, unattributed = _collect(store, starts, ends, month_index, depot)
    open_damage, fleet_open = _open_damage(store, ends, depot)
    attributed_damaged = sum(_total(months, "damaged") for months in by_category.values())
    attributed_net = sum(_total(months, "net_cents") for months in by_category.values())
    fleet_trend = _trend(fleet, labels)
    register = store.fetch_all(
        "SELECT categories.code AS code, COUNT(assets.id) AS assets, "
        "SUM(CASE WHEN assets.status NOT IN ('retired', 'lost') THEN 1 ELSE 0 END) "
        "AS rentable FROM categories "
        "LEFT JOIN assets ON assets.category_id = categories.id "
        "GROUP BY categories.code ORDER BY categories.code"
    )
    entries = _category_entries(
        register,
        by_category,
        len(segments),
        labels,
        attributed_damaged,
        attributed_net,
        open_damage,
    )
    fastest, worst = _finish_exact(
        entries, slope_key="_exact_slope", rate_key="_exact_rate", event_key="damaged"
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "depot_code": depot,
        "severe_net_cents": _SEVERE_NET_CENTS,
        "months": [
            {
                "year": year,
                "month": month,
                "name": MONTH_NAMES[month - 1],
                "label": labels[pos],
                "exposure_seconds": exposure[pos],
                "complete": exposure[pos] == _full_month_seconds(year, month),
                "returns": int(fleet[pos]["returns"]),
                "lines": int(fleet[pos]["lines"]),
                "damaged": int(fleet[pos]["damaged"]),
                "damage_rate_percent": _percent(
                    int(fleet[pos]["damaged"]), int(fleet[pos]["returns"])
                ),
                "gross_cents": int(fleet[pos]["gross_cents"]),
                "credits_cents": int(fleet[pos]["credits_cents"]),
                "net_cents": int(fleet[pos]["net_cents"]),
                "unattributed_returns": int(unattributed[pos]["returns"]),
                "unattributed_damaged": int(unattributed[pos]["damaged"]),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "categories": entries[:cap] if cap is not None else entries,
        "totals": {
            "returns": fleet_trend["returns"],
            "attributed_returns": sum(int(e["returns"]) for e in entries),
            "unattributed_returns": _total(unattributed, "returns"),
            "unattributed_damaged": _total(unattributed, "damaged"),
            "unattributed_net_cents": _total(unattributed, "net_cents"),
            "lines": _total(fleet, "lines"),
            "damaged": fleet_trend["damaged"],
            "attributed_damaged": attributed_damaged,
            "clean": fleet_trend["clean"],
            "damage_rate_percent": fleet_trend["damage_rate_percent"],
            "charges": _total(fleet, "charges"),
            "attributed_charges": sum(int(e["charges"]) for e in entries),
            "gross_cents": _total(fleet, "gross_cents"),
            "gross_share_cents": sum(int(e["gross_cents"]) for e in entries),
            "credits_cents": _total(fleet, "credits_cents"),
            "credits_share_cents": sum(int(e["credits_cents"]) for e in entries),
            "net_cents": _total(fleet, "net_cents"),
            "net_share_cents": attributed_net,
            "severe": _total(fleet, "severe"),
            "attributed_severe": sum(int(e["severe"]) for e in entries),
            "open_damaged": fleet_open["open_damaged"],
            "attributed_open_damaged": sum(int(e["open_damaged"]) for e in entries),
            "open_net_cents": fleet_open["open_net_cents"],
            "open_net_share_cents": sum(int(e["open_net_cents"]) for e in entries),
            "months_touched": len(segments),
            "complete_months": sum(
                1
                for pos, (year, month, _) in enumerate(segments)
                if exposure[pos] == _full_month_seconds(year, month)
            ),
            "categories": len(entries),
            "categories_with_damage": sum(1 for e in entries if int(e["damaged"]) > 0),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_points_per_month": fleet_trend["slope_points_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_category": str(fastest["category_code"]) if fastest else None,
            "highest_rate_category": str(worst["category_code"]) if worst else None,
        },
    }


category_damage_trend = _rate_single_fn(
    category_damage_trend_report,
    {"fleet_damaged": "damaged"},
    head=("depot_code",),
    pick=True,
    exists=True,
)


category_damage_trend_rows = _scoped_rows_fn(
    "category",
    "report is not a category damage trend report",
    (
        "label",
        "returns",
        "lines",
        "damaged",
        "clean",
        "damage_rate_percent",
        "charges",
        "gross_cents",
        "credits_cents",
        "net_cents",
        "max_net_cents",
        "severe",
        "customers",
    ),
    entries_key="categories",
)
