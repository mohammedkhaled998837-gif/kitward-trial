"""Kit tax trend: monthly modelled tax per kit over time.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
the kit invoice trend (derived documents cohorted by return month,
tax on the whole subtotal) and the kit charge trend (what charges
are made of): this follows the tax model of
:mod:`kitward.tax_reports` month by month per kit. A charge belongs
to its UTC creation month, split evenly across its rental's lines,
the sign-carrying remainder to the first line by depot then asset
code. Rental, late, damage, cleaning and delivery charges are
taxable; ``other`` is non-taxable and never enters the base.
Negative taxable charges are adjustments reducing the net taxable
figure.

Each line's share lands in full in every kit containing that asset
under the current register, so a shared component counts in each of
its kits and kit figures are kit-attributed, never a partition of
the window. Tax is modelled, never posted: each kit-month's taxable
base is its net taxable share floored at zero, taxed at the
caller's whole percent with ``percent_of`` rounding, so a month
whose credits outweigh its taxable charges owes no tax and is owed
no credit, and attributed tax is a sum of floored kit-months -- it
can differ from taxing the whole window, or each component, at
once. Beside the attributed figures, ``distinct_*`` counts each
share on a kitted asset once, ``unkitted_*`` the shares on assets
in no kit and ``unattributed_*`` line-less charges; those three
floor per asset-month (per rental-month line-less), so they
reconcile exactly to every window charge and modelled tax cell,
matching the asset tax trend's window. A charge touches a kit when
any line names a component; it is whole when its lines include
every component, partial otherwise. Charge counts are component
incidences. Months zero-filled, partial months ``complete: False``,
never scaled. Trend: least-squares fit of monthly tax, exact
fractions at two decimals; direction beyond 5%/month of mean
absolute tax, fewer than two charged months ``insufficient_data``,
momentum compares halves. Every registered kit appears, empty
included; rank by tax, taxable base, code, a kit filter keeps the
fleet rank and ``limit`` caps the list only. Fleet months and
totals always cover every kit.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_invoice_trend import _checked_tax
from kitward.asset_revenue_trend import _checked_limit, _month_segments, _percent
from kitward.asset_tax_trend import _KINDS, _SUM_KEYS, _blank_month, _decorate, _trend
from kitward.kit_tax_trend_cohort import PREFIXES as _PREFIXES
from kitward.kit_tax_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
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
from kitward.trend_support import checked_window as _checked_window
from kitward.validation import require_code

Instant = datetime | str

__all__ = ["Instant", "kit_tax_trend", "kit_tax_trend_report", "kit_tax_trend_rows"]


_fleet_months = _scoped_fleet_months_fn(
    _blank_month, _SUM_KEYS, "kit", ("charge_count",), beside_prefixes=_PREFIXES
)


_reasons = _reasons_fn(
    ("tax_growing", "tax_declining", "charge_count", "no_charges"),
    lambda e: (bool(e["charge_count"]) and not e["tax_cents"], "no_tax_due"),
    lambda e: (int(e["taxable_adjustments_cents"]) < 0, "adjustments_present"),
    lambda e: (bool(e["non_taxable_charge_count"]), "non_taxable_present"),
    lambda e: (any(int(m["net_taxable_cents"]) < 0 for m in e["months"]), "base_floored"),
    lambda e: (bool(e["charge_count"]) and not e["whole_charge_count"], "never_whole"),
    lambda e: (bool(e["empty"]), "empty"),
    lambda e: (bool(e["unrentable_components"]), "unrentable_component"),
)


def kit_tax_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    tax_percent: int = 0,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly modelled-tax trend per kit; read-only. Bad instants,
    reversed/empty or >10-year windows and bad tax refused;
    ``kit_code`` lists only that kit at its fleet rank (unknown
    ``kit_not_found``); ``limit`` caps the list only."""
    # Tax is refused before the row cap, as before: window first with
    # no cap, then tax, then the cap.
    start, end, _ = _checked_window(starts_at, ends_at, None, moment_fn=_checked_moment)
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
        ("whole_charge_count", "partial_charge_count", "customer_count"),
    ):
        members = components[kit_id]
        kit_kinds = data["kinds"].get(kit_id, dict.fromkeys(_KINDS, 0))
        kit_counts = data["kind_counts"].get(kit_id, dict.fromkeys(_KINDS, 0))
        entries.append(
            dict(
                **_kit_entry_head(kit, members),
                months=months,
                rental_count=len(data["kit_rentals"].get(kit_id, set())),
                customer_count=len(data["kit_customers"].get(kit_id, set())),
                whole_charge_count=sum(int(m["whole_charge_count"]) for m in months),
                partial_charge_count=sum(int(m["partial_charge_count"]) for m in months),
                **_month_sums(months, _SUM_KEYS),
                **_kind_fields(kit_kinds, _KINDS, "cents"),
                **_kind_fields(kit_counts, _KINDS, "charge_count"),
            )
        )

    fleet_months = _fleet_months(entries, data, segments, beside=data["beside"])
    attributed_tax = [int(fleet["tax_cents"]) for fleet in fleet_months]
    grand_tax = sum(attributed_tax)
    for entry in entries:
        _decorate(entry["months"], attributed_tax)
        for month in entry["months"]:
            month["share_of_attributed_tax_percent"] = month.pop("share_of_scope_tax_percent")
        entry.update(_trend(entry["months"]))
        tax = int(entry["tax_cents"])
        taxable = int(entry["taxable_charge_count"])
        entry["share_of_attributed_tax_percent"] = _percent(tax, grand_tax)
        entry["effective_tax_rate_percent"] = _percent(tax, int(entry["taxable_base_cents"]))
        entry["tax_share_of_charges_percent"] = _percent(tax, int(entry["charges_total_cents"]))
        entry["average_tax_per_taxable_charge_cents"] = _per_unit(tax, taxable)
        rentals = int(entry["rental_count"])
        entry["tax_per_rental_cents"] = _per_unit(tax, rentals)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["tax_cents"]), -int(e["taxable_base_cents"]), e["kit_code"]),
    )
    window = data["window"]
    totals = dict(
        **_totals_head("kit", entries, segments, "charge_count", empty=True),
        tax_percent=checked_tax,
        **_totals_sums(fleet_months, _SUM_KEYS, prefixes=_PREFIXES, window=window),
        **_kind_totals(entries, _KINDS, "cents"),
        **_kind_totals(entries, _KINDS, "charge_count"),
        window_rental_count=data["window_rental_count"],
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


kit_tax_trend = _scoped_single_fn(
    kit_tax_trend_report, "kit", "kit_code", extra_keys=("tax_percent",)
)


kit_tax_trend_rows = _scoped_money_rows_fn("kit", "tax_cents", "kit_tax_trend_report")
