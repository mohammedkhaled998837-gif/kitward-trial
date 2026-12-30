"""Customer discount trend: monthly quote discount per customer.

Read-only cohort over reservations created in the half-open window
``[starts_at, ends_at)``, cohorted by UTC creation month. List price
is exact: snapshotted daily rates times billable days (two-hour
grace), as in :mod:`kitward.discount_effectiveness`. A booking's
discount is list less stored ``quoted_cents``. Gross discount (the
positive part) is the headline series; a negative discount on a
priced booking is an uplift, totalled beside it as gross uplift and
never netted away silently, and a line-less booking has no list, so
its quoted cents sit in the ``no_list`` band rather than counting
as an uplift. Net discount is list less quoted throughout, so
gross discount less gross uplift less no-list quoted equals net.

Depth bands follow the effectiveness report: ``premium`` below
zero, ``none`` at zero, ``shallow`` to 10 percent, ``standard`` to
25, ``deep`` to 50, ``extreme`` beyond, ``no_list`` when list is
zero. Conversion is ever-confirmed (audit trail, confirmed status
or a rental), so confirmed-then-cancelled still converted; this is
association over time, not a causal claim about discounting, and
discount-code uses are not added here: a code folded into a booking
already sits inside ``quoted_cents``.

The whole booking belongs to its customer, line-less included;
nothing is split. Depot/category filters scope by the first line
(depot then asset code), current register values; excluded bookings
total beside scope as out-of-scope, so scope + out-of-scope equals
every window booking. Every registered customer appears, blocked
flagged. Months zero-filled, partial months ``complete: False``,
never scaled. Trend: least-squares fit of monthly gross discount,
exact fractions at two decimals; direction beyond 5%/month of mean
absolute gross discount, fewer than two active months
``insufficient_data``, momentum compares halves. Rank by gross
discount, net discount, code; ``limit`` caps the list only.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_revenue_trend import _percent, _require_filter
from kitward.customer_discount_trend_cohort import BAND_SUM_KEYS as _BAND_SUM_KEYS
from kitward.customer_discount_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.customer_discount_trend_cohort import aggregates as _aggregates
from kitward.customer_discount_trend_cohort import blank_band as _blank_band
from kitward.customer_discount_trend_cohort import blank_month as _blank_month
from kitward.customer_discount_trend_reading import decorate as _decorate
from kitward.customer_discount_trend_reading import reasons as _reasons
from kitward.customer_discount_trend_reading import trend as _trend
from kitward.discount_effectiveness import _BANDS
from kitward.errors import NotFoundError
from kitward.scoped_trend_support import customer_entry_head as _customer_entry_head
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows as _scoped_money_rows
from kitward.scoped_trend_support import scoped_money_single as _money_single
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store
from kitward.trend_engine import TrendSpec, register, spec_report, spec_rows
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import Instant as Instant
from kitward.trend_support import TrendCall

__all__ = [
    "SPEC",
    "Instant",
    "customer_discount_trend",
    "customer_discount_trend_report",
    "customer_discount_trend_rows",
]


_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "customer",
    (),
    scope_counts=(("active_customer_count", "scope_by_month"),),
)


def _build(call: TrendCall) -> dict[str, Any]:
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    customer_code, depot_code = call.customer_code, call.depot_code
    category_code, limit = call.category_code, call.limit
    win = _report_window(
        starts_at,
        ends_at,
        limit,
        customer_code,
        field="customer",
        moment_fn=_checked_moment,
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    if (
        wanted is not None
        and store.fetch_one("SELECT code FROM customers WHERE code = ?", (wanted,)) is None
    ):
        raise NotFoundError(f"customer {wanted!r} does not exist", code="customer_not_found")
    depot = _require_filter(store, depot_code, field="depot")
    category = _require_filter(store, category_code, field="category")
    customers = store.fetch_all(
        "SELECT id, code, name, blocked, credit_limit_cents FROM customers ORDER BY code"
    )
    data = _aggregates(store, _CohortWindow(start_text, end_text, segments), depot, category)
    entries: list[dict[str, Any]] = []
    for customer, customer_id, months in _entity_month_rows(
        customers, data, segments, _blank_month
    ):
        by_band = data["bands"].get(customer_id, {name: _blank_band(name) for name in _BANDS})
        entries.append(
            dict(
                **_customer_entry_head(customer),
                credit_limit_cents=int(customer["credit_limit_cents"]),
                months=months,
                by_band=[by_band[name] for name in _BANDS],
                **_month_sums(months, _SUM_KEYS),
            )
        )

    fleet_months = _fleet_months(entries, data, segments)
    scope_gross = [int(fleet["gross_discount_cents"]) for fleet in fleet_months]
    grand_gross = sum(scope_gross)
    for entry in entries:
        _decorate(entry["months"], scope_gross)
        entry.update(_trend(entry["months"]))
        gross = int(entry["gross_discount_cents"])
        discounted = int(entry["discounted_count"])
        entry["share_of_scope_gross_discount_percent"] = _percent(gross, grand_gross)
        entry["net_discount_percent"] = _percent(
            int(entry["net_discount_cents"]), int(entry["list_cents"])
        )
        entry["gross_discount_percent"] = _percent(gross, int(entry["list_cents"]))
        entry["conversion_percent"] = _percent(
            int(entry["ever_confirmed_count"]), int(entry["reservation_count"])
        )
        entry["average_gross_discount_per_discounted_cents"] = _per_unit(gross, discounted)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (
            -int(e["gross_discount_cents"]),
            -int(e["net_discount_cents"]),
            e["customer_code"],
        ),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    fleet_bands = {name: _blank_band(name) for name in _BANDS}
    for entry in entries:
        for row in entry["by_band"]:
            target = fleet_bands[str(row["band"])]
            for key in _BAND_SUM_KEYS:
                target[key] += int(row[key])
    totals = dict(
        **_totals_head("customer", entries, segments, "reservation_count"),
        by_band=[fleet_bands[name] for name in _BANDS],
        **_totals_sums(fleet_months, _SUM_KEYS, outside=outside, window=window),
        direction_counts=direction_counts,
    )
    return _trend_report(
        ranked,
        "customer",
        win,
        fleet_months,
        totals,
        head=dict(customer_code=wanted, depot_code=depot, category_code=category),
    )


def _rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One row per customer-month; foreign mappings refused."""
    return _scoped_money_rows(
        report, "customer", "gross_discount_cents", "customer_discount_trend_report"
    )


# The report definition: metric, scope and the attribution rule --
# the whole booking belongs to its customer, nothing is split.
SPEC = register(
    TrendSpec(
        metric="discount",
        scope="customer",
        attribution="whole_booking",
        report_name="customer_discount_trend_report",
        doc="Monthly quote-discount trend per customer; read-only. Bad\n"
        "    instants, reversed/empty or >10-year windows and unknown filters\n"
        "    refused; ``limit`` caps the list only. A customer filter keeps\n"
        "    fleet rank.",
        options=("customer_code", "depot_code", "category_code", "limit"),
        build=_build,
        rows=_rows,
    )
)

customer_discount_trend_report = spec_report(SPEC)

customer_discount_trend_rows = spec_rows(SPEC)


def customer_discount_trend(
    store: Store,
    customer_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
) -> dict[str, Any]:
    """One customer's entry at fleet rank, with fleet months/totals."""
    return _money_single(
        customer_discount_trend_report,
        store,
        starts_at,
        ends_at,
        customer_code,
        kwargs=dict(depot_code=depot_code, category_code=category_code),
    )
