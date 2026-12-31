"""Discount effectiveness: what quote discounts bought, exactly.

Read-only cohort over reservations created in ``[starts_at, ends_at)``.
List price is exact: snapshotted daily rates times billable days
(two-hour grace). A booking's discount is list less stored
``quoted_cents``; a negative discount is an uplift, named ``premium``
and never netted away silently: totals carry gross discount and
gross uplift beside the net. Depth bands: ``premium`` below zero,
``none`` at zero, ``shallow`` to 10 percent, ``standard`` to 25,
``deep`` to 50, ``extreme`` beyond, ``no_list`` when list is zero.

Each band reports conversion (ever confirmed, from the audit trail,
so confirmed-then-cancelled still converted), completion,
cancellation, realized revenue per line-day and cash collection;
the discounted cohort is compared with the undiscounted cohort.
Association, not causation: discounted bookings differ in mix, and
nothing here estimates what the same booking would have done at
list price. A band assessment says only whether it converted and
yielded at least as well as the undiscounted baseline,
``insufficient_data`` below three bookings or without a baseline.
Realized is net ``rental`` charges whenever recorded; deposits are
custody, never revenue. Depot/category use the first line by depot
then asset code. Discount-code uses sit beside the quote figures,
never added: a code folded into a booking already sits inside
``quoted_cents``. Unreadable code markers are counted, not guessed.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import assign_ranks as _assign_ranks
from kitward.asset_report_support import band_counts as _band_counts
from kitward.discount_effectiveness_cohort import cohort as _cohort
from kitward.discount_effectiveness_scoring import BANDS as _BANDS
from kitward.discount_effectiveness_scoring import assessment as _assessment
from kitward.discount_effectiveness_scoring import code_usage as _code_usage
from kitward.discount_effectiveness_scoring import difference as _difference
from kitward.discount_effectiveness_scoring import percent as _percent
from kitward.discount_effectiveness_scoring import summary as _summary
from kitward.store import Store
from kitward.timeparse import Instant as Instant
from kitward.timeparse import format_instant
from kitward.trend_support import TrendCall, checked_window, trend_report
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import discount_band as _band
from kitward.trend_support import filtered_by_scope as _filtered_by_scope
from kitward.trend_support import known_code as _known_code
from kitward.trend_support import moment as _moment
from kitward.trend_support import report_rows as _report_rows
from kitward.trend_support import single_reservation as _single_reservation


@trend_report("customer_code", "depot_code", "category_code", "limit")
def discount_effectiveness_report(call: TrendCall) -> dict[str, Any]:
    """Discount effectiveness for reservations created in the window.

    Read-only. ``limit`` caps the deepest-first list only; totals,
    bands and comparison cover the whole cohort. Unknown filters
    are typed not-found, never an empty report.
    """
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    start, end, _ = checked_window(starts_at, ends_at, moment_fn=_moment)
    limit = _checked_limit(call.limit)
    customer = _known_code(store, "customers", call.customer_code, field="customer")
    depot = _known_code(store, "depots", call.depot_code, field="depot")
    category = _known_code(store, "categories", call.category_code, field="category")
    entries = _cohort(
        store,
        "r.created_at >= ? AND r.created_at < ?",
        (format_instant(start), format_instant(end)),
    )
    entries = _filtered_by_scope(entries, customer, depot, category)
    # Cohorts are band-based so no-list bookings sit in none of them.
    disc = [e for e in entries if e["band"] in ("shallow", "standard", "deep", "extreme")]
    full = [e for e in entries if e["band"] == "none"]
    premium = [e for e in entries if e["band"] == "premium"]
    bands = []
    for band in _BANDS:
        members = [e for e in entries if e["band"] == band]
        row: dict[str, Any] = {"band": band, **_summary(members)}
        row["assessment"] = (
            _assessment(members, full)
            if band in ("shallow", "standard", "deep", "extreme")
            else None
        )
        bands.append(row)
    totals = _summary(entries)
    totals.update(band_counts=_band_counts(entries, _BANDS))
    totals.update(discounted_reservations=len(disc), undiscounted_reservations=len(full))
    totals.update(premium_reservations=len(premium))
    totals.update(
        discount_share_of_realized_percent=_percent(
            int(totals["gross_discount_cents"]), int(totals["realized_cents"])
        )
    )
    comparison: dict[str, Any] = dict(discounted=_summary(disc), premium=_summary(premium))
    comparison.update(undiscounted=_summary(full))
    comparison.update(conversion_difference_points=_difference(disc, full, "conversion"))
    comparison.update(completion_difference_points=_difference(disc, full, "completion"))
    comparison.update(collection_difference_points=_difference(disc, full, "collection"))
    comparison.update(realized_per_line_day_difference_cents=_difference(disc, full, "yield"))
    flags = [
        (any(e["band"] == "extreme" for e in entries), "extreme_discounts_present"),
        (any(e["band"] == "deep" for e in entries), "deep_discounts_present"),
        (
            (comparison["conversion_difference_points"] or 0) < 0,
            "discounted_conversion_below_undiscounted",
        ),
        (
            (comparison["realized_per_line_day_difference_cents"] or 0) < 0,
            "discounted_yield_below_undiscounted",
        ),
        (bool(totals["band_counts"]["no_list"]), "no_list_bookings_present"),
    ]
    reasons = [name for applies, name in flags if applies]

    def depth(entry: dict[str, Any]) -> Fraction:
        if int(entry["list_cents"]) <= 0:
            return Fraction(-1)
        return Fraction(int(entry["discount_cents"]), int(entry["list_cents"]))

    ranked = sorted(
        entries, key=lambda e: (-depth(e), -int(e["discount_cents"]), int(e["reservation_id"]))
    )
    _assign_ranks(ranked)
    selected = ranked[:limit] if limit is not None else ranked
    report: dict[str, Any] = dict(totals=totals, bands=bands, comparison=comparison)
    report.update(starts_at=format_instant(start), ends_at=format_instant(end))
    report.update(filters=dict(customer_code=customer, depot_code=depot, category_code=category))
    report.update(discount_codes=_code_usage(store, start, end), reasons=reasons)
    report.update(reservations=selected, reservation_count=len(selected))
    report.update(truncated=len(selected) < len(entries))
    return report


def reservation_discount_effectiveness(store: Store, reservation_id: int) -> dict[str, Any]:
    """One booking's discount entry; rank is ``None`` alone."""
    return _single_reservation(
        store, reservation_id, _cohort, lambda entry: {**entry, "rank": None}
    )


def discount_effectiveness_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten deepest-first reservations; a report ``limit`` limits
    rows too, totals stay on the report."""
    return _report_rows(
        report,
        "reservations",
        "not a discount effectiveness report",
        ("reservation_id", "band"),
        [
            "rank",
            "reservation_id",
            "customer_code",
            "status",
            "outcome",
            "ever_confirmed",
            "provisional",
            "depot_code",
            "category_code",
            "billable_days",
            "line_days",
            "list_cents",
            "quoted_cents",
            "discount_cents",
            "discount_percent",
            "band",
            "realized_cents",
            "billed_cents",
            "cash_cents",
            "writeoff_cents",
            "outstanding_cents",
        ],
        get=True,
    )


__all__ = [
    "_BANDS",
    "_band",
    "discount_effectiveness_report",
    "discount_effectiveness_rows",
    "reservation_discount_effectiveness",
]
