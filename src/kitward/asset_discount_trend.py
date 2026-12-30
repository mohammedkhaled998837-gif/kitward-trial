"""Asset discount trend: monthly quote discount per asset over time.

Read-only cohort of reservations created in ``[starts_at,
ends_at)``, by UTC creation month. Distinct from discount
effectiveness (one cohort, banded by depth): this follows each
asset's discount month by month. List price is exact --
snapshotted daily rates times billable days (two-hour grace) --
and discount is list less stored ``quoted_cents``. The quote is
allocated across lines in proportion to list share (largest
fractional remainders first, ties by depot then asset code), so
every line carries the same depth to the cent instead of an even
split inventing a premium on the cheaper asset. No list price
splits evenly; line-less bookings are unattributed, never guessed.

A negative discount on a listed share is ``premium`` uplift, never
netted silently: gross discount and gross uplift sit beside the
net. ``no_list`` shares reconcile but enter neither gross figure.
Depth bands: ``shallow`` to 10 percent, ``standard`` to 25,
``deep`` to 50, ``extreme`` beyond. Conversion is ever confirmed
(audit trail, fulfilled status, or a rental). Depot/category are
current register values and may filter scope; every asset in
scope appears, retired/lost included. Months are zero-filled,
partial months ``complete: False``, never scaled. The trend is a
least-squares fit of monthly net discount; direction compares
slope with mean absolute discount (beyond 5%/month
``growing``/``declining``, else ``stable``), under two booked
months ``insufficient_data``. Rows rank by net discount, list,
code; ``limit`` caps the list only. Money and line-days reconcile
exactly: scope + unattributed + out-of-scope equals the window.
Scope reservation counts are incidences; window count is bookings.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_discount_trend_cohort import MONEY_KEYS as _MONEY_KEYS
from kitward.asset_discount_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.asset_discount_trend_cohort import add_share as _add_share
from kitward.asset_discount_trend_cohort import aggregates as _aggregates
from kitward.asset_discount_trend_cohort import allocate as _allocate
from kitward.asset_discount_trend_cohort import blank_month as _blank_month
from kitward.asset_discount_trend_reading import decorate as _decorate
from kitward.asset_discount_trend_reading import reasons as _reasons
from kitward.asset_discount_trend_reading import trend as _trend
from kitward.trend_engine import TrendSpec, register, spec_report, spec_rows
from kitward.trend_support import MONEY_DIRECTIONS as _DIRECTIONS
from kitward.trend_support import Instant as Instant
from kitward.trend_support import TrendCall
from kitward.trend_support import asset_scaffold_fn as _scaffold_fn
from kitward.trend_support import asset_trend_rows_fn as _rows_fn
from kitward.trend_support import asset_trend_single_fn as _single_fn
from kitward.trend_support import derived_money_report_fn as _report_fn
from kitward.trend_support import trend_extra_fn as _extra_fn

__all__ = [
    "SPEC",
    "_DIRECTIONS",
    "_MONEY_KEYS",
    "_SUM_KEYS",
    "Instant",
    "_add_share",
    "_allocate",
    "_blank_month",
    "_decorate",
    "_trend",
    "asset_discount_trend",
    "asset_discount_trend_report",
    "asset_discount_trend_rows",
]


_scaffold = _scaffold_fn(
    "daily_rate_cents", _aggregates, _blank_month, _SUM_KEYS, "reservation_count",
    _extra_fn(count_key="distinct_reservation_count", count_source="asset_reservations"),
    moment_fn=_checked_moment, rental_counts_key="scope_reservations_by_month",
    count_key="distinct_reservation_count")  # fmt: skip

_report = _report_fn(
    _scaffold,
    _SUM_KEYS,
    "discount_cents",
    (_decorate, _trend, _reasons),
    (
        ("share_of_scope_discount_percent", "%", "discount_cents", None),
        ("discount_percent", "%", "discount_cents", "list_cents"),
        ("gross_discount_percent", "%", "gross_discount_cents", "list_cents"),
        ("average_discount_per_reservation_cents", "/", "discount_cents", "reservation_count"),
        ("discount_per_line_day_cents", "/", "discount_cents", "line_days"),
        ("conversion_percent", "%", "converted_count", "reservation_count"),
    ),
    rank_keys=("discount_cents", "list_cents"),
    active_key="reservation_count",
    after=lambda data, entries: dict(
        window_reservation_count=data["window_reservation_count"],
        window_converted_count=int(data["window"]["converted_count"]),
        window_completed_count=int(data["window"]["completed_count"]),
    ),
    window_keys=(*_MONEY_KEYS, "line_days"),
)


def _build(call: TrendCall) -> dict[str, Any]:
    return _report(
        call.store,
        call.starts_at,
        call.ends_at,
        call.depot_code,
        call.category_code,
        call.limit,
    )


# The report definition: metric, scope and the attribution rule --
# the quote allocated across lines in proportion to list share.
SPEC = register(
    TrendSpec(
        metric="discount",
        scope="asset",
        attribution="proportional_list",
        report_name="asset_discount_trend_report",
        doc="Monthly quote-discount trend per asset; read-only. Bad instants,\n"
        "    reversed/empty or >10-year windows and unknown filters refused;\n"
        "    ``limit`` caps the list only.",
        options=("depot_code", "category_code", "limit"),
        build=_build,
        rows=_rows_fn("discount_cents", "asset_discount_trend_report"),
    )
)

asset_discount_trend_report = spec_report(SPEC)

asset_discount_trend = _single_fn(asset_discount_trend_report)

asset_discount_trend_rows = spec_rows(SPEC)
