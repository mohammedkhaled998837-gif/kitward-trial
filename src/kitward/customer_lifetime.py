"""Customer lifetime value from billed charges and cash settlement.

Lifetime value is measured from the ledger, not modelled from a
retention curve. ``historical_value_cents`` is the net of every charge
kind recorded at or before ``as_of`` on rentals checked out by then:
positive charges less credits. Deposit custody never counts as value.
Cash sits beside billed value: ``cash_collected_cents`` is payments
less ordinary refunds, write-offs are non-cash settlement, and
``balance_cents`` is historical value less all settlement, matching
the customer-balance identity. A deposit refund (the ledger's
``deposit refund`` note prefix) is custody returning, never an
ordinary refund.

The only forward-looking figure is deliberately plain:
``projected_next_365_days_cents`` repeats net charges from the
trailing 365 days. It is a run rate, not a forecast model, so a
stopped customer projects zero and a credit-heavy year projects
negative; nothing is clamped. Growth is ``None`` on a zero prior year.

Everything is judged at ``as_of``: customers registered after it are
excluded and counted, and later rentals, charges, payments and
returns are invisible. Value bands describe concentration: champion
holds at least a tenth of historical value, core a twentieth,
regular a hundredth; non-positive totals give ``unranked_value``
unless a customer's own value is zero or negative. Cohorts group
rented customers by first-checkout year; retained means a checkout
in the trailing 365 days or a rental still out. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from statistics import median
from typing import Any

from kitward.customer_lifetime_data import _CHARGE_KINDS as _CHARGE_KINDS
from kitward.customer_lifetime_data import _customer_rows as _customer_rows
from kitward.customer_lifetime_entry import average_cents as _average_cents
from kitward.customer_lifetime_entry import build_customer as _build_customer
from kitward.customer_lifetime_entry import growth_percent as _growth_percent
from kitward.customer_lifetime_entry import percent as _percent
from kitward.customer_lifetime_entry import rounded_cents as _rounded_cents
from kitward.customer_segments_support import customer_report_rows as _report_rows
from kitward.customer_segments_support import evaluation_instant as _evaluation_instant
from kitward.errors import ValidationError
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.validation import require_code

Instant = datetime | str

__all__ = ["Instant", "customer_lifetime", "lifetime_report", "lifetime_rows"]


def _total(rows: list[dict[str, Any]], field: str) -> int:
    return sum(int(row[field]) for row in rows)


def _cohorts(customers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in customers:
        first = row["first_checkout_at"]
        if first is None:
            continue
        year = parse_instant(str(first), field="first_checkout_at").year
        grouped.setdefault(year, []).append(row)
    cohorts: list[dict[str, Any]] = []
    for year in sorted(grouped):
        members = grouped[year]
        retained = sum(1 for row in members if row["retained_trailing_365_days"])
        net = _total(members, "historical_value_cents")
        cohorts.append(
            {
                "cohort_year": year,
                "customer_count": len(members),
                "retained_customer_count": retained,
                "retention_percent": _percent(retained, len(members)),
                "rental_count": _total(members, "rental_count"),
                "completed_rentals": _total(members, "completed_rentals"),
                "historical_value_cents": net,
                "average_historical_value_cents": _average_cents(net, len(members)),
                "trailing_365_days_cents": _total(members, "trailing_365_days_cents"),
                "projected_next_365_days_cents": _total(members, "projected_next_365_days_cents"),
                "cash_collected_cents": _total(members, "cash_collected_cents"),
                "balance_cents": _total(members, "balance_cents"),
            }
        )
    return cohorts


def lifetime_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    customer_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked customer lifetime value judged at ``as_of``.

    Rows rank by historical value descending, then gross billed
    revenue descending, then customer code. ``customer_code`` selects
    one customer registered by ``as_of`` (unknown or not yet
    registered is ``customer_not_found``); ``limit`` caps ranked rows
    after ranking. Totals and cohorts always describe every customer
    registered by ``as_of``, before either selection. Read-only.
    """
    moment = _evaluation_instant(as_of)
    checked_limit = _checked_limit(limit)
    wanted = None if customer_code is None else require_code(customer_code, field="customer_code")
    try:
        trailing_start = moment - timedelta(days=365)
        prior_start = moment - timedelta(days=730)
    except OverflowError:
        raise ValidationError(
            "as_of is too early to measure a trailing year", code="bad_time"
        ) from None
    as_of_text = format_instant(moment)
    rows = _customer_rows(
        store, as_of_text, format_instant(trailing_start), format_instant(prior_start)
    )
    total_net = sum(int(row["net_cents"]) for row in rows)
    customers = [_build_customer(row, moment, total_net) for row in rows]
    ranked = sorted(
        customers,
        key=lambda row: (
            -int(row["historical_value_cents"]),
            -int(row["gross_cents"]),
            str(row["customer_code"]),
        ),
    )
    for position, row in enumerate(ranked, start=1):
        row["rank"] = position

    _require_known_code(
        ranked,
        wanted,
        message=f"customer {wanted!r} does not exist",
        code="customer_not_found",
        key="customer_code",
    )

    rented = [row for row in customers if int(row["rental_count"]) > 0]
    repeat = [row for row in rented if int(row["completed_rentals"]) >= 2]
    retained = [row for row in rented if row["retained_trailing_365_days"]]
    excluded_row = store.fetch_one(
        "SELECT COUNT(*) AS excluded FROM customers WHERE created_at > ?", (as_of_text,)
    )
    bands = "champion core regular occasional zero_value negative_value unranked_value never_rented"
    band_counts = {
        band: sum(1 for row in customers if row["value_band"] == band) for band in bands.split()
    }
    median_value = (
        _rounded_cents(Fraction(median([int(row["historical_value_cents"]) for row in rented])))
        if rented
        else None
    )
    totals: dict[str, Any] = {
        "customer_count": len(customers),
        "rented_customer_count": len(rented),
        "never_rented_customer_count": len(customers) - len(rented),
        "excluded_future_customer_count": int(excluded_row["excluded"]) if excluded_row else 0,
        "blocked_customer_count": sum(1 for row in customers if row["blocked"]),
        "repeat_customer_count": len(repeat),
        "repeat_customer_percent": _percent(len(repeat), len(rented)),
        "retained_customer_count": len(retained),
        "retention_percent": _percent(len(retained), len(rented)),
        "rental_count": _total(customers, "rental_count"),
        "completed_rentals": _total(customers, "completed_rentals"),
        "rentals_out": _total(customers, "rentals_out"),
        "charge_count": _total(customers, "charge_count"),
        "gross_cents": _total(customers, "gross_cents"),
        "credits_cents": _total(customers, "credits_cents"),
        "historical_value_cents": total_net,
        "average_historical_value_cents": _average_cents(total_net, len(rented)),
        "median_historical_value_cents": median_value,
        "top_customer_share_percent": (
            _percent(int(ranked[0]["historical_value_cents"]), total_net) if ranked else None
        ),
        "top_five_share_percent": _percent(_total(ranked[:5], "historical_value_cents"), total_net),
        "trailing_365_days_cents": _total(customers, "trailing_365_days_cents"),
        "prior_365_days_cents": _total(customers, "prior_365_days_cents"),
        "projected_next_365_days_cents": _total(customers, "projected_next_365_days_cents"),
        "projected_total_value_cents": _total(customers, "projected_total_value_cents"),
        "payments_cents": _total(customers, "payments_cents"),
        "ordinary_refunds_cents": _total(customers, "ordinary_refunds_cents"),
        "cash_collected_cents": _total(customers, "cash_collected_cents"),
        "writeoff_cents": _total(customers, "writeoff_cents"),
        "settlement_cents": _total(customers, "settlement_cents"),
        "balance_cents": _total(customers, "balance_cents"),
        "deposit_held_cents": _total(customers, "deposit_held_cents"),
        "deposit_refunds_cents": _total(customers, "deposit_refunds_cents"),
        "deposit_custody_cents": _total(customers, "deposit_custody_cents"),
        "band_counts": band_counts,
    }
    totals["growth_percent"] = _growth_percent(
        int(totals["trailing_365_days_cents"]), int(totals["prior_365_days_cents"])
    )
    totals["collection_percent"] = _percent(int(totals["cash_collected_cents"]), total_net)
    totals["settlement_percent"] = _percent(int(totals["settlement_cents"]), total_net)

    selected = ranked
    if wanted is not None:
        selected = [row for row in ranked if row["customer_code"] == wanted]
    truncated = False
    if checked_limit is not None and len(selected) > checked_limit:
        selected = selected[:checked_limit]
        truncated = True
    return {
        "as_of": as_of_text,
        "trailing_365_days_starts_after": format_instant(trailing_start),
        "prior_365_days_starts_after": format_instant(prior_start),
        "customers": selected,
        "customer_count": len(selected),
        "truncated": truncated,
        "cohorts": _cohorts(customers),
        "totals": totals,
    }


def customer_lifetime(
    store: Store, customer_code: str, *, as_of: Instant | None = None
) -> dict[str, Any]:
    """One customer's lifetime row, keeping its fleet rank and share."""
    report = lifetime_report(store, as_of=as_of, customer_code=customer_code)
    customers = report["customers"]
    assert isinstance(customers, list) and len(customers) == 1
    row = dict(customers[0])
    row["as_of"] = report["as_of"]
    return row


def lifetime_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a lifetime report to one row per customer.

    Refuses mappings that did not come from :func:`lifetime_report`,
    so a hand-built dict cannot be rendered as if it were measured.
    """
    return _report_rows(report, "historical_value_cents", "lifetime_report")
