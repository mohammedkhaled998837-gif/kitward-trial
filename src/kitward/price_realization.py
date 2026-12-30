"""Price realization: list price against realized rental revenue.

Read-only. The cohort is rentals checked out in the half-open
window ``[starts_at, ends_at)``. List price is exact: each
reservation line's snapshotted daily rate times the reservation
window's billable days (the standard two-hour grace), so later
rate changes never rewrite history. Realized revenue is the net of
``rental``-kind charges on the rental whenever recorded, credits
included; late, damage, cleaning, delivery and other charges are
reported beside the figures, never inside realization, and deposits
are custody, never revenue.

Three prices are compared per rental: list, the stored
``quoted_cents`` (pricing-rule discounts and uplifts live in the
gap between them) and realized. Leakage is list less realized;
realization above 100 percent is a premium, usually extension
charges recorded as rental kind, and is named as such rather than
clamped. A rental still out is ``provisional``: its charges may
still grow.

Rental charges name a rental, not a line, so category, depot and
asset views split each rental's gross and credits evenly across
its lines with the sign-carrying remainder to the first line by
depot then asset code, the revenue-breakdown rule; views sum back
to the fleet to the cent. Quoted cents are allocated to lines by
list-price share with largest-remainder rounding (equal shares
when list is zero) so quoted views also reconcile. Category and
depot are current register values. A depot or category filter
keeps only matching lines of each rental and the matching share
of its charges; a customer filter keeps whole rentals.

Bands on the exact realization fraction: ``premium`` above 100,
``full`` at least 98, ``strong`` at least 90, ``discounted`` at
least 75, ``deep_discount`` below that, and ``no_list`` when list
price is zero (realization ``None``, never fabricated).
Percentages are exact fractions at two decimals, half away from
zero.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.price_realization_cohort import load as _load
from kitward.price_realization_figures import BANDS as _BANDS
from kitward.price_realization_figures import figures as _figures
from kitward.price_realization_figures import rental_entries as _rental_entries
from kitward.price_realization_figures import rollup as _rollup
from kitward.store import Store
from kitward.timeparse import parse_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import moment as _moment
from kitward.trend_support import require_window_cap
from kitward.trend_support import rounded as _rounded
from kitward.validation import require_code

Instant = datetime | str

__all__ = [
    "Instant",
    "price_realization_report",
    "price_realization_rows",
    "rental_price_realization",
]


def price_realization_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Price realization for rentals checked out in the window.

    Read-only. ``limit`` caps the ranked rental list only; totals
    and rollups always cover the whole cohort.
    """
    starts = _moment(starts_at, field="starts_at")
    ends = _moment(ends_at, field="ends_at")
    if ends <= starts:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    require_window_cap(starts, ends)
    limit = _checked_limit(limit)
    for code, query, field, error in (
        (
            customer_code,
            "SELECT id FROM customers WHERE code = ?",
            "customer_code",
            "customer_not_found",
        ),
        (depot_code, "SELECT id FROM depots WHERE code = ?", "depot_code", "depot_not_found"),
        (
            category_code,
            "SELECT id FROM categories WHERE code = ?",
            "category_code",
            "category_not_found",
        ),
    ):
        if code is None:
            continue
        checked = require_code(code, field=field)
        if store.fetch_one(query, (checked,)) is None:
            raise NotFoundError(f"{field} {checked} not found", code=error)
    rows = _load(
        store,
        starts,
        ends,
        customer_code=customer_code,
        depot_code=depot_code,
        category_code=category_code,
    )
    entries = _rental_entries(rows)
    ratios = sorted(
        Fraction(int(entry["realized_cents"]) * 100, int(entry["list_cents"]))
        for entry in entries
        if int(entry["list_cents"]) > 0
    )
    median: float | None = None
    if ratios:
        middle = len(ratios) // 2
        median = _rounded(
            ratios[middle] if len(ratios) % 2 else (ratios[middle - 1] + ratios[middle]) / 2
        )
    totals = _figures(rows)
    # Band counts in totals are per rental, not per line.
    totals["band_counts"] = {
        band: sum(1 for entry in entries if entry["band"] == band) for band in _BANDS
    }
    totals["provisional_rentals"] = sum(1 for entry in entries if entry["provisional"])
    totals["other_charges_cents"] = sum(int(row["other_charges_cents"]) for row in rows)
    totals["median_realization_percent"] = median
    totals["worst_rental_id"] = entries[0]["rental_id"] if entries else None
    return {
        "starts_at": starts.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ends_at": ends.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "customer_code": customer_code,
        "depot_code": depot_code,
        "category_code": category_code,
        "totals": totals,
        "rentals": entries if limit is None else entries[:limit],
        "by_customer": _rollup(rows, "customer_code"),
        "by_category": _rollup(rows, "category_code"),
        "by_depot": _rollup(rows, "depot_code"),
        "by_asset": _rollup(rows, "asset_code"),
    }


def rental_price_realization(store: Store, rental_id: int) -> dict[str, Any]:
    """One rental's realization entry; rank is ``None`` alone."""
    if isinstance(rental_id, bool) or not isinstance(rental_id, int) or rental_id < 1:
        raise ValidationError("rental_id must be a positive whole number", code="bad_int")
    if rental_id > 2**63 - 1:
        raise ValidationError("rental_id is too large", code="bad_int")
    row = store.fetch_one("SELECT checked_out_at FROM rentals WHERE id = ?", (rental_id,))
    if row is None:
        raise NotFoundError(f"rental {rental_id} not found", code="rental_not_found")
    checked_out = parse_instant(str(row["checked_out_at"]))
    report = price_realization_report(store, checked_out, checked_out + timedelta(seconds=1))
    for entry in report["rentals"]:
        if entry["rental_id"] == rental_id:
            entry = dict(entry)
            entry["rank"] = None
            return entry
    raise NotFoundError(f"rental {rental_id} not found", code="rental_not_found")


def price_realization_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one scalar row per rental."""
    rentals = report.get("rentals") if isinstance(report, Mapping) else None
    if not isinstance(rentals, list) or not all(
        isinstance(entry, Mapping) and "rental_id" in entry and "band" in entry for entry in rentals
    ):
        raise ValidationError("report is not a price realization report", code="bad_report")
    keys = (
        "rank",
        "rental_id",
        "customer_code",
        "checked_out_at",
        "status",
        "provisional",
        "billable_days",
        "lines",
        "list_cents",
        "quoted_cents",
        "gross_rental_cents",
        "rental_credits_cents",
        "realized_cents",
        "leakage_cents",
        "realization_percent",
        "quote_discount_percent",
        "other_charges_cents",
        "band",
    )
    return [{key: entry.get(key) for key in keys} for entry in rentals]
