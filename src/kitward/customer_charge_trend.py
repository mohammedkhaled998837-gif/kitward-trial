"""Customer charge trend: monthly billed-charge mix and intensity.

Read-only, half-open window ``[starts_at, ends_at)``. A charge belongs
to the UTC month it was created in and, whole, to the customer whose
reservation the rental came from; a charge on a line-less rental still
counts for that customer. This is the composition reading of the
ledger, distinct from the revenue trend's run rate and the payment
trend's cash: every kind (``rental``, ``late``, ``damage``,
``cleaning``, ``delivery``, ``other``) is tracked net and by count,
grouped into core (``rental`` + ``delivery``), friction (``late`` +
``damage`` + ``cleaning``) and ``other``. Positive charges are gross,
negative charges are credits (a positive magnitude beside gross), zero
charges count and move nothing, net is gross less credits. Payments
and deposit custody never appear: they settle or hold money.

A depot/category filter narrows scope to charges whose rental's first
line (depot code, then asset code) is homed there or in that category,
on current register values; charges outside it total as out-of-scope
beside the scope, so scope plus out-of-scope equals every charge in
the window. A customer filter lists only that customer at fleet rank;
fleet months and totals always cover the whole scope. Months are
zero-filled UTC calendar months, partly covered ones ``complete:
False`` and never scaled up. The trend is a least-squares fit of
monthly net, exact fractions at two decimals; direction compares slope
with mean absolute net (beyond 5% per month ``growing``/``declining``,
inside it ``stable``), fewer than two charged months is
``insufficient_data``, momentum and friction-share movement pool each
half. Rows rank by net, then gross, then code; ``limit`` caps that list
only. Every registered customer appears, blocked flagged."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.customer_charge_trend_cohort import (
    KINDS as _KINDS,
)
from kitward.customer_charge_trend_cohort import (
    SUM_KEYS as _SUM_KEYS,
)
from kitward.customer_charge_trend_cohort import (
    aggregates as _aggregates,
)
from kitward.customer_charge_trend_cohort import (
    blank_month as _blank_month,
)
from kitward.customer_charge_trend_reading import decorate as _decorate
from kitward.customer_charge_trend_reading import reasons as _reasons
from kitward.customer_charge_trend_reading import trend as _trend
from kitward.errors import ValidationError
from kitward.markers import stored_moment
from kitward.scoped_trend_support import customer_entry_head as _customer_entry_head
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store
from kitward.trend_support import percent as _percent
from kitward.trend_support import require_filter as _require_filter

Instant = datetime | str

__all__ = [
    "Instant",
    "customer_charge_trend",
    "customer_charge_trend_report",
    "customer_charge_trend_rows",
]


_fleet_months = _scoped_fleet_months_fn(_blank_month, _SUM_KEYS, "customer", ("charge_count",))


def _moment(value: Instant, *, field: str) -> datetime:
    """One whole-second aware instant; hostile tzinfo refused typed."""
    if isinstance(value, str) and "." in value:  # parser truncates fractions; refuse first
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    if isinstance(value, datetime) and value.tzinfo is not None:
        try:
            offset = value.utcoffset()
        except Exception:
            raise ValidationError(f"{field} must carry a real offset", code="bad_time") from None
        if (
            offset is None
            or not isinstance(offset, timedelta)
            or abs(offset) >= timedelta(hours=24)
        ):
            raise ValidationError(f"{field} must carry a real offset", code="bad_time")
    try:
        return stored_moment(value, field=field)
    except OverflowError:
        raise ValidationError(f"{field} is out of range", code="bad_time") from None


def customer_charge_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly billed-charge trend per customer; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
    win = _report_window(
        starts_at, ends_at, limit, customer_code, field="customer_code", moment_fn=_moment
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    depot = _require_filter(store, depot_code, field="depot")
    category = _require_filter(store, category_code, field="category")
    customers = store.fetch_all(
        "SELECT id, code, name, blocked, credit_limit_cents FROM customers ORDER BY code"
    )
    _require_known_code(
        customers,
        wanted,
        message=f"customer {wanted!r} does not exist",
        code="customer_not_found",
    )
    data = _aggregates(store, start_text, end_text, segments, depot, category)
    kind_keys = [f"{kind}_cents" for kind in _KINDS] + [f"{kind}_charge_count" for kind in _KINDS]
    entries: list[dict[str, Any]] = []
    for customer, customer_id, months in _entity_month_rows(
        customers, data, segments, _blank_month
    ):
        entries.append(
            dict(
                **_customer_entry_head(customer),
                credit_limit_cents=int(customer["credit_limit_cents"]),
                months=months,
                rental_count=len(data["customer_rentals"].get(customer_id, set())),
                asset_count=len(data["customer_assets"].get(customer_id, set())),
                largest_charge_cents=data["largest"].get(customer_id),
                largest_credit_cents=data["largest_credit"].get(customer_id),
                **_month_sums(months, (*_SUM_KEYS, *kind_keys)),
            )
        )

    fleet_months = _fleet_months(entries, data, segments, extra_sum_keys=kind_keys)
    scope_nets = [int(fleet["net_cents"]) for fleet in fleet_months]
    total_net = sum(scope_nets)
    for entry in entries:
        _decorate(entry["months"], scope_nets)
        entry.update(_trend(entry["months"]))
        gross, net = int(entry["gross_cents"]), int(entry["net_cents"])
        entry["by_kind"] = {
            kind: dict(
                net_cents=int(entry[f"{kind}_cents"]),
                count=int(entry[f"{kind}_charge_count"]),
                share_of_net_percent=_percent(int(entry[f"{kind}_cents"]), net),
            )
            for kind in _KINDS
        }
        dominant = max(_KINDS, key=lambda kind: (int(entry[f"{kind}_cents"]), kind))
        entry["dominant_kind"] = dominant if entry["charge_count"] else None
        entry["share_of_scope_net_percent"] = _percent(net, total_net)
        entry["credit_rate_percent"] = _percent(int(entry["credits_cents"]), gross)
        entry["friction_share_percent"] = _percent(int(entry["friction_cents"]), net)
        entry["core_share_percent"] = _percent(int(entry["core_cents"]), net)
        charges, rentals = int(entry["charge_count"]), int(entry["rental_count"])
        entry["average_charge_cents"] = _per_unit(net, charges)
        entry["net_per_rental_cents"] = _per_unit(net, rentals)
        entry["charges_per_rental"] = _per_unit(charges, rentals)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["net_cents"]), -int(e["gross_cents"]), str(e["customer_code"])),
    )
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "customer", entries, segments, "charge_count", ranked=ranked, top_key="charge_count"
        ),
        **_totals_sums(fleet_months, (*_SUM_KEYS, *kind_keys), outside=outside, window=window),
        window_rental_count=data["window_rental_count"],
        direction_counts=_money_direction_counts(entries),
    )
    return _trend_report(
        ranked,
        "customer",
        win,
        fleet_months,
        totals,
        head=dict(customer_code=wanted, depot_code=depot, category_code=category),
    )


customer_charge_trend = _scoped_single_fn(customer_charge_trend_report, "customer", "customer_code")


customer_charge_trend_rows = _scoped_money_rows_fn(
    "customer", "net_cents", "customer_charge_trend_report"
)
