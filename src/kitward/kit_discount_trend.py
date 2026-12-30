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

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_discount_trend import (
    _MONEY_KEYS,
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.asset_revenue_trend import _percent
from kitward.kit_discount_trend_cohort import PREFIXES as _PREFIXES
from kitward.kit_discount_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str

__all__ = [
    "Instant",
    "kit_discount_trend",
    "kit_discount_trend_report",
    "kit_discount_trend_rows",
]


_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "kit",
    ("reservation_count",),
    beside_counts=("customer_count",),
    beside_prefixes=_PREFIXES,
    beside_extra_keys=("distinct_reservation_count",),
    beside_after_counts=("distinct_reservation_count",),
)


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    return _money_reasons(
        entry,
        ("discount_growing", "discount_declining", "reservation_count", "no_reservations"),
        (bool(entry["deep_count"]), "deep_discounts_present"),
        (bool(entry["extreme_count"]), "extreme_discounts_present"),
        (bool(entry["premium_count"]), "premium_present"),
        (bool(entry["no_list_count"]), "no_list_present"),
        (
            int(entry["reservation_count"]) >= 3
            and int(entry["converted_count"]) * 2 < int(entry["reservation_count"]),
            "low_conversion",
        ),
        (bool(entry["reservation_count"]) and not entry["whole_reservation_count"], "never_whole"),
        (bool(entry["empty"]), "empty"),
        (bool(entry["unrentable_components"]), "unrentable_component"),
    )


def kit_discount_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly quote-discount trend per kit; read-only. Bad instants,
    reversed/empty or >10-year windows refused; ``kit_code`` lists
    only that kit at its fleet rank (unknown ``kit_not_found``);
    ``limit`` caps the list only."""
    win = _report_window(
        starts_at, ends_at, limit, kit_code, field="kit_code", moment_fn=_checked_moment
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    data = _aggregates(store, start_text, end_text, segments, components, kits_of_asset)
    entries: list[dict[str, Any]] = []
    for kit, kit_id, months in _entity_month_rows(
        kits,
        data,
        segments,
        _blank_month,
        ("whole_reservation_count", "partial_reservation_count"),
    ):
        members = components[kit_id]
        entries.append(
            dict(
                **_kit_entry_head(kit, members),
                months=months,
                distinct_reservation_count=len(data["kit_bookings"].get(kit_id, set())),
                customer_count=len(data["kit_customers"].get(kit_id, set())),
                whole_reservation_count=sum(int(m["whole_reservation_count"]) for m in months),
                partial_reservation_count=sum(int(m["partial_reservation_count"]) for m in months),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    # distinct_reservation_count after the beside sums: bookings
    # touching a kitted asset, not the incidence count the beside
    # loop wrote under the same name.
    fleet_months = _fleet_months(entries, data, segments, beside=data["beside"])
    attributed_discount = [int(fleet["discount_cents"]) for fleet in fleet_months]
    grand_discount = sum(attributed_discount)
    for entry in entries:
        _decorate(entry["months"], attributed_discount)
        for month in entry["months"]:
            month["share_of_attributed_discount_percent"] = month.pop(
                "share_of_scope_discount_percent"
            )
        entry.update(_trend(entry["months"]))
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
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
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
    return _trend_report(ranked, "kit", win, fleet_months, totals, head=dict(kit_code=wanted))


kit_discount_trend = _scoped_single_fn(kit_discount_trend_report, "kit", "kit_code")


kit_discount_trend_rows = _scoped_money_rows_fn(
    "kit", "discount_cents", "kit_discount_trend_report"
)
