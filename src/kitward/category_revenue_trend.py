"""Category revenue trend: monthly billed revenue per category.

Read-only, half-open window ``[starts_at, ends_at)``; a charge belongs to the UTC month it was
created in, the revenue breakdown's recording basis, so category months sum cent-for-cent
to that report. Each charge splits evenly across its rental's lines, truncating toward zero
with the sign-carrying remainder on the first line by depot then asset code (the house rule),
and a category collects its lines' shares. A rental with no lines sits on an ``unattributed``
row, shown only when such a charge exists, so rows plus unattributed reconcile to every
charge. Category is the asset's current register value; with no register history, a
reclassified asset's past revenue follows it. Positive shares are gross, negative shares
credits, net gross less credits; the mix splits net into core (``rental`` + ``delivery``),
friction (``late`` + ``damage`` + ``cleaning``) and ``other``. Deposits (custody) and payments
(cash) never appear: this is billed revenue. Months are zero-filled UTC calendar months,
partly covered ones ``complete: False`` and never scaled up; silent months are real zeros.
The trend line is a least-squares fit of monthly net, exact fractions at two decimals;
direction compares slope with mean absolute monthly net (beyond five percent per month
``improving``/``declining``, inside ``stable``, fewer than two active months
``insufficient_data``). Momentum and share movement compare the second half with the first;
volatility is the population standard deviation, its coefficient shown only against a positive
mean. Every registered category appears, with its current asset count and net per asset
beside the figures; rows rank by net, gross, code; ``limit`` caps that list only and a category
filter keeps the fleet rank. Exact cents throughout."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from kitward.category_revenue_trend_cohort import KINDS as _KINDS
from kitward.category_revenue_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.category_revenue_trend_cohort import UNATTRIBUTED as _UNATTRIBUTED
from kitward.category_revenue_trend_cohort import allocations as _allocations
from kitward.category_revenue_trend_cohort import blank_month as _blank_month
from kitward.category_revenue_trend_reading import DIRECTIONS as _DIRECTIONS
from kitward.category_revenue_trend_reading import decorate as _decorate
from kitward.category_revenue_trend_support import Instant
from kitward.category_revenue_trend_support import change_percent as _change_percent
from kitward.category_revenue_trend_support import checked_limit as _checked_limit
from kitward.category_revenue_trend_support import moment as _moment
from kitward.category_revenue_trend_support import month_segments as _month_segments
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "category_revenue_trend",
    "category_revenue_trend_report",
    "category_revenue_trend_rows",
]


def category_revenue_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly revenue trend per category; read-only. Fractional, naive
    or offset-less instants and reversed/empty/over-ten-year windows are
    refused. ``category_code`` lists only that category (unknown is
    ``category_not_found``; ``unattributed`` names the no-line row when
    it exists) at its fleet rank; totals cover every category."""
    start, end = _moment(starts_at, field="starts_at"), _moment(ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=3660):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    checked_limit = _checked_limit(limit)
    wanted = None if category_code is None else require_code(category_code, field="category_code")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    categories = store.fetch_all(
        "SELECT cat.code AS code, cat.name AS name, COUNT(a.id) AS asset_count "
        "FROM categories cat LEFT JOIN assets a ON a.category_id = cat.id "
        "GROUP BY cat.id ORDER BY cat.code"
    )
    monthly, fleet = _allocations(store, start_text, end_text)
    has_unattributed = any(code == _UNATTRIBUTED for code, _ in monthly)
    if wanted is not None and not (
        any(str(row["code"]) == wanted for row in categories)
        or (wanted == _UNATTRIBUTED and has_unattributed)
    ):
        raise NotFoundError(f"category {wanted!r} does not exist", code="category_not_found")

    def filled(segment: Mapping[str, Any], bucket: dict[str, Any] | None) -> dict[str, Any]:
        month = _blank_month(segment)
        if bucket is not None:
            for key in _SUM_KEYS:
                month[key] = int(bucket[key])
            month["charge_count"] = len(bucket["charge_ids"])
            month["rental_count"] = len(bucket["rental_ids"])
        return month

    fleet_months = [filled(segment, fleet.get(str(segment["month"]))) for segment in segments]

    roster = [(str(r["code"]), str(r["name"]), int(r["asset_count"])) for r in categories]
    if has_unattributed:
        roster.append((_UNATTRIBUTED, "Unattributed", 0))
    entries: list[dict[str, Any]] = []
    for code, name, asset_count in roster:
        months: list[dict[str, Any]] = []
        kind_totals = {kind: 0 for kind in _KINDS}
        charge_ids: set[int] = set()
        rental_ids: set[int] = set()
        for segment in segments:
            bucket = monthly.get((code, str(segment["month"])))
            if bucket is not None:
                for kind in _KINDS:
                    kind_totals[kind] += int(bucket[f"{kind}_cents"])
                charge_ids |= bucket["charge_ids"]
                rental_ids |= bucket["rental_ids"]
            months.append(filled(segment, bucket))
        entries.append(
            {
                "category_code": code,
                "name": name,
                "asset_count": asset_count,
                "months": months,
                **_month_sums(months, _SUM_KEYS),
                "charge_count": len(charge_ids),
                "rental_count": len(rental_ids),
                **_kind_fields(kind_totals, _KINDS, "cents"),
            }
        )

    total_net = sum(int(entry["net_cents"]) for entry in entries)
    half = len(segments) // 2
    fleet_first = sum(int(m["net_cents"]) for m in fleet_months[:half])
    fleet_second = sum(int(m["net_cents"]) for m in fleet_months[half:])
    for entry in entries:
        _decorate(
            entry,
            fleet_months,
            total_net=total_net,
            fleet_first=fleet_first,
            fleet_second=fleet_second,
            half=half,
        )

    cumulative, previous = 0, None
    for index, fleet_month in enumerate(fleet_months):
        net = int(fleet_month["net_cents"])
        cumulative += net
        fleet_month["cumulative_net_cents"] = cumulative
        fleet_month["change_cents"] = None if previous is None else net - previous
        fleet_month["change_percent"] = (
            None if previous is None else _change_percent(net - previous, previous)
        )
        fleet_month["active_category_count"] = sum(
            1
            for entry in entries
            if entry["category_code"] != _UNATTRIBUTED and entry["months"][index]["charge_count"]
        )
        previous = net

    ranked = _rank_entries(
        entries,
        key=lambda e: (
            -int(e["net_cents"]),
            -int(e["gross_revenue_cents"]),
            str(e["category_code"]),
        ),
    )
    direction_counts = _direction_counts(entries, _DIRECTIONS)
    totals = {
        "category_count": len(categories),
        "entry_count": len(entries),
        "active_category_count": sum(
            1 for e in entries if e["category_code"] != _UNATTRIBUTED and e["charge_count"]
        ),
        "month_count": len(segments),
        **_month_sums(fleet_months, _SUM_KEYS),
        "charge_count": sum(int(m["charge_count"]) for m in fleet_months),
        **_kind_totals(entries, _KINDS, "cents"),
        "unattributed_net_cents": sum(
            int(e["net_cents"]) for e in entries if e["category_code"] == _UNATTRIBUTED
        ),
        "direction_counts": direction_counts,
        "top_category": ranked[0]["category_code"] if ranked else None,
    }
    return _scoped_report(
        ranked,
        code_key="category_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        entries_key="categories",
    )


category_revenue_trend = _scoped_single_fn(
    category_revenue_trend_report,
    "category",
    "category_code",
    entries_key="categories",
)


category_revenue_trend_rows = _scoped_rows_fn(
    "category",
    "report did not come from category_revenue_trend_report",
    entries_key="categories",
    required_entry_keys=("category_code",),
    required_period_keys=("month", "net_cents"),
)
