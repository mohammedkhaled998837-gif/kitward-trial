"""Depot discount trend: monthly quote discounting per depot.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct
from discount effectiveness (one cohort figure with conversion
and yield): this follows discount depth month by month per
depot. A reservation belongs to its UTC creation month. List
price is exact per line -- snapshotted daily rate times billable
days (two-hour grace) -- and the stored ``quoted_cents`` splits
evenly across lines, the sign-carrying remainder to the first
line by depot then asset code, so each line's discount (its list
less its quoted share) lands at the depot the asset is homed at
and a cross-depot hire discounts at both depots. A negative line
discount is an uplift, carried gross beside gross discount and
never netted away silently; the net is list less quoted exactly.
A line with no list price is ``no_list``: its quoted share is
neither discount nor uplift. Depth bands per line share follow
discount effectiveness: ``premium`` below zero, ``none`` at
zero, ``shallow`` to 10 percent, ``standard`` to 25, ``deep``
to 50, ``extreme`` beyond. Association only: depth says what
was conceded at quote time, not what the concession bought, and
discount-code uses are not added -- a code folded into a booking
already sits inside ``quoted_cents``.

Depot/category are current register values: a category filter
narrows scope to lines in that category (excluded shares beside
scope as out-of-scope), a depot filter lists only that depot at
fleet rank with fleet totals. Line-less reservations are
unattributed (list zero, quoted whole), never guessed. Every
depot appears, inactive included; months are zero-filled and a
partly covered month is ``complete: False``, never scaled. The
trend is a least-squares fit of monthly net discount, exact
fractions at two decimals; direction compares slope with mean
absolute discount (beyond 5%/month ``growing``/``declining``,
else ``stable``), fewer than two booked months is
``insufficient_data``, momentum compares halves. Rows rank by
net discount, list, code; ``limit`` caps the list only. Money
reconciles exactly: scope + unattributed + out-of-scope equals
every window reservation. Scope reservation counts are line
incidences; the window count is reservations.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_revenue_trend import (
    _percent,
    _require_filter,
)
from kitward.depot_discount_trend_cohort import BANDS as _BANDS
from kitward.depot_discount_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.depot_discount_trend_cohort import add_share as _add_share
from kitward.depot_discount_trend_cohort import aggregates as _aggregates
from kitward.depot_discount_trend_cohort import blank_month as _blank_month
from kitward.depot_discount_trend_reading import DIRECTIONS as _DIRECTIONS
from kitward.depot_discount_trend_reading import decorate as _decorate
from kitward.depot_discount_trend_reading import reasons as _reasons
from kitward.depot_discount_trend_reading import trend as _trend
from kitward.scoped_trend_support import depot_entry_head as _depot_entry_head
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str

__all__ = [
    "_BANDS",
    "_DIRECTIONS",
    "_SUM_KEYS",
    "Instant",
    "_add_share",
    "_blank_month",
    "_decorate",
    "_trend",
    "depot_discount_trend",
    "depot_discount_trend_report",
    "depot_discount_trend_rows",
]


_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "depot",
    ("reservation_count",),
    scope_counts=(
        ("distinct_reservation_count", "scope_reservations_by_month"),
        ("customer_count", "scope_customers_by_month"),
        ("asset_count", "scope_assets_by_month"),
    ),
    entry_sum_keys=(),
)


def depot_discount_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly quote-discount trend per depot; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown
    filters refused; ``limit`` caps the list only. A depot filter
    keeps fleet rank and fleet totals."""
    win = _report_window(
        starts_at, ends_at, limit, depot_code, field="depot_code", moment_fn=_checked_moment
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    category = _require_filter(store, category_code, field="category")
    depots = _depot_register(store, "asset_count")
    _require_known_code(
        depots, wanted, message=f"depot {wanted!r} does not exist", code="depot_not_found"
    )
    data = _aggregates(store, start_text, end_text, segments, category)
    entries: list[dict[str, Any]] = []
    for depot, depot_id, months in _entity_month_rows(depots, data, segments, _blank_month):
        entries.append(
            dict(
                **_depot_entry_head(depot),
                registered_asset_count=int(depot["asset_count"]),
                booked_asset_count=len(data["depot_assets"].get(depot_id, set())),
                band_counts=data["bands"].get(depot_id, dict.fromkeys(_BANDS, 0)),
                months=months,
                distinct_reservation_count=len(data["depot_reservations"].get(depot_id, set())),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    fleet_months = _fleet_months(entries, data, segments)
    scope_discount = [int(fleet["discount_cents"]) for fleet in fleet_months]
    grand_discount = sum(scope_discount)
    for entry in entries:
        _decorate(entry["months"], scope_discount)
        entry.update(_trend(entry["months"]))
        discount = int(entry["discount_cents"])
        booked = int(entry["reservation_count"])
        entry["share_of_scope_discount_percent"] = _percent(discount, grand_discount)
        entry["discount_percent"] = _percent(discount, int(entry["list_cents"]))
        entry["gross_discount_percent"] = _percent(
            int(entry["gross_discount_cents"]), int(entry["list_cents"])
        )
        entry["discounted_share_percent"] = _percent(int(entry["discounted_count"]), booked)
        entry["average_discount_cents"] = _per_unit(discount, booked)
        distinct = int(entry["distinct_reservation_count"])
        entry["discount_per_reservation_cents"] = _per_unit(discount, distinct)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["discount_cents"]), -int(e["list_cents"]), e["depot_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "depot",
            entries,
            segments,
            "reservation_count",
            ranked=ranked,
            top_key="reservation_count",
        ),
        band_counts={band: sum(int(e["band_counts"][band]) for e in entries) for band in _BANDS},
        **_totals_sums(
            fleet_months, _SUM_KEYS, prefixes=("unattributed",), outside=outside, window=window
        ),
        direction_counts=direction_counts,
    )
    totals["window_distinct_reservation_count"] = data["window_reservation_count"]
    return _trend_report(
        ranked,
        "depot",
        win,
        fleet_months,
        totals,
        head=dict(depot_code=wanted, category_code=category),
    )


depot_discount_trend = _scoped_single_fn(depot_discount_trend_report, "depot", "depot_code")


depot_discount_trend_rows = _scoped_money_rows_fn(
    "depot", "discount_cents", "depot_discount_trend_report"
)
