"""Category discount trend: monthly quote discounting per category.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct
from discount effectiveness (one cohort figure with conversion
and yield): this follows discount depth month by month per
category. A reservation belongs to its UTC creation month. List
price is exact per line -- snapshotted daily rate times billable
days (two-hour grace) -- and the stored ``quoted_cents`` splits
evenly across lines, the sign-carrying remainder to the first
line by depot then asset code, so each line's discount (its list
less its quoted share) lands in the asset's category and a
mixed-category hire discounts in both categories. A negative
line discount is an uplift, carried gross beside gross discount
and never netted away silently; the net is list less quoted
exactly. A line with no list price is ``no_list``: its quoted
share is neither discount nor uplift. Depth bands per line share
follow discount effectiveness: ``premium`` below zero, ``none``
at zero, ``shallow`` to 10 percent, ``standard`` to 25, ``deep``
to 50, ``extreme`` beyond. Association only: depth says what
was conceded at quote time, not what the concession bought, and
discount-code uses are not added -- a code folded into a booking
already sits inside ``quoted_cents``.

Category/depot are current register values: a depot filter
narrows scope to lines homed there (excluded shares beside
scope as out-of-scope), a category filter lists only that
category at fleet rank with fleet totals. Line-less reservations
are unattributed (list zero, quoted whole), never guessed.
Every category appears, empty included; months are zero-filled
and a partly covered month is ``complete: False``, never
scaled. The trend is a least-squares fit of monthly net
discount, exact fractions at two decimals; direction compares
slope with mean absolute discount (beyond 5%/month
``growing``/``declining``, else ``stable``), fewer than two
booked months is ``insufficient_data``, momentum compares
halves. Rows rank by net discount, list, code; ``limit`` caps
the list only. Money reconciles exactly: scope + unattributed
+ out-of-scope equals every window reservation. Scope
reservation counts are line incidences; the window count is
reservations.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.category_discount_trend_cohort import aggregates as _aggregates
from kitward.depot_discount_trend import (
    _BANDS,
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.scoped_trend_support import category_entry_head as _category_entry_head
from kitward.scoped_trend_support import category_register as _category_register
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.trend_support import percent as _percent
from kitward.trend_support import require_filter as _require_filter

Instant = datetime | str

__all__ = [
    "Instant",
    "category_discount_trend",
    "category_discount_trend_report",
    "category_discount_trend_rows",
]

_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "category",
    ("reservation_count",),
    scope_counts=(
        ("distinct_reservation_count", "scope_reservations_by_month"),
        ("customer_count", "scope_customers_by_month"),
        ("asset_count", "scope_assets_by_month"),
    ),
    entry_sum_keys=(),
)


def category_discount_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly quote-discount trend per category; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown
    filters refused; ``limit`` caps the list only. A category
    filter keeps fleet rank and fleet totals."""
    _start, _end, checked_limit, wanted, start_text, end_text, segments = _report_window(
        starts_at, ends_at, limit, category_code, field="category_code", moment_fn=_checked_moment
    )
    depot = _require_filter(store, depot_code, field="depot")
    categories = _category_register(store)
    _require_known_code(
        categories, wanted, message=f"category {wanted!r} does not exist", code="category_not_found"
    )
    data = _aggregates(store, start_text, end_text, segments, depot)
    monthly: dict[tuple[int, str], dict[str, Any]] = data["monthly"]
    entries: list[dict[str, Any]] = []
    for category in categories:
        category_id = int(category["id"])
        months = [
            dict(monthly.get((category_id, str(s["month"]))) or _blank_month(s)) for s in segments
        ]
        entries.append(
            dict(
                **_category_entry_head(category),
                booked_asset_count=len(data["category_assets"].get(category_id, set())),
                discounts_after_retirement=category_id in data["retired_discounts"],
                band_counts=data["bands"].get(category_id, dict.fromkeys(_BANDS, 0)),
                months=months,
                distinct_reservation_count=len(
                    data["category_reservations"].get(category_id, set())
                ),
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
        key=lambda e: (-int(e["discount_cents"]), -int(e["list_cents"]), e["category_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "category",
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
    return _scoped_report(
        ranked,
        code_key="category_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(category_code=wanted, depot_code=depot),
        entries_key="categories",
    )


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    bands = entry["band_counts"]
    return _money_reasons(
        entry,
        ("discount_growing", "discount_declining", "reservation_count", "no_bookings"),
        (bool(bands["extreme"]), "extreme_discounts_present"),
        (bool(bands["deep"]), "deep_discounts_present"),
        (bool(entry["premium_count"]), "premium_present"),
        (bool(entry["no_list_count"]), "no_list_present"),
        (bool(entry["discounts_after_retirement"]), "discounts_after_retirement"),
        (not entry["registered_asset_count"], "empty_category"),
    )


category_discount_trend = _scoped_single_fn(
    category_discount_trend_report,
    "category",
    "category_code",
    entries_key="categories",
)


category_discount_trend_rows = _scoped_money_rows_fn(
    "category", "discount_cents", "category_discount_trend_report", entries_key="categories"
)
