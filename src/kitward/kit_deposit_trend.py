"""Kit deposit trend: monthly deposit custody flow per kit.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from the
payment trend (cash, custody beside it) and deposit aging (still held
now): a deposit is taken in the UTC month its rental checked out, at
the recorded ``deposit_held_cents``, and leaves in the month a deposit
refund was recorded (the ledger's ``deposit refund`` marker, matched
case-insensitively as the balance does). Ordinary refunds, settlement
payments and ``deposit`` rows never move custody here, so nothing is
double-counted. Taken before the window less refunds recorded before
it is the opening balance, so months carry the custody balance at
their end; impossible orderings from direct writes move the
arithmetic, never clamped.

Custody is attributed to a rental's lines in proportion to each line's
snapshotted ``deposit_cents`` (remainder cents to the largest
fractional shares, ties by depot then asset code; all-zero snapshots
split evenly, the house rule), and the snapshots total as
``required_cents`` beside what was taken. Each line's share lands in
full in every kit containing that asset under the current register,
so a shared component counts in each of its kits and kit figures are
kit-attributed, never a partition of the window. Beside them,
``distinct_*`` counts each share on a kitted asset once, ``unkitted_*``
the shares on assets in no kit, and ``unattributed_*`` line-less
rentals and rental-less refunds, so distinct plus unkitted plus
unattributed reconciles to every custody event in the window, opening
and closing balances included. An event touches a kit when any line
names a component; it is whole when its lines include every
component, partial otherwise. Checkout and refund counts are
component incidences: an event over two components of one kit counts
twice there, once in each whole/partial tally.

Months are zero-filled UTC calendar months; a partly covered month is
``complete: False``, never scaled up. The trend fits monthly taken by
least squares (exact fractions, two decimals; beyond 5% of mean
absolute taken per month is ``growing``/``declining``, else ``stable``;
under two deposit months ``insufficient_data``), momentum compares
halves. Every registered kit appears, empty included; rows rank by
taken, closing custody, code, a kit filter keeps the fleet rank and
``limit`` caps the list only. Fleet months and totals always cover
every kit.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_deposit_trend import (
    _SUM_KEYS,
    _blank_month,
)
from kitward.kit_deposit_trend_cohort import aggregates as _aggregates
from kitward.kit_trend_report import MonthRows, TrendData
from kitward.kit_trend_report import kit_trend_report_fn as _kit_trend_report_fn
from kitward.scoped_trend_support import BESIDE_PREFIXES as _PREFIXES
from kitward.scoped_trend_support import kit_entry_fn as _kit_entry_fn
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.trend_engine import DepositSpec, closing_totals, finish_custody

Instant = datetime | str

__all__ = [
    "Instant",
    "kit_deposit_trend",
    "kit_deposit_trend_report",
    "kit_deposit_trend_rows",
]

# The report definition: metric, scope, explicit attribution rule.
SPEC = DepositSpec(
    scope="kit",
    attribution="proportional_to_line_deposit_snapshot_in_every_kit",
    shape="custody",
)


_entry = _kit_entry_fn(
    counts=(("rental_count", "kit_rentals"), ("customer_count", "kit_customers")),
    whole=("whole_event_count", "partial_event_count"),
    mid_ints=(("opening_custody_cents", "opening"),),
    sum_keys=_SUM_KEYS,
)


def _finish(
    entries: MonthRows, fleet_months: MonthRows, data: TrendData, segments: MonthRows, _extra: Any
) -> tuple[MonthRows, TrendData]:
    attributed_opening = finish_custody(SPEC, entries, fleet_months)
    ranked = _rank_entries(
        entries,
        key=lambda e: (
            -int(e["taken_cents"]),
            -int(e["closing_custody_cents"]),
            str(e["kit_code"]),
        ),
    )
    window = data["window"]
    totals = dict(
        **_totals_head("kit", entries, segments, "deposit_checkout_count", empty=True),
        opening_custody_cents=attributed_opening,
        closing_custody_cents=attributed_opening
        + sum(int(f["net_custody_cents"]) for f in fleet_months),
        **_totals_sums(
            fleet_months,
            _SUM_KEYS,
            prefixes=_PREFIXES,
            between={
                f"{prefix}_opening_custody_cents": data["beside_opening"][prefix]
                for prefix in _PREFIXES
            },
            window=window,
        ),
        window_opening_custody_cents=data["window_opening"],
        window_rental_count=data["window_rental_count"],
        direction_counts=_money_direction_counts(entries),
        highest_taken_kit=(
            str(ranked[0]["kit_code"]) if ranked and int(ranked[0]["taken_cents"]) > 0 else None
        ),
    )
    closing_totals(totals, tuple(f"{prefix}_" for prefix in (*_PREFIXES, "window")))
    return ranked, totals


_DOC = """Monthly deposit-custody trend per kit; read-only.

    Fractional, naive, offset-less or broken-tzinfo instants and
    reversed, empty or over-ten-year windows are refused. ``kit_code``
    lists only that kit at its fleet rank (unknown ``kit_not_found``);
    fleet months and totals always cover every kit, and ``limit``
    caps the list only.
    """


kit_deposit_trend_report, kit_deposit_trend, kit_deposit_trend_rows = _kit_trend_report_fn(
    "kit_deposit_trend_report",
    _DOC,
    _blank_month,
    _SUM_KEYS,
    ("deposit_checkout_count",),
    _entry,
    _finish,
    "taken_cents",
    fleet_kwargs=dict(beside_prefixes=_PREFIXES),
    aggregates=_aggregates,
    defaults=("whole_event_count", "partial_event_count", "customer_count"),
)
