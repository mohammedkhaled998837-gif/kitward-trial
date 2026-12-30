"""Kit balance trend: monthly outstanding balance per kit.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
the charge trend (billed), payment trend (cash) and deposit trend
(custody): what is still owed against each kit's hires. The balance
follows the ledger exactly: charges add, payments and write-offs
subtract, ordinary refunds add back, and deposit custody (``deposit``
rows and deposit refunds, marker matched case-insensitively) never
moves it; excluded custody is totalled beside, never netted. Events
before the window fold into an opening balance, so each month carries
its start and end balance; impossible orderings from direct writes
move the arithmetic, never clamped, so a negative closing stands.

Charges belong to their creation month, settlements to their recorded
month; both split evenly across their rental's lines, the
sign-carrying remainder to the first line by depot then asset code.
Each line's share lands in full in every kit containing that asset
under the current register, so a shared component counts in each of
its kits and kit figures are kit-attributed, never a partition of
the window. Beside them, ``distinct_*`` counts each share on a kitted
asset once, ``unkitted_*`` the shares on assets in no kit, and
``unattributed_*`` line-less rentals and rental-less settlements, so
distinct plus unkitted plus unattributed reconciles to every balance
event, opening and closing balances included. An event touches a kit
when any line names a component; it is whole when its lines include
every component, partial otherwise. Charge and settlement counts are
component incidences: an event over two components of one kit counts
twice there, once in each whole/partial tally.

Months are zero-filled UTC calendar months; a partly covered month is
``complete: False``, never scaled up, and a silent month carries the
balance forward. The trend fits month-end closing balances by least
squares (exact fractions; beyond 5% of mean absolute closing per
month is ``growing``/``declining``, else ``stable``; under two active
months ``insufficient_data``), momentum compares halves. Every
registered kit appears, empty included; rows rank by closing
balance, charges, code, a kit filter keeps the fleet rank and
``limit`` caps the list only. Fleet months and totals always cover
every kit.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_balance_trend import (
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.asset_charge_trend import _checked_moment
from kitward.kit_balance_trend_cohort import PREFIXES as _PREFIXES
from kitward.kit_balance_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import finish_balance_entries as _finish_balance_entries
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

__all__ = [
    "Instant",
    "kit_balance_trend",
    "kit_balance_trend_report",
    "kit_balance_trend_rows",
]

Instant = datetime | str


_fleet_months = _scoped_fleet_months_fn(
    _blank_month, _SUM_KEYS, "kit", ("event_count",), beside_prefixes=_PREFIXES
)


_reasons = _reasons_fn(
    ("balance_growing", "balance_declining", "event_count", "no_balance_activity"),
    lambda e: (int(e["closing_balance_cents"]) > 0, "outstanding_balance"),
    lambda e: (int(e["closing_balance_cents"]) < 0, "in_credit"),
    lambda e: (int(e["closing_balance_cents"]) == 0 and bool(e["event_count"]), "settled_in_full"),
    lambda e: (bool(e["writeoffs_cents"]), "writeoffs_present"),
    lambda e: (bool(e["event_count"]) and not e["whole_event_count"], "never_whole"),
    lambda e: (bool(e["empty"]), "empty"),
    lambda e: (bool(e["unrentable_components"]), "unrentable_component"),
)


def kit_balance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly outstanding-balance trend per kit; read-only.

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
                opening_balance_cents=int(data["opening"].get(kit_id, 0)),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    fleet_months = _fleet_months(entries, data, segments, beside=data["beside"])
    attributed_opening, total_closing = _finish_balance_entries(
        entries,
        fleet_months,
        _decorate,
        _trend,
        _reasons,
        share_key="share_of_attributed_closing_balance_percent",
        extra_per_unit=(("closing_balance_per_component_cents", "components"),),
    )
    ranked = _rank_entries(
        entries,
        key=lambda e: (
            -int(e["closing_balance_cents"]),
            -int(e["charges_cents"]),
            str(e["kit_code"]),
        ),
    )
    window, excluded = data["window"], data["excluded"]
    totals = dict(
        **_totals_head("kit", entries, segments, "event_count", empty=True),
        opening_balance_cents=attributed_opening,
        closing_balance_cents=total_closing,
        **_totals_sums(
            fleet_months,
            _SUM_KEYS,
            prefixes=_PREFIXES,
            between={
                f"{prefix}_opening_balance_cents": data["beside_opening"][prefix]
                for prefix in _PREFIXES
            },
            window=window,
        ),
        window_opening_balance_cents=data["window_opening"],
        window_rental_count=data["window_rental_count"],
        window_excluded_deposit_cents=excluded["deposit_cents"],
        window_excluded_deposit_refund_cents=excluded["deposit_refund_cents"],
        window_excluded_custody_count=excluded["custody_count"],
        direction_counts=_money_direction_counts(entries),
        highest_closing_kit=(
            str(ranked[0]["kit_code"])
            if ranked and int(ranked[0]["closing_balance_cents"]) > 0
            else None
        ),
    )
    for prefix in (*_PREFIXES, "window"):
        totals[f"{prefix}_closing_balance_cents"] = (
            totals[f"{prefix}_opening_balance_cents"] + totals[f"{prefix}_net_change_cents"]
        )
    return _trend_report(ranked, "kit", win, fleet_months, totals, head=dict(kit_code=wanted))


kit_balance_trend = _scoped_single_fn(kit_balance_trend_report, "kit", "kit_code")


kit_balance_trend_rows = _scoped_money_rows_fn(
    "kit", "net_change_cents", "kit_balance_trend_report"
)
