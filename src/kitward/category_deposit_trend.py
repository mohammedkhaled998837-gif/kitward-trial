"""Category deposit trend: monthly deposit custody movement per category.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
deposit aging (custody still held at an instant) and the payment
trend (settlement cash): this reads how deposit custody *moves*
through each category month by month -- deposits taken at checkout
against deposit refunds handed back, and whether the net movement
into custody is growing. A deposit belongs to its rental's UTC
checkout month at its recorded ``deposit_held_cents``; a refund
belongs to the UTC month it was recorded and is a refund payment
carrying the ``deposit refund`` marker, matched case-insensitively
exactly as the ledger matches it. Ordinary refunds are settlement
money, never custody, and are totalled beside the window figures
as excluded, never netted. Both flows split evenly across the
rental's lines, the sign-carrying remainder to the first line by
depot then asset code; each line's share lands in the asset's
category, so a mixed hire moves custody in both categories.
Line-less rentals are unattributed, never guessed. Category/depot
are current register values; a depot filter narrows scope to lines
homed there, a category filter lists only that category at fleet
rank. Every category appears, empty included.

Honest limits: refunds carry no business instant, only the time
they were recorded, so a refund month is a recording month.
Cumulative movement is movement inside the window only, not a
custody balance -- custody taken before the window is unknown
here, so refunds may legitimately exceed deposits taken in a
month. Zero-deposit rentals move no custody and are not counted.

Months are zero-filled; a partly covered month is ``complete:
False``, never scaled. The trend is a least-squares fit of monthly
net movement, exact fractions at two decimals; direction compares
slope with mean absolute net movement (beyond 5%/month
``growing``/``declining``, else ``stable``), fewer than two active
months is ``insufficient_data``, momentum compares halves. Rows
rank by deposits taken, net movement, code; ``limit`` caps the
list only. Money reconciles exactly: scope + unattributed +
out-of-scope equals every window flow. Scope counts are line
incidences; window counts are rental/payment rows.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.category_deposit_trend_cohort import aggregates as _aggregates
from kitward.depot_deposit_trend import _SUM_KEYS, _blank_month, _decorate, _trend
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
    "category_deposit_trend",
    "category_deposit_trend_report",
    "category_deposit_trend_rows",
]

_fleet_months = _scoped_fleet_months_fn(
    _blank_month, _SUM_KEYS, "category", ("deposit_count", "refund_count")
)


def _reasons(entry: Mapping[str, Any]) -> list[str]:  # deterministic, fixed order
    taken, refunded = int(entry["taken_cents"]), int(entry["refunded_cents"])
    active = bool(entry["deposit_count"] or entry["refund_count"])
    return _money_reasons(
        entry,
        ("custody_growing", "custody_shrinking", None, "no_deposits"),
        (refunded > taken and refunded > 0, "refunds_exceed_taken"),
        (taken > 0 and refunded * 2 > taken, "refund_heavy"),
        (taken > 0 and not refunded, "zero_refunds"),
        (bool(entry["retired_asset_deposit"]), "retired_asset_deposits"),
        (not entry["registered_asset_count"], "empty_category"),
        empty_check=(not active, "no_deposits"),
        active=active,
    )


def category_deposit_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly deposit custody movement per category; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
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
            dict(monthly.get((category_id, str(segment["month"]))) or _blank_month(segment))
            for segment in segments
        ]
        entries.append(
            dict(
                **_category_entry_head(category),
                retired_asset_deposit=category_id in data["retired_deposit"],
                months=months,
                rental_count=len(data["category_rentals"].get(category_id, set())),
                deposit_asset_count=len(data["category_assets"].get(category_id, set())),
                **_month_sums(months, _SUM_KEYS),
            )
        )
    fleet_months = _fleet_months(entries, data, segments)
    scope_taken = [int(fleet["taken_cents"]) for fleet in fleet_months]
    total_taken = sum(scope_taken)
    for entry in entries:
        _decorate(entry["months"], scope_taken)
        entry.update(_trend(entry["months"]))
        taken, refunded = int(entry["taken_cents"]), int(entry["refunded_cents"])
        net, rentals = int(entry["net_movement_cents"]), int(entry["rental_count"])
        entry["share_of_scope_taken_percent"] = _percent(taken, total_taken)
        entry["refund_rate_percent"] = _percent(refunded, taken)
        entry["taken_per_rental_cents"] = _per_unit(taken, rentals)
        entry["net_per_rental_cents"] = _per_unit(net, rentals)
        deposits = int(entry["deposit_count"])
        entry["refunds_per_deposit"] = _per_unit(int(entry["refund_count"]), deposits)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["taken_cents"]), -int(e["net_movement_cents"]), e["category_code"]),
    )
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "category",
            entries,
            segments,
            "deposit_count",
            "refund_count",
            ranked=ranked,
            top_key="taken_cents",
        ),
        **_totals_sums(
            fleet_months, _SUM_KEYS, prefixes=("unattributed",), outside=outside, window=window
        ),
        window_rental_count=data["window_rental_count"],
        window_deposit_rental_count=data["window_deposit_rental_count"],
        window_refund_payment_count=data["window_refund_payment_count"],
        ordinary_refund_count=data["ordinary_refund_count"],
        ordinary_refund_cents=data["ordinary_refund_cents"],
        direction_counts=_money_direction_counts(entries),
    )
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


category_deposit_trend = _scoped_single_fn(
    category_deposit_trend_report,
    "category",
    "category_code",
    entries_key="categories",
)


category_deposit_trend_rows = _scoped_money_rows_fn(
    "category", "net_movement_cents", "category_deposit_trend_report", entries_key="categories"
)
