"""Customer tax trend: monthly modelled tax per customer.

Read-only, half-open window ``[starts_at, ends_at)`` on each charge's
recorded ``created_at`` month, following :mod:`kitward.tax_reports`:
rental, late, damage, cleaning and delivery charges are taxable,
``other`` charges are non-taxable, and negative taxable charges are
adjustments reducing the base. Tax is a model, not a ledger entry:
nothing is posted, and the caller supplies the whole percent.

The base is floored at zero per customer-month, so a month whose
credits outweigh its taxable charges owes no tax and is owed no tax
credit; tax is ``percent_of`` that floored base, rounded half away
from zero. Because flooring and rounding happen per customer-month,
the summed tax can differ by cents from tax on the whole-period
base; neither figure is adjusted to force agreement. This differs
from the invoice trend, which cohorts by return month and taxes the
whole subtotal: here ``other`` money never enters the base.

The whole charge belongs to the reservation's customer, line-less
rentals included; nothing is split or guessed. Depot/category
filters scope by the rental's first line (depot then asset code),
current register values; excluded charges total beside scope as
out-of-scope, so scope + out-of-scope equals every window charge.
Every registered customer appears, blocked flagged. Months
zero-filled, partial months ``complete: False``, never scaled.
Trend: least-squares fit of monthly tax, exact fractions at two
decimals; direction beyond 5%/month of mean absolute tax, fewer
than two charged months ``insufficient_data``, momentum compares
halves. Rank by tax, taxable base, code; ``limit`` caps the list
only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_invoice_trend import _checked_tax
from kitward.asset_revenue_trend import (
    _checked_limit,
    _month_segments,
    _percent,
    _require_filter,
)
from kitward.customer_tax_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.customer_tax_trend_cohort import aggregates as _aggregates
from kitward.customer_tax_trend_cohort import blank_kind as _blank_kind
from kitward.customer_tax_trend_cohort import blank_month as _blank_month
from kitward.customer_tax_trend_reading import decorate as _decorate
from kitward.customer_tax_trend_reading import reasons as _reasons
from kitward.customer_tax_trend_reading import trend as _trend
from kitward.errors import NotFoundError
from kitward.ledger import CHARGE_KINDS
from kitward.scoped_trend_support import customer_entry_head as _customer_entry_head
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_money_single as _money_single
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_window as _checked_window
from kitward.validation import require_code

Instant = datetime | str

__all__ = [
    "Instant",
    "customer_tax_trend",
    "customer_tax_trend_report",
    "customer_tax_trend_rows",
]


_fleet_months = _scoped_fleet_months_fn(_blank_month, _SUM_KEYS, "customer", ("charge_count",))


def customer_tax_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    tax_percent: int = 0,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly modelled-tax trend per customer; read-only. Bad
    instants, reversed/empty or >10-year windows, bad tax and unknown
    filters refused; ``limit`` caps the list only. A customer filter
    keeps fleet rank."""
    # Tax is refused before the row cap, as before: window first with
    # no cap, then tax, then the cap.
    start, end, _ = _checked_window(starts_at, ends_at, None, moment_fn=_checked_moment)
    checked_tax = _checked_tax(tax_percent)
    checked_limit = _checked_limit(limit)
    wanted = require_code(customer_code, field="customer") if customer_code is not None else None
    if (
        wanted is not None
        and store.fetch_one("SELECT code FROM customers WHERE code = ?", (wanted,)) is None
    ):
        raise NotFoundError(f"customer {wanted!r} does not exist", code="customer_not_found")
    depot = _require_filter(store, depot_code, field="depot")
    category = _require_filter(store, category_code, field="category")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    customers = store.fetch_all(
        "SELECT id, code, name, blocked, credit_limit_cents FROM customers ORDER BY code"
    )
    data = _aggregates(store, start_text, end_text, segments, depot, category, checked_tax)
    entries: list[dict[str, Any]] = []
    for customer, customer_id, months in _entity_month_rows(
        customers, data, segments, _blank_month
    ):
        by_kind = data["kinds"].get(customer_id, {k: _blank_kind(k) for k in CHARGE_KINDS})
        entries.append(
            dict(
                **_customer_entry_head(customer),
                credit_limit_cents=int(customer["credit_limit_cents"]),
                months=months,
                by_kind=[by_kind[kind] for kind in CHARGE_KINDS],
                rental_count=len(data["customer_rentals"].get(customer_id, set())),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    fleet_months = _fleet_months(entries, data, segments)
    scope_tax = [int(fleet["tax_cents"]) for fleet in fleet_months]
    grand_tax = sum(scope_tax)
    for entry in entries:
        _decorate(entry["months"], scope_tax)
        entry.update(_trend(entry["months"]))
        tax = int(entry["tax_cents"])
        taxable_charges = int(entry["taxable_charge_count"])
        entry["share_of_scope_tax_percent"] = _percent(tax, grand_tax)
        entry["effective_tax_rate_percent"] = _percent(tax, int(entry["taxable_base_cents"]))
        entry["taxable_share_percent"] = _percent(
            int(entry["net_taxable_cents"]), int(entry["charges_total_cents"])
        )
        entry["average_tax_per_taxable_charge_cents"] = _per_unit(tax, taxable_charges)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["tax_cents"]), -int(e["taxable_base_cents"]), e["customer_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    fleet_kinds = {kind: _blank_kind(kind) for kind in CHARGE_KINDS}
    for entry in entries:
        for row in entry["by_kind"]:
            target = fleet_kinds[str(row["kind"])]
            for key in ("gross_cents", "adjustments_cents", "total_cents", "charge_count"):
                target[key] += int(row[key])
    totals = dict(
        **_totals_head("customer", entries, segments, "charge_count"),
        tax_percent=checked_tax,
        by_kind=[fleet_kinds[kind] for kind in CHARGE_KINDS],
        **_totals_sums(fleet_months, _SUM_KEYS, outside=outside, window=window),
        direction_counts=direction_counts,
    )
    return _scoped_report(
        ranked,
        code_key="customer_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(
            tax_percent=checked_tax, customer_code=wanted, depot_code=depot, category_code=category
        ),
    )


def customer_tax_trend(
    store: Store,
    customer_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    tax_percent: int = 0,
    depot_code: str | None = None,
    category_code: str | None = None,
) -> dict[str, Any]:
    """One customer's entry at fleet rank, with fleet months/totals."""
    return _money_single(
        customer_tax_trend_report,
        store,
        starts_at,
        ends_at,
        customer_code,
        kwargs=dict(tax_percent=tax_percent, depot_code=depot_code, category_code=category_code),
        extra_keys=("tax_percent",),
    )


customer_tax_trend_rows = _scoped_money_rows_fn(
    "customer", "tax_cents", "customer_tax_trend_report"
)
