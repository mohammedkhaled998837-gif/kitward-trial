"""Depot payment trend: monthly cash collected per depot over time.

Read-only, half-open window ``[starts_at, ends_at)``. A settlement row
belongs to the UTC month it was created in and is split evenly across its
rental's lines, the sign-carrying remainder to the first line by depot
then asset code (the house rule); a depot collects its lines' shares, so
depot months sum to the asset payment trend's scope exactly. This is
cash, not billed revenue: ``payment`` rows add, ordinary ``refund`` rows
subtract, and the difference is net cash. Write-offs settle a balance
without cash moving, so they sit beside net cash and are never added to
it. Deposit custody is not income either: ``deposit`` rows and deposit
refunds (the ledger's ``deposit refund`` note marker, matched exactly as
the balance does) are reported beside, in and out, never netted into
collections. Settlements with no rental, or on a rental with no lines,
sit on an ``unattributed`` row shown only when one exists, never guessed
onto a depot. Depot and category are current register values: a
transferred asset's past cash follows its present home, and a category
filter narrows the scope to that category's lines, the shares outside it
totalled beside so scope plus unattributed plus out-of-scope reconciles
to every settlement row in the window, for each money column alike.

Months are zero-filled UTC calendar months; a partly covered month is
``complete: False``, never scaled up, and silent months are real zeros.
Each month carries a trailing three-month average of net cash (``None``
until three months exist) and the refund rate. The trend is a
least-squares fit of monthly net cash, exact fractions at two decimals;
direction compares slope with mean absolute net cash (beyond 5% of that
scale per month is ``growing``/``declining``, inside it ``stable``),
fewer than two months with a cash settlement is ``insufficient_data``,
and momentum compares the second half with the first. Every registered
depot appears, inactive flagged; rows rank by net cash, then payments,
then code; a depot filter keeps the fleet rank and ``limit`` caps the
list only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_payment_trend import (
    _DIRECTIONS,
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.asset_revenue_trend import (
    _percent,
    _require_filter,
)
from kitward.depot_payment_trend_cohort import aggregates as _aggregates
from kitward.errors import NotFoundError
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import entry_months as _entry_months
from kitward.scoped_trend_support import fleet_filler as _fleet_filler
from kitward.scoped_trend_support import fleet_months as _fleet_months
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str

__all__ = [
    "Instant",
    "depot_payment_trend",
    "depot_payment_trend_report",
    "depot_payment_trend_rows",
]

_UNATTRIBUTED = "unattributed"


_reasons = _reasons_fn(
    (None, "declining_cash", "settlement_count", "no_cash_collected"),
    lambda e: (
        int(e["payments_cents"]) > 0 and int(e["refunds_cents"]) * 10 > int(e["payments_cents"]),
        "refunds_heavy",
    ),
    lambda e: (bool(e["writeoff_cents"]), "writeoffs_present"),
    lambda e: (not e["active"] and e["depot_code"] != _UNATTRIBUTED, "inactive_depot"),
    lambda e: (not e["rentable_assets"] and e["depot_code"] != _UNATTRIBUTED, "no_rentable_assets"),
)


def depot_payment_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly cash-collected trend per depot; read-only.

    Fractional, naive or offset-less instants and reversed, empty or
    over-ten-year windows are refused. ``depot_code`` lists only that
    depot at its fleet rank (unknown ``depot_not_found``;
    ``unattributed`` names the no-line row when it exists);
    ``category_code`` narrows the scope to that category's lines
    (unknown ``category_not_found``). Fleet months and totals always
    cover every depot; ``limit`` caps the list only.
    """
    win = _report_window(starts_at, ends_at, limit, depot_code, field="depot_code")
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    category = _require_filter(store, category_code, field="category")
    depots = _depot_register(store, "fleet")
    data = _aggregates(store, start_text, end_text, segments, category)
    monthly: dict[tuple[str, str], dict[str, Any]] = data["monthly"]
    if wanted is not None and not (
        any(str(row["code"]) == wanted for row in depots)
        or (wanted == _UNATTRIBUTED and data["has_unattributed"])
    ):
        raise NotFoundError(f"depot {wanted!r} does not exist", code="depot_not_found")
    roster: list[tuple[str, str, bool, int, int]] = [
        (
            str(row["code"]),
            str(row["name"]),
            bool(row["active"]),
            int(row["fleet_assets"]),
            int(row["rentable_assets"]),
        )
        for row in depots
    ]
    if data["has_unattributed"]:
        roster.append((_UNATTRIBUTED, "Unattributed", False, 0, 0))
    entries: list[dict[str, Any]] = []
    for code, name, active, fleet_assets, rentable in roster:
        if code == _UNATTRIBUTED:
            months = [dict(data["unattributed"][str(s["month"])]) for s in segments]
            # Monthly distinct counts summed: a rental settling in two
            # months counts in each, as the fleet months show it.
            rental_count = sum(int(m["rental_count"]) for m in months)
            customer_count = sum(int(m["customer_count"]) for m in months)
            by_method: dict[str, int] = {}
        else:
            months = _entry_months(monthly, code, segments, _blank_month)
            rental_count = len(data["depot_rentals"].get(code, set()))
            customer_count = len(data["depot_customers"].get(code, set()))
            by_method = data["methods"].get(code, {})
        entries.append(
            dict(
                depot_code=code,
                name=name,
                active=active,
                fleet_assets=fleet_assets,
                rentable_assets=rentable,
                months=months,
                rental_count=rental_count,
                customer_count=customer_count,
                methods=dict(sorted(by_method.items())),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    # Distinct rentals settled in scope, not depot incidences.
    fill_fleet = _fleet_filler(
        entries,
        data,
        scope_counts=(("rental_count", "scope_rentals_by_month"),),
        unattributed_keys=_SUM_KEYS,
        active=("active_depot_count", ("settlement_count",)),
        exclude_entry=("depot_code", _UNATTRIBUTED),
    )

    # Fleet sums cover registered depots only; the unattributed row
    # stands beside them in the fill above.
    scoped_entries = [e for e in entries if e["depot_code"] != _UNATTRIBUTED]
    fleet_months = _fleet_months(scoped_entries, segments, _blank_month, _SUM_KEYS, fill_fleet)
    scope_nets = [int(fleet["net_cash_cents"]) for fleet in fleet_months]
    total_net = sum(scope_nets)
    for entry in entries:
        _decorate(entry["months"], scope_nets)
        entry.update(_trend(entry["months"]))
        payments, net = int(entry["payments_cents"]), int(entry["net_cash_cents"])
        entry["share_of_scope_net_cash_percent"] = _percent(net, total_net)
        entry["refund_rate_percent"] = _percent(int(entry["refunds_cents"]), payments)
        rentals_count = int(entry["rental_count"])
        settlements = int(entry["settlement_count"])
        rentable = int(entry["rentable_assets"])
        entry["net_cash_per_rental_cents"] = _per_unit(net, rentals_count)
        entry["net_cash_per_settlement_cents"] = _per_unit(net, settlements)
        entry["net_cash_per_rentable_asset_cents"] = _per_unit(net, rentable)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["net_cash_cents"]), -int(e["payments_cents"]), str(e["depot_code"])),
    )
    direction_counts = _direction_counts(entries, _DIRECTIONS)
    outside, window = data["outside"], data["window"]
    totals = dict(
        depot_count=len(depots),
        entry_count=len(entries),
        month_count=len(segments),
        active_depot_count=sum(
            1 for e in entries if e["depot_code"] != _UNATTRIBUTED and e["settlement_count"]
        ),
        **_totals_sums(
            fleet_months, _SUM_KEYS, prefixes=("unattributed",), outside=outside, window=window
        ),
        window_rental_count=data["window_rental_count"],
        direction_counts=direction_counts,
    )
    return _trend_report(
        ranked, "depot", win, fleet_months, totals, head=dict(category_code=category)
    )


depot_payment_trend = _scoped_single_fn(depot_payment_trend_report, "depot", "depot_code")


depot_payment_trend_rows = _scoped_money_rows_fn(
    "depot", "net_cash_cents", "depot_payment_trend_report"
)
