"""Depot deposit trend: monthly deposit custody movement per depot.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
deposit aging (custody still held at an instant) and the payment
trend (settlement cash): this reads how deposit custody *moves*
through each depot month by month -- deposits taken at checkout
against deposit refunds handed back, and whether the net movement
into custody is growing. A deposit belongs to its rental's UTC
checkout month at its recorded ``deposit_held_cents``; a refund
belongs to the UTC month it was recorded and is a refund payment
carrying the ``deposit refund`` marker, matched case-insensitively
exactly as the ledger matches it. Ordinary refunds are settlement
money, never custody, and are totalled beside the window figures
as excluded, never netted. Both flows split evenly across the
rental's lines, the sign-carrying remainder to the first line by
depot then asset code; each line's share lands at the depot the
asset is homed at, so a cross-depot hire moves custody at both
depots. Line-less rentals are unattributed, never guessed.
Depot/category are current register values; a category filter
narrows scope to lines in that category, a depot filter lists only
that depot at fleet rank. Every depot appears, inactive included.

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

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_revenue_trend import (
    _percent,
    _require_filter,
)
from kitward.depot_deposit_trend_cohort import REFUND_MARKER as _REFUND_MARKER
from kitward.depot_deposit_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.depot_deposit_trend_cohort import add_flow as _add_flow
from kitward.depot_deposit_trend_cohort import aggregates as _aggregates
from kitward.depot_deposit_trend_cohort import blank_month as _blank_month
from kitward.depot_deposit_trend_reading import decorate as _decorate
from kitward.depot_deposit_trend_reading import reasons as _reasons
from kitward.depot_deposit_trend_reading import trend as _trend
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
    "_REFUND_MARKER",
    "_SUM_KEYS",
    "Instant",
    "_add_flow",
    "_blank_month",
    "_decorate",
    "_trend",
    "depot_deposit_trend",
    "depot_deposit_trend_report",
    "depot_deposit_trend_rows",
]


_fleet_months = _scoped_fleet_months_fn(
    _blank_month, _SUM_KEYS, "depot", ("deposit_count", "refund_count")
)


def depot_deposit_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly deposit custody movement per depot; read-only. Bad instants,
    reversed/empty or >10-year windows and unknown filters refused."""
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
                months=months,
                rental_count=len(data["depot_rentals"].get(depot_id, set())),
                deposit_asset_count=len(data["depot_assets"].get(depot_id, set())),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    # Distinct rentals moving custody in scope, not line incidences.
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
        entry["refunds_per_deposit"] = _per_unit(entry["refund_count"], deposits)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["taken_cents"]), -int(e["net_movement_cents"]), e["depot_code"]),
    )
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "depot",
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
    return _trend_report(
        ranked,
        "depot",
        win,
        fleet_months,
        totals,
        head=dict(depot_code=wanted, category_code=category),
    )


depot_deposit_trend = _scoped_single_fn(depot_deposit_trend_report, "depot", "depot_code")


depot_deposit_trend_rows = _scoped_money_rows_fn(
    "depot", "net_movement_cents", "depot_deposit_trend_report"
)
