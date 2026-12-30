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

from kitward.depot_booking_trend_entry import registered_entry as _registered_entry
from kitward.depot_deposit_trend_cohort import REFUND_MARKER as _REFUND_MARKER
from kitward.depot_deposit_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.depot_deposit_trend_cohort import add_flow as _add_flow
from kitward.depot_deposit_trend_cohort import aggregates as _aggregates
from kitward.depot_deposit_trend_cohort import blank_month as _blank_month
from kitward.depot_deposit_trend_reading import decorate as _decorate
from kitward.depot_deposit_trend_reading import trend as _trend
from kitward.depot_trend_report import depot_trend_report_fn
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.trend_engine import DepositSpec, finish_movement
from kitward.trend_support import CohortWindow as _CohortWindow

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

# The report definition: metric, scope, explicit attribution rule.
SPEC = DepositSpec(
    scope="depot",
    attribution="even_split_over_rental_lines_remainder_first_line",
    shape="movement",
)


def _entry(
    depot: Any, depot_id: Any, months: list[dict[str, Any]], data: dict[str, Any], _extra: Any
) -> dict[str, Any]:
    return dict(
        **_registered_entry(depot, months, data, depot_id, "deposit_asset_count"),
        **_month_sums(months, _SUM_KEYS),
    )


def _finish(
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    data: dict[str, Any],
    segments: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return finish_movement(SPEC, entries, fleet_months, data, segments)


depot_deposit_trend_report, depot_deposit_trend, depot_deposit_trend_rows = depot_trend_report_fn(
    name="depot_deposit_trend_report",
    doc="Monthly deposit custody movement per depot; read-only. Bad instants, "
    "reversed/empty or >10-year windows and unknown filters refused.",
    blank_month=_blank_month,
    sum_keys=_SUM_KEYS,
    count_keys=("deposit_count", "refund_count"),
    load=lambda store, win, category: (
        _aggregates(store, _CohortWindow(win[4], win[5], win[6]), category),
        None,
    ),
    entry=_entry,
    finish=_finish,
    rows_key="net_movement_cents",
)
