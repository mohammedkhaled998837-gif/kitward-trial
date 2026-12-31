"""Customer core of the revenue trend: monthly billed revenue.

The customer takes each charge whole; net splits into core
(``rental`` + ``delivery``), friction (``late`` + ``damage`` +
``cleaning``) and ``other``. Every registered customer appears.
This is the reading the revenue metric's customer scope decorates;
it lived in the removed profitability metric and moved here
unchanged when that metric left.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_report_support import CHARGE_KINDS as KINDS
from kitward.scoped_trend_support import (
    customer_entry_head,
    direction_counts,
    kind_fields,
    month_sums,
    profit_trend,
    rank_entries,
    report_window,
    require_known_code,
    scoped_blank_month_fn,
)
from kitward.scoped_trend_support import trend_report as scoped_trend_report
from kitward.trend.scopes import MetricCells, customer_scope
from kitward.trend_support import UTILIZATION_DIRECTIONS as DIRECTIONS
from kitward.trend_support import CohortWindow, TrendCall, change_percent, percent, trend_report

__all__ = ["customer_revenue_core_report"]


CUSTOMER_SUM_KEYS = (
    "gross_revenue_cents",
    "credits_cents",
    "net_cents",
    "core_cents",
    "friction_cents",
    "other_cents",
    "charge_count",
    "rental_count",
)
_customer_blank = scoped_blank_month_fn(CUSTOMER_SUM_KEYS)
CORE, FRICTION = ("rental", "delivery"), ("late", "damage", "cleaning")


def _customer_add_share(cell: dict[str, Any], kind: str, amount: int) -> None:
    if amount > 0:
        cell["gross_revenue_cents"] += amount
    elif amount < 0:
        cell["credits_cents"] += -amount
    cell["net_cents"] += amount
    cell["charge_count"] += 1
    if kind in CORE:
        cell["core_cents"] += amount
    elif kind in FRICTION:
        cell["friction_cents"] += amount
    else:
        cell["other_cents"] += amount


_customer_cells = MetricCells(_customer_blank, _customer_add_share, CUSTOMER_SUM_KEYS, KINDS)


def _customer_trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope, direction, momentum, volatility and streaks for one series."""
    return profit_trend(
        months,
        value_key="net_cents",
        stem="net",
        active=lambda month: bool(month["charge_count"]),
        streaks=True,
    )


def _customer_entries_and_fleet(
    customers: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    monthly: dict[tuple[int, str], dict[str, Any]],
    rental_counts: dict[int, int],
    kind_totals: dict[int, dict[str, int]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Decorated customer entries and fleet months, unranked."""
    entries: list[dict[str, Any]] = []
    for customer in customers:
        customer_id = int(customer["id"])
        months = [
            dict(monthly.get((customer_id, str(segment["month"]))) or _customer_blank(segment))
            for segment in segments
        ]
        entries.append(
            {
                **customer_entry_head(customer),
                "months": months,
                **month_sums(months, CUSTOMER_SUM_KEYS),
                # Distinct rentals billed in the window, not the sum
                # of the monthly counts.
                "rental_count": rental_counts.get(customer_id, 0),
                **kind_fields(
                    kind_totals.get(customer_id, dict.fromkeys(KINDS, 0)), KINDS, "cents"
                ),
            }
        )

    fleet_months: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        fleet = _customer_blank(segment)
        for entry in entries:
            month = entry["months"][index]
            for key in CUSTOMER_SUM_KEYS:
                fleet[key] += int(month[key])
        fleet["active_customer_count"] = sum(
            1 for entry in entries if entry["months"][index]["charge_count"]
        )
        fleet_months.append(fleet)

    total_net = sum(int(entry["net_cents"]) for entry in entries)
    for entry in entries:
        cumulative = 0
        previous: int | None = None
        for index, month in enumerate(entry["months"]):
            net = int(month["net_cents"])
            cumulative += net
            month["cumulative_net_cents"] = cumulative
            month["change_cents"] = None if previous is None else net - previous
            month["change_percent"] = (
                None if previous is None else change_percent(net - previous, previous)
            )
            month["share_of_fleet_net_percent"] = percent(
                net, int(fleet_months[index]["net_cents"])
            )
            month["credit_rate_percent"] = percent(
                int(month["credits_cents"]), int(month["gross_revenue_cents"])
            )
            month["friction_share_percent"] = percent(int(month["friction_cents"]), net)
            previous = net
        entry.update(_customer_trend(entry["months"]))
        entry["net_share_percent"] = percent(int(entry["net_cents"]), total_net)
        entry["credit_rate_percent"] = percent(
            int(entry["credits_cents"]), int(entry["gross_revenue_cents"])
        )
        entry["friction_share_percent"] = percent(
            int(entry["friction_cents"]), int(entry["net_cents"])
        )

    cumulative = 0
    previous = None
    for fleet in fleet_months:
        net = int(fleet["net_cents"])
        cumulative += net
        fleet["cumulative_net_cents"] = cumulative
        fleet["change_cents"] = None if previous is None else net - previous
        fleet["change_percent"] = (
            None if previous is None else change_percent(net - previous, previous)
        )
        previous = net
    return entries, fleet_months


@trend_report("customer_code", "limit")
def customer_revenue_core_report(call: TrendCall) -> dict[str, Any]:
    """Monthly billed-revenue core per customer; read-only.

    Fractional, naive or offset-less instants, reversed/empty windows
    and windows over ten years are refused. ``customer_code`` lists
    only that customer (unknown is ``customer_not_found``) at its fleet
    rank; fleet months and totals always cover every customer.
    """
    store = call.store
    win = report_window(
        call.starts_at, call.ends_at, call.limit, call.customer_code, field="customer_code"
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win

    customers = store.fetch_all("SELECT id, code, name, blocked FROM customers ORDER BY code")
    require_known_code(
        customers, wanted, message=f"customer {wanted!r} does not exist", code="customer_not_found"
    )
    kind_totals: dict[int, dict[str, int]] = {}

    def record_kind(customer_id: int, kind: str, amount: int) -> None:
        kind_totals.setdefault(customer_id, dict.fromkeys(KINDS, 0))[kind] += amount

    data = customer_scope(
        store,
        CohortWindow(start_text, end_text, segments),
        None,
        None,
        _customer_cells,
        record_kind=record_kind,
    )
    monthly: dict[tuple[int, str], dict[str, Any]] = data["monthly"]
    # Asset incidence is the scope's bookkeeping, not a
    # profitability field; the report has never carried it.
    for cell in monthly.values():
        cell.pop("asset_count", None)
    rental_counts = {
        customer_id: len(rentals) for customer_id, rentals in data["customer_rentals"].items()
    }
    entries, fleet_months = _customer_entries_and_fleet(
        customers, segments, monthly, rental_counts, kind_totals
    )

    ranked = rank_entries(
        entries,
        lambda entry: (
            -int(entry["net_cents"]),
            -int(entry["gross_revenue_cents"]),
            str(entry["customer_code"]),
        ),
    )
    totals = {
        "customer_count": len(entries),
        "active_customer_count": sum(1 for entry in entries if entry["charge_count"]),
        "month_count": len(segments),
        **month_sums(entries, (*CUSTOMER_SUM_KEYS, *(f"{kind}_cents" for kind in KINDS))),
        "direction_counts": direction_counts(entries, DIRECTIONS),
    }

    return scoped_trend_report(ranked, "customer", win, fleet_months, totals)
