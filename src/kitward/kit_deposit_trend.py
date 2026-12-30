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

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_deposit_trend import (
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.asset_revenue_trend import _percent
from kitward.kit_deposit_trend_cohort import PREFIXES as _PREFIXES
from kitward.kit_deposit_trend_cohort import aggregates as _aggregates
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
    "kit_deposit_trend",
    "kit_deposit_trend_report",
    "kit_deposit_trend_rows",
]


_fleet_months = _scoped_fleet_months_fn(
    _blank_month, _SUM_KEYS, "kit", ("deposit_checkout_count",), beside_prefixes=_PREFIXES
)


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    return _money_reasons(
        entry,
        (
            "custody_taken_growing",
            "custody_taken_declining",
            "deposit_checkout_count",
            "no_deposits_taken",
        ),
        (int(entry["refunded_cents"]) > int(entry["taken_cents"]), "refunds_exceed_taken"),
        (int(entry["taken_cents"]) < int(entry["required_cents"]), "under_held"),
        (int(entry["closing_custody_cents"]) < 0, "over_refunded"),
        (int(entry["closing_custody_cents"]) > 0, "custody_still_held"),
        (
            bool(entry["deposit_checkout_count"] or entry["refund_count"])
            and not entry["whole_event_count"],
            "never_whole",
        ),
        (bool(entry["empty"]), "empty"),
        (bool(entry["unrentable_components"]), "unrentable_component"),
    )


def kit_deposit_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly deposit-custody trend per kit; read-only.

    Fractional, naive, offset-less or broken-tzinfo instants and
    reversed, empty or over-ten-year windows are refused. ``kit_code``
    lists only that kit at its fleet rank (unknown ``kit_not_found``);
    fleet months and totals always cover every kit, and ``limit``
    caps the list only.
    """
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
        ("whole_event_count", "partial_event_count", "customer_count"),
    ):
        members = components[kit_id]
        entries.append(
            dict(
                **_kit_entry_head(kit, members),
                months=months,
                rental_count=len(data["kit_rentals"].get(kit_id, set())),
                customer_count=len(data["kit_customers"].get(kit_id, set())),
                whole_event_count=sum(int(m["whole_event_count"]) for m in months),
                partial_event_count=sum(int(m["partial_event_count"]) for m in months),
                opening_custody_cents=int(data["opening"].get(kit_id, 0)),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    fleet_months = _fleet_months(entries, data, segments, beside=data["beside"])
    attributed_taken = [int(fleet["taken_cents"]) for fleet in fleet_months]
    total_taken = sum(attributed_taken)
    attributed_opening = sum(int(e["opening_custody_cents"]) for e in entries)
    for entry in entries:
        _decorate(entry["months"], int(entry["opening_custody_cents"]), attributed_taken)
        for month in entry["months"]:
            month["share_of_attributed_taken_percent"] = month.pop("share_of_scope_taken_percent")
        entry.update(_trend(entry["months"]))
        taken, required = int(entry["taken_cents"]), int(entry["required_cents"])
        entry["closing_custody_cents"] = int(entry["opening_custody_cents"]) + int(
            entry["net_custody_cents"]
        )
        entry["share_of_attributed_taken_percent"] = _percent(taken, total_taken)
        entry["refund_rate_percent"] = _percent(int(entry["refunded_cents"]), taken)
        entry["coverage_percent"] = _percent(taken, required)
        entry["shortfall_cents"] = required - taken
        checkouts = int(entry["deposit_checkout_count"])
        entry["taken_per_deposit_checkout_cents"] = _per_unit(taken, checkouts)
        component_count = int(entry["components"])
        entry["taken_per_component_cents"] = _per_unit(taken, component_count)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, attributed_opening, None)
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
    for prefix in (*_PREFIXES, "window"):
        totals[f"{prefix}_closing_custody_cents"] = (
            totals[f"{prefix}_opening_custody_cents"] + totals[f"{prefix}_net_custody_cents"]
        )
    return _trend_report(ranked, "kit", win, fleet_months, totals, head=dict(kit_code=wanted))


kit_deposit_trend = _scoped_single_fn(kit_deposit_trend_report, "kit", "kit_code")


kit_deposit_trend_rows = _scoped_money_rows_fn("kit", "taken_cents", "kit_deposit_trend_report")
