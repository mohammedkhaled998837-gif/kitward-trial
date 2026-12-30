"""Kit payment trend: monthly cash collected per kit over time.

Read-only, half-open window ``[starts_at, ends_at)``. A settlement row
belongs to the UTC month it was created in and is split evenly across
its rental's lines, the sign-carrying remainder to the first line by
depot then asset code (the house rule). Each line's share is then
attributed in full to every kit containing that asset under the
current register, so a shared component's cash counts in each of its
kits and kit figures are kit-attributed, never a partition of the
window. Beside them, ``distinct_*`` counts each share on a kitted
asset once, ``unkitted_*`` the shares on assets in no kit, and
``unattributed_*`` settlements with no rental or no lines, so distinct
plus unkitted plus unattributed reconciles to every settlement row in
the window, for each money column alike. A rental touches a kit when
any line names a component; it is whole when its lines include every
component, partial otherwise, and a cash settlement counts once per
kit it touches however many components it holds.

This is cash, not billed revenue: ``payment`` rows add, ordinary
``refund`` rows subtract, and the difference is net cash. Write-offs
settle a balance without cash moving, so they sit beside net cash and
are never added to it. Deposit custody is not income either:
``deposit`` rows and deposit refunds (the ledger's ``deposit refund``
note marker, matched exactly as the balance does) are reported
beside, in and out, never netted into collections.

Months are zero-filled UTC calendar months; a partly covered month is
``complete: False``, never scaled up, and silent months are real
zeros. Each month carries a trailing three-month average of net cash
(``None`` until three months exist) and the refund rate. The trend is
a least-squares fit of monthly net cash, exact fractions at two
decimals; direction compares slope with mean absolute net cash
(beyond 5% of that scale per month is ``growing``/``declining``,
inside it ``stable``), fewer than two months with a cash settlement
is ``insufficient_data``, and momentum compares the second half with
the first. Every registered kit appears, empty included; rows rank
by net cash, then payments, then code; a kit filter keeps the fleet
rank and ``limit`` caps the list only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_payment_trend import (
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.asset_revenue_trend import (
    _percent,
)
from kitward.kit_payment_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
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

Instant = datetime | str

__all__ = ["Instant", "kit_payment_trend", "kit_payment_trend_report", "kit_payment_trend_rows"]


_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "kit",
    ("settlement_count",),
    beside_counts=("rental_count",),
    beside_prefixes=("distinct", "unkitted", "unattributed"),
)


_reasons = _reasons_fn(
    (None, "declining_cash", "settlement_count", "no_cash_collected"),
    lambda e: (
        int(e["payments_cents"]) > 0 and int(e["refunds_cents"]) * 10 > int(e["payments_cents"]),
        "refunds_heavy",
    ),
    lambda e: (bool(e["writeoff_cents"]), "writeoffs_present"),
    lambda e: (bool(e["settlement_count"]) and not e["whole_settlement_count"], "never_whole"),
    lambda e: (bool(e["empty"]), "empty"),
    lambda e: (bool(e["unrentable_components"]), "unrentable_component"),
)


def kit_payment_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly cash-collected trend per kit; read-only.

    Fractional, naive or offset-less instants and reversed, empty or
    over-ten-year windows are refused. ``kit_code`` lists only that
    kit at its fleet rank (unknown ``kit_not_found``); fleet months
    and totals always cover every kit, and ``limit`` caps the list
    only.
    """
    win = _report_window(starts_at, ends_at, limit, kit_code, field="kit_code")
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    data = _aggregates(store, start_text, end_text, segments, components, kits_of_asset)
    entries: list[dict[str, Any]] = []
    for kit, kit_id, months in _entity_month_rows(
        kits,
        data,
        segments,
        _blank_month,
        ("whole_settlement_count", "partial_settlement_count"),
    ):
        members = components[kit_id]
        by_method = data["methods"].get(kit_id, {})
        entries.append(
            dict(
                **_kit_entry_head(kit, members),
                months=months,
                rental_count=len(data["kit_rentals"].get(kit_id, set())),
                customer_count=len(data["kit_customers"].get(kit_id, set())),
                whole_settlement_count=sum(int(m["whole_settlement_count"]) for m in months),
                partial_settlement_count=sum(int(m["partial_settlement_count"]) for m in months),
                methods=dict(sorted(by_method.items())),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    fleet_months = _fleet_months(entries, data, segments, beside=data)
    attributed_nets = [int(fleet["net_cash_cents"]) for fleet in fleet_months]
    total_net = sum(attributed_nets)
    for entry in entries:
        _decorate(entry["months"], attributed_nets)
        entry.update(_trend(entry["months"]))
        payments, net = int(entry["payments_cents"]), int(entry["net_cash_cents"])
        entry["share_of_attributed_net_cash_percent"] = _percent(net, total_net)
        entry["refund_rate_percent"] = _percent(int(entry["refunds_cents"]), payments)
        rentals = int(entry["rental_count"])
        settlements = int(entry["settlement_count"])
        component_count = int(entry["components"])
        entry["net_cash_per_rental_cents"] = _per_unit(net, rentals)
        entry["net_cash_per_settlement_cents"] = _per_unit(net, settlements)
        entry["net_cash_per_component_cents"] = _per_unit(net, component_count)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["net_cash_cents"]), -int(e["payments_cents"]), str(e["kit_code"])),
    )
    direction_counts = _money_direction_counts(entries)
    window = data["window"]
    totals = dict(
        **_totals_head("kit", entries, segments, "settlement_count", empty=True),
        **_totals_sums(
            fleet_months,
            _SUM_KEYS,
            prefixes=("distinct", "unkitted", "unattributed"),
            window=window,
        ),
        window_rental_count=data["window_rental_count"],
        direction_counts=direction_counts,
        highest_net_cash_kit=(
            str(ranked[0]["kit_code"]) if ranked and int(ranked[0]["net_cash_cents"]) > 0 else None
        ),
    )
    return _trend_report(ranked, "kit", win, fleet_months, totals, head=dict(kit_code=wanted))


kit_payment_trend = _scoped_single_fn(kit_payment_trend_report, "kit", "kit_code")


kit_payment_trend_rows = _scoped_money_rows_fn("kit", "net_cash_cents", "kit_payment_trend_report")
