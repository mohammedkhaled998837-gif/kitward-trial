"""Customer profitability trend entries: per-customer months and fleet.

Entry assembly for
:func:`kitward.customer_profitability_trend.profitability_trend_report`:
one zero-filled monthly entry per registered customer from the cohort
aggregates, fleet months summed across everyone, and the cumulative /
change / share decoration with the trend fit spread in.
"""

from __future__ import annotations

from typing import Any

from kitward.customer_profitability_trend_cohort import KINDS as _KINDS
from kitward.customer_profitability_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.customer_profitability_trend_cohort import blank_month as _blank_month
from kitward.customer_profitability_trend_reading import change_percent as _change_percent
from kitward.customer_profitability_trend_reading import percent as _percent
from kitward.customer_profitability_trend_reading import trend as _trend
from kitward.scoped_trend_support import customer_entry_head as _customer_entry_head
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import month_sums as _month_sums

__all__ = ["entries_and_fleet"]


def entries_and_fleet(
    customers: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    monthly: dict[tuple[int, str], dict[str, Any]],
    rental_counts: dict[int, int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Decorated customer entries and fleet months, unranked."""
    entries: list[dict[str, Any]] = []
    for customer in customers:
        customer_id = int(customer["id"])
        months: list[dict[str, Any]] = []
        kind_totals = {kind: 0 for kind in _KINDS}
        for segment in segments:
            month = _blank_month(segment)
            row = monthly.get((customer_id, str(segment["month"])))
            if row is not None:
                for kind in _KINDS:
                    kind_totals[kind] += int(row[f"{kind}_cents"])
                month.update(
                    {
                        "gross_revenue_cents": int(row["gross_revenue_cents"]),
                        "credits_cents": int(row["credits_cents"]),
                        "net_cents": int(row["net_cents"]),
                        "core_cents": int(row["rental_cents"]) + int(row["delivery_cents"]),
                        "friction_cents": (
                            int(row["late_cents"])
                            + int(row["damage_cents"])
                            + int(row["cleaning_cents"])
                        ),
                        "other_cents": int(row["other_cents"]),
                        "charge_count": int(row["charge_count"]),
                        "rental_count": int(row["rental_count"]),
                    }
                )
            months.append(month)
        entries.append(
            {
                **_customer_entry_head(customer),
                "months": months,
                **_month_sums(months, _SUM_KEYS),
                # Distinct rentals billed in the window, not the sum
                # of the monthly counts (see _aggregates).
                "rental_count": rental_counts.get(customer_id, 0),
                **_kind_fields(kind_totals, _KINDS, "cents"),
            }
        )

    fleet_months: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        fleet = _blank_month(segment)
        for entry in entries:
            month = entry["months"][index]
            for key in _SUM_KEYS:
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
                None if previous is None else _change_percent(net - previous, previous)
            )
            month["share_of_fleet_net_percent"] = _percent(
                net, int(fleet_months[index]["net_cents"])
            )
            month["credit_rate_percent"] = _percent(
                int(month["credits_cents"]), int(month["gross_revenue_cents"])
            )
            month["friction_share_percent"] = _percent(int(month["friction_cents"]), net)
            previous = net
        entry.update(_trend(entry["months"]))
        entry["net_share_percent"] = _percent(int(entry["net_cents"]), total_net)
        entry["credit_rate_percent"] = _percent(
            int(entry["credits_cents"]), int(entry["gross_revenue_cents"])
        )
        entry["friction_share_percent"] = _percent(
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
            None if previous is None else _change_percent(net - previous, previous)
        )
        previous = net
    return entries, fleet_months
