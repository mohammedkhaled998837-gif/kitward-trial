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

from kitward.asset_revenue_trend import (
    _percent,
)
from kitward.depot_discount_trend_cohort import BANDS as _BANDS
from kitward.depot_discount_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.depot_discount_trend_cohort import add_share as _add_share
from kitward.depot_discount_trend_cohort import aggregates as _aggregates
from kitward.depot_discount_trend_cohort import blank_month as _blank_month
from kitward.depot_discount_trend_reading import decorate as _decorate
from kitward.depot_discount_trend_reading import reasons as _reasons
from kitward.depot_discount_trend_reading import trend as _trend
from kitward.depot_trend_report import decorate_money_entries as _decorate_money_entries
from kitward.depot_trend_report import depot_trend_report_fn
from kitward.scoped_trend_support import depot_entry_head as _depot_entry_head
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.trend_engine import TrendSpec, register, spec_report, spec_rows
from kitward.trend_support import MONEY_DIRECTIONS as _DIRECTIONS
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import TrendCall

Instant = datetime | str

__all__ = [
    "SPEC",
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


def _entry(
    depot: Any, depot_id: Any, months: list[dict[str, Any]], data: dict[str, Any], _extra: Any
) -> dict[str, Any]:
    return dict(
        **_depot_entry_head(depot),
        registered_asset_count=int(depot["asset_count"]),
        booked_asset_count=len(data["depot_assets"].get(depot_id, set())),
        band_counts=data["bands"].get(depot_id, dict.fromkeys(_BANDS, 0)),
        months=months,
        distinct_reservation_count=len(data["depot_reservations"].get(depot_id, set())),
        **_month_sums(months, _SUM_KEYS),
    )


def _finish(
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    data: dict[str, Any],
    segments: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    def entry_fields(entry: dict[str, Any], grand_discount: int) -> None:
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

    _decorate_money_entries(
        entries,
        fleet_months,
        scope_key="discount_cents",
        decorate=_decorate,
        trend=_trend,
        entry_fields=entry_fields,
        reasons=_reasons,
    )
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["discount_cents"]), -int(e["list_cents"]), e["depot_code"]),
    )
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
            fleet_months,
            _SUM_KEYS,
            prefixes=("unattributed",),
            outside=data["outside"],
            window=data["window"],
        ),
        direction_counts=_money_direction_counts(entries),
    )
    totals["window_distinct_reservation_count"] = data["window_reservation_count"]
    return ranked, totals


_factory_report, _, _factory_rows = depot_trend_report_fn(
    name="depot_discount_trend_report",
    doc="Monthly quote-discount trend per depot; read-only. Bad "
    "instants, reversed/empty or >10-year windows and unknown "
    "filters refused; ``limit`` caps the list only. A depot filter "
    "keeps fleet rank and fleet totals.",
    blank_month=_blank_month,
    sum_keys=_SUM_KEYS,
    count_keys=("reservation_count",),
    fleet_kwargs=dict(
        scope_counts=(
            ("distinct_reservation_count", "scope_reservations_by_month"),
            ("customer_count", "scope_customers_by_month"),
            ("asset_count", "scope_assets_by_month"),
        ),
        entry_sum_keys=(),
    ),
    load=lambda store, win, category: (
        _aggregates(store, _CohortWindow(win[4], win[5], win[6]), category),
        None,
    ),
    entry=_entry,
    finish=_finish,
    rows_key="discount_cents",
)


def _build(call: TrendCall) -> dict[str, Any]:
    return _factory_report(
        call.store,
        call.starts_at,
        call.ends_at,
        depot_code=call.depot_code,
        category_code=call.category_code,
        limit=call.limit,
    )


# The report definition: metric, scope and the attribution rule --
# the quote split evenly across lines, remainder to the first.
SPEC = register(
    TrendSpec(
        metric="discount",
        scope="depot",
        attribution="even_split",
        report_name="depot_discount_trend_report",
        doc="Monthly quote-discount trend per depot; read-only. Bad "
        "instants, reversed/empty or >10-year windows and unknown "
        "filters refused; ``limit`` caps the list only. A depot filter "
        "keeps fleet rank and fleet totals.",
        options=("depot_code", "category_code", "limit"),
        build=_build,
        rows=_factory_rows,
    )
)

depot_discount_trend_report = spec_report(SPEC)

depot_discount_trend = _scoped_single_fn(depot_discount_trend_report, "depot", "depot_code")

depot_discount_trend_rows = spec_rows(SPEC)
