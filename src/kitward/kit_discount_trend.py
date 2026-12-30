"""Kit discount trend: monthly quote discount per kit over time.

Read-only cohort of reservations created in ``[starts_at,
ends_at)``, by UTC creation month. Distinct from discount
effectiveness (one cohort, banded by depth) and the kit charge
trend (what charges are made of): this follows each kit's quote
discount month by month. List price is exact -- snapshotted daily
rates times billable days (two-hour grace) -- and discount is
list less stored ``quoted_cents``, allocated across lines in
proportion to list share (largest fractional remainders first,
ties by depot then asset code), so every line carries the same
depth to the cent. No list price splits evenly.

Each line's share lands in full in every kit containing that asset
under the current register, so a shared component counts in each
of its kits and kit figures are kit-attributed, never a partition
of the window. A negative discount on a listed share is
``premium`` uplift, never netted silently: gross discount and
gross uplift sit beside the net, and ``no_list`` shares reconcile
but enter neither gross figure. Depth bands: ``shallow`` to 10
percent, ``standard`` to 25, ``deep`` to 50, ``extreme`` beyond.
Conversion is ever confirmed (audit trail, fulfilled status, or a
rental), so confirmed-then-cancelled still converted. A booking
touches a kit when any line names a component; it is whole when
its lines include every component, partial otherwise. Reservation
counts are component incidences; whole/partial tally once per
booking per kit.

Beside the attributed figures, ``distinct_*`` counts each share on
a kitted asset once, ``unkitted_*`` the shares on assets in no kit
and ``unattributed_*`` line-less bookings (list zero, quoted
whole); those three reconcile exactly to every window booking's
list, quoted, discount, gross figures and line-days. Months are
zero-filled, partial months ``complete: False``, never scaled.
The trend is a least-squares fit of monthly net discount;
direction compares slope with mean absolute discount (beyond
5%/month ``growing``/``declining``, else ``stable``), under two
booked months ``insufficient_data``. Every registered kit
appears, empty included; rank by net discount, list, code, a kit
filter keeps the fleet rank and ``limit`` caps the list only.
Fleet months and totals always cover every kit. Discount-code
uses are not added: a code folded into a booking already sits
inside ``quoted_cents``; association only, no causal claim.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_discount_trend import (
    _MONEY_KEYS,
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.asset_revenue_trend import _percent
from kitward.kit_discount_trend_cohort import aggregates as _aggregates
from kitward.kit_trend_report import MonthRows, TrendData
from kitward.kit_trend_report import decorate_entries as _decorate_entries
from kitward.kit_trend_report import kit_trend_report_fn as _kit_trend_report_fn
from kitward.scoped_trend_support import BESIDE_PREFIXES as _PREFIXES
from kitward.scoped_trend_support import kit_entry_fn as _kit_entry_fn
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.trend_engine import TrendSpec, register, spec_report, spec_rows
from kitward.trend_support import TrendCall

Instant = datetime | str

__all__ = [
    "SPEC",
    "Instant",
    "kit_discount_trend",
    "kit_discount_trend_report",
    "kit_discount_trend_rows",
]


_reasons = _reasons_fn(
    ("discount_growing", "discount_declining", "reservation_count", "no_reservations"),
    lambda e: (bool(e["deep_count"]), "deep_discounts_present"),
    lambda e: (bool(e["extreme_count"]), "extreme_discounts_present"),
    lambda e: (bool(e["premium_count"]), "premium_present"),
    lambda e: (bool(e["no_list_count"]), "no_list_present"),
    lambda e: (
        int(e["reservation_count"]) >= 3
        and int(e["converted_count"]) * 2 < int(e["reservation_count"]),
        "low_conversion",
    ),
    lambda e: (bool(e["reservation_count"]) and not e["whole_reservation_count"], "never_whole"),
    lambda e: (bool(e["empty"]), "empty"),
    lambda e: (bool(e["unrentable_components"]), "unrentable_component"),
)


_entry = _kit_entry_fn(
    counts=(("distinct_reservation_count", "kit_bookings"), ("customer_count", "kit_customers")),
    whole=("whole_reservation_count", "partial_reservation_count"),
    sum_keys=_SUM_KEYS,
)


def _finish(
    entries: MonthRows, fleet_months: MonthRows, data: TrendData, segments: MonthRows, _extra: Any
) -> tuple[MonthRows, TrendData]:
    # distinct_reservation_count after the beside sums: bookings
    # touching a kitted asset, not the incidence count the beside
    # loop wrote under the same name.
    attributed_discount = [int(fleet["discount_cents"]) for fleet in fleet_months]
    grand_discount = sum(attributed_discount)

    def _fill(entry: TrendData) -> None:
        discount = int(entry["discount_cents"])
        reservations = int(entry["reservation_count"])
        line_days = int(entry["line_days"])
        entry["share_of_attributed_discount_percent"] = _percent(discount, grand_discount)
        entry["discount_percent"] = _percent(discount, int(entry["list_cents"]))
        entry["gross_discount_percent"] = _percent(
            int(entry["gross_discount_cents"]), int(entry["list_cents"])
        )
        entry["average_discount_per_reservation_cents"] = _per_unit(discount, reservations)
        entry["discount_per_line_day_cents"] = _per_unit(discount, line_days)
        entry["conversion_percent"] = _percent(int(entry["converted_count"]), reservations)

    _decorate_entries(
        entries, fleet_months, _decorate, _trend, attributed_discount, "discount", _reasons, _fill
    )
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["discount_cents"]), -int(e["list_cents"]), e["kit_code"]),
    )
    window = data["window"]
    totals = dict(
        **_totals_head("kit", entries, segments, "reservation_count", empty=True),
        **_totals_sums(
            fleet_months,
            _SUM_KEYS,
            prefixes=_PREFIXES,
            between={
                f"{prefix}_distinct_reservation_count": sum(
                    int(f[f"{prefix}_distinct_reservation_count"]) for f in fleet_months
                )
                for prefix in _PREFIXES
            },
            window=window,
            window_keys=(*_MONEY_KEYS, "line_days"),
        ),
        window_reservation_count=data["window_reservation_count"],
        window_converted_count=data["window_converted_count"],
        window_completed_count=data["window_completed_count"],
        direction_counts=_money_direction_counts(entries),
    )
    return ranked, totals


_DOC = """Monthly quote-discount trend per kit; read-only. Bad instants,
    reversed/empty or >10-year windows refused; ``kit_code`` lists
    only that kit at its fleet rank (unknown ``kit_not_found``);
    ``limit`` caps the list only."""


_factory_report, _, _factory_rows = _kit_trend_report_fn(
    "kit_discount_trend_report",
    _DOC,
    _blank_month,
    _SUM_KEYS,
    ("reservation_count",),
    _entry,
    _finish,
    "discount_cents",
    fleet_kwargs=dict(
        beside_counts=("customer_count",),
        beside_prefixes=_PREFIXES,
        beside_extra_keys=("distinct_reservation_count",),
        beside_after_counts=("distinct_reservation_count",),
    ),
    aggregates=_aggregates,
    defaults=("whole_reservation_count", "partial_reservation_count"),
)


def _build(call: TrendCall) -> dict[str, Any]:
    return _factory_report(
        call.store,
        call.starts_at,
        call.ends_at,
        kit_code=call.kit_code,
        limit=call.limit,
    )


# The report definition: metric, scope and the attribution rule --
# proportional to list share, in full in every kit holding the line.
SPEC = register(
    TrendSpec(
        metric="discount",
        scope="kit",
        attribution="proportional_list_full_each_kit",
        report_name="kit_discount_trend_report",
        doc=_DOC,
        options=("kit_code", "limit"),
        build=_build,
        rows=_factory_rows,
    )
)

kit_discount_trend_report = spec_report(SPEC)

kit_discount_trend = _scoped_single_fn(kit_discount_trend_report, "kit", "kit_code")

kit_discount_trend_rows = spec_rows(SPEC)
