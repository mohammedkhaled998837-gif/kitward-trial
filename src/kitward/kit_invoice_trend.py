"""Kit invoice trend: monthly invoiced totals per kit over time.

Read-only, half-open window ``[starts_at, ends_at)``. An invoice is a
document derived from a rental (see :mod:`kitward.invoices`), not a
stored row, so rentals cohort by UTC return month -- when the hire
became invoiceable in full -- valued exactly as ``build_invoice``
would today: subtotal from all charges, tax at the caller's whole
percent on a positive subtotal only, payments applied net of ordinary
refunds with deposit custody never settling, balance due, and custody
held/refunded/remaining beside it. Charges or payments recorded after
the return still count in the return month; that is the honest limit
of a derived document. Rentals still out are counted beside totals.

Figures split evenly across lines, sign-carrying remainder to the
first line by depot then asset code. Each line's share lands in full
in every kit containing that asset under the current register, so a
shared component counts in each of its kits and kit figures are
kit-attributed, never a partition of the window. Beside them,
``distinct_*`` counts each share on a kitted asset once,
``unkitted_*`` the shares on assets in no kit, and ``unattributed_*``
line-less rentals, so distinct plus unkitted plus unattributed
reconciles to every window invoice. An invoice touches a kit when any
line names a component; it is whole when its lines include every
component, partial otherwise. Invoice and charge counts are component
incidences. Months zero-filled, partial months ``complete: False``,
never scaled. Trend: least-squares fit of monthly totals, exact
fractions at two decimals; direction beyond 5%/month of mean absolute
total, fewer than two invoiced months ``insufficient_data``, momentum
compares halves. Every registered kit appears, empty included; rank
by total, balance due, code, a kit filter keeps the fleet rank and
``limit`` caps the list only. Fleet months and totals always cover
every kit.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_invoice_trend import (
    _SUM_KEYS,
    _blank_month,
    _checked_tax,
    _decorate,
    _trend,
)
from kitward.asset_revenue_trend import _checked_limit, _month_segments, _percent
from kitward.kit_invoice_trend_cohort import PREFIXES as _PREFIXES
from kitward.kit_invoice_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import require_window_cap
from kitward.validation import require_code

Instant = datetime | str


_fleet_months = _scoped_fleet_months_fn(
    _blank_month, _SUM_KEYS, "kit", ("invoice_count",), beside_prefixes=_PREFIXES
)


_reasons = _reasons_fn(
    ("invoicing_growing", "invoicing_declining", "invoice_count", "no_invoices"),
    lambda e: (int(e["balance_due_cents"]) > 0, "unpaid_balance"),
    lambda e: (int(e["balance_due_cents"]) < 0, "overpaid"),
    lambda e: (int(e["adjustments_cents"]) < 0, "credits_present"),
    lambda e: (int(e["deposit_remaining_cents"]) > 0, "custody_remaining"),
    lambda e: (bool(e["invoice_count"]) and not e["whole_invoice_count"], "never_whole"),
    lambda e: (bool(e["empty"]), "empty"),
    lambda e: (bool(e["unrentable_components"]), "unrentable_component"),
)


def kit_invoice_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    tax_percent: int = 0,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly invoiced-total trend per kit; read-only. Bad instants,
    reversed/empty or >10-year windows and bad tax refused;
    ``kit_code`` lists only that kit at its fleet rank (unknown
    ``kit_not_found``); ``limit`` caps the list only."""
    start, end = _ordered_window(starts_at, ends_at, _checked_moment)
    require_window_cap(start, end)
    checked_tax = _checked_tax(tax_percent)
    checked_limit = _checked_limit(limit)
    wanted = None if kit_code is None else require_code(kit_code, field="kit_code")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    data = _aggregates(
        store, start_text, end_text, segments, components, kits_of_asset, checked_tax
    )
    entries: list[dict[str, Any]] = []
    for kit, kit_id, months in _entity_month_rows(
        kits,
        data,
        segments,
        _blank_month,
        ("whole_invoice_count", "partial_invoice_count", "customer_count"),
    ):
        members = components[kit_id]
        entries.append(
            dict(
                **_kit_entry_head(kit, members),
                months=months,
                rental_count=len(data["kit_rentals"].get(kit_id, set())),
                customer_count=len(data["kit_customers"].get(kit_id, set())),
                **_month_sums(months, ("whole_invoice_count", "partial_invoice_count")),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    fleet_months = _fleet_months(entries, data, segments, beside=data["beside"])
    attributed_totals = [int(fleet["total_cents"]) for fleet in fleet_months]
    grand_total = sum(attributed_totals)
    for entry in entries:
        _decorate(entry["months"], attributed_totals)
        for month in entry["months"]:
            month["share_of_attributed_total_percent"] = month.pop("share_of_scope_total_percent")
        entry.update(_trend(entry["months"]))
        total = int(entry["total_cents"])
        invoices = int(entry["invoice_count"])
        entry["share_of_attributed_total_percent"] = _percent(total, grand_total)
        entry["collection_rate_percent"] = _percent(int(entry["payments_applied_cents"]), total)
        entry["balance_share_percent"] = _percent(int(entry["balance_due_cents"]), total)
        entry["average_invoice_total_cents"] = _per_unit(total, invoices)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        lambda e: (-int(e["total_cents"]), -int(e["balance_due_cents"]), e["kit_code"]),
    )
    window = data["window"]
    totals = dict(
        **_totals_head("kit", entries, segments, "invoice_count", empty=True),
        tax_percent=checked_tax,
        **_totals_sums(fleet_months, _SUM_KEYS, prefixes=_PREFIXES, window=window),
        still_out_rental_count=data["still_out_rental_count"],
        direction_counts=_money_direction_counts(entries),
    )
    return _scoped_report(
        ranked,
        code_key="kit_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(tax_percent=checked_tax, kit_code=wanted),
    )


kit_invoice_trend = _scoped_single_fn(
    kit_invoice_trend_report, "kit", "kit_code", extra_keys=("tax_percent",)
)


kit_invoice_trend_rows = _scoped_money_rows_fn("kit", "total_cents", "kit_invoice_trend_report")
