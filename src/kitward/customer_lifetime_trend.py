"""Customer lifetime value trend: how cumulative value builds over time.

Where :mod:`kitward.customer_lifetime` judges lifetime value at one
instant, this follows the cumulative figure across a half-open
window: opening lifetime value (net charges before the window on
rentals checked out before it ends), one increment per UTC month,
opening plus increments equals closing to the cent. Silent months
are real zeros. Cumulative cash (payments less ordinary refunds),
write-offs and the balance identity travel beside value at every
month end; deposit payments less deposit refunds are custody, never
value. Each month carries share of fleet cumulative value and rank.
Direction fits a least-squares line to increments: beyond five
percent of mean absolute increment monthly is improving/declining,
inside it stable, under two active months insufficient_data. Partly
covered months are ``complete: False``. Customers registered at or
after ``ends_at`` are excluded and counted; ``limit`` caps the ranked
list only. Read-only.
"""

from __future__ import annotations

from typing import Any

from kitward.customer_lifetime_trend_cohort import FIELDS as _FIELDS
from kitward.customer_lifetime_trend_cohort import events as _events
from kitward.customer_lifetime_trend_cohort import field as _field
from kitward.customer_lifetime_trend_cohort import snapshot as _snapshot
from kitward.customer_lifetime_trend_support import Instant
from kitward.customer_lifetime_trend_support import change_percent as _change_percent
from kitward.customer_lifetime_trend_support import moment as _moment
from kitward.customer_lifetime_trend_support import percent as _percent
from kitward.customer_lifetime_trend_support import trend as _trend
from kitward.scoped_trend_support import customer_entry_head as _customer_entry_head
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

__all__ = [
    "Instant",
    "customer_lifetime_trend",
    "lifetime_trend_report",
    "lifetime_trend_rows",
]

_DIRECTIONS = ("improving", "stable", "declining", "insufficient_data")
_SNAPSHOT_KEYS = (
    "historical_value_cents",
    "cash_collected_cents",
    "balance_cents",
    "deposit_cash_custody_cents",
)


def lifetime_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Cumulative lifetime value trend per customer; read-only.

    Fractional, naive or offset-less instants, reversed/empty windows
    and windows over ten years are refused. ``customer_code`` lists
    only that customer (unknown, or registered at or after
    ``ends_at``, is ``customer_not_found``) at its fleet rank; fleet
    months and totals always cover every customer registered before
    ``ends_at``.
    """
    win = _report_window(
        starts_at, ends_at, limit, customer_code, field="customer_code", moment_fn=_moment
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    customers = store.fetch_all(
        "SELECT id, code, name, blocked, created_at FROM customers "
        "WHERE created_at < ? ORDER BY code",
        (end_text,),
    )
    _require_known_code(
        customers, wanted, message=f"customer {wanted!r} does not exist", code="customer_not_found"
    )
    excluded_row = store.fetch_one(
        "SELECT COUNT(*) AS excluded FROM customers WHERE created_at >= ?", (end_text,)
    )
    events = _events(store, start_text, end_text)

    entries: list[dict[str, Any]] = []
    for customer in customers:
        customer_id = int(customer["id"])
        registered_at = str(customer["created_at"])
        cumulative = {name: _field(events.get((customer_id, "opening")), name) for name in _FIELDS}
        first_checkout: str | None = None
        for bucket in ["opening", *(str(segment["month"]) for segment in segments)]:
            row = events.get((customer_id, bucket))
            if row is not None and row["first_checkout_at"] is not None:
                candidate = str(row["first_checkout_at"])
                if first_checkout is None or candidate < first_checkout:
                    first_checkout = candidate
        opening = _snapshot(cumulative)
        months: list[dict[str, Any]] = []
        for segment in segments:
            month_name = str(segment["month"])
            increment = {
                name: _field(events.get((customer_id, month_name)), name) for name in _FIELDS
            }
            for name, value in increment.items():
                cumulative[name] += value
            closing = _snapshot(cumulative)
            month: dict[str, Any] = {
                "month": month_name,
                "complete": segment["complete"],
                "registered": registered_at < str(segment["ends_at"]),
                "active": bool(increment["charge_count"] or increment["checkout_count"]),
                "new_rented_customer": bool(
                    first_checkout is not None
                    and str(segment["starts_at"]) <= first_checkout < str(segment["ends_at"])
                ),
                "increment_net_cents": increment["net_cents"],
                "charge_count": increment["charge_count"],
                "checkout_count": increment["checkout_count"],
                "increment_cash_cents": (
                    increment["payments_cents"] - increment["ordinary_refunds_cents"]
                ),
            }
            month.update({f"cumulative_{key}": value for key, value in closing.items()})
            months.append(month)
        entries.append(
            {
                **_customer_entry_head(customer),
                "registered_at": registered_at,
                "first_checkout_at": first_checkout,
                "opening": opening,
                "closing": _snapshot(cumulative),
                "months": months,
            }
        )

    # Fleet months and per-month share/rank need every customer's
    # cumulative line, so they are filled in after the build.
    fleet_months: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        month_rows = [entry["months"][index] for entry in entries]
        cumulative_values = [int(row["cumulative_historical_value_cents"]) for row in month_rows]
        fleet_total = sum(cumulative_values)
        fleet: dict[str, Any] = {
            "month": segment["month"],
            "complete": segment["complete"],
            "increment_net_cents": sum(int(row["increment_net_cents"]) for row in month_rows),
            "rented_customer_count": sum(
                1 for row in month_rows if int(row["cumulative_rental_count"]) > 0
            ),
            "active_customer_count": sum(1 for row in month_rows if row["active"]),
            "new_rented_customer_count": sum(1 for row in month_rows if row["new_rented_customer"]),
        }
        fleet.update(_month_sums(month_rows, (f"cumulative_{key}" for key in _SNAPSHOT_KEYS)))
        fleet_months.append(fleet)
        month_ranked = sorted(
            (entry for entry in entries if entry["months"][index]["registered"]),
            key=lambda entry: (
                -int(entry["months"][index]["cumulative_historical_value_cents"]),
                -int(entry["months"][index]["cumulative_gross_cents"]),
                str(entry["customer_code"]),
            ),
        )
        for position, entry in enumerate(month_ranked, start=1):
            entry["months"][index]["cumulative_rank"] = position
        for entry in entries:
            month = entry["months"][index]
            month.setdefault("cumulative_rank", None)
            month["share_of_fleet_cumulative_percent"] = _percent(
                int(month["cumulative_historical_value_cents"]), fleet_total
            )

    def snapshot_total(snapshot: str, key: str) -> int:
        return sum(int(entry[snapshot][key]) for entry in entries)

    opening_total = snapshot_total("opening", "historical_value_cents")
    closing_total = snapshot_total("closing", "historical_value_cents")
    ranked = _rank_entries(
        entries,
        lambda entry: (
            -int(entry["closing"]["historical_value_cents"]),
            -int(entry["closing"]["gross_cents"]),
            str(entry["customer_code"]),
        ),
    )
    for entry in ranked:
        change = int(entry["closing"]["historical_value_cents"]) - int(
            entry["opening"]["historical_value_cents"]
        )
        entry["change_cents"] = change
        entry["growth_percent"] = _change_percent(
            change, int(entry["opening"]["historical_value_cents"])
        )
        entry["closing_share_percent"] = _percent(
            int(entry["closing"]["historical_value_cents"]), closing_total
        )
        entry.update(_trend(entry["months"]))

    direction_counts = _direction_counts(entries, _DIRECTIONS)
    totals: dict[str, Any] = {
        "customer_count": len(entries),
        "excluded_future_customer_count": int(excluded_row["excluded"]) if excluded_row else 0,
        "rented_customer_count": sum(
            1 for entry in entries if int(entry["closing"]["rental_count"]) > 0
        ),
        "active_customer_count": sum(1 for entry in entries if entry["active_month_count"]),
        "new_rented_customer_count": sum(
            1
            for entry in entries
            if entry["first_checkout_at"] is not None
            and start_text <= str(entry["first_checkout_at"]) < end_text
        ),
        "month_count": len(segments),
        "opening_historical_value_cents": opening_total,
        "closing_historical_value_cents": closing_total,
        "change_cents": closing_total - opening_total,
        "growth_percent": _change_percent(closing_total - opening_total, opening_total),
        "closing_rental_count": snapshot_total("closing", "rental_count"),
        "direction_counts": direction_counts,
    }
    for snapshot in ("opening", "closing"):
        for key in ("cash_collected_cents", "balance_cents", "deposit_cash_custody_cents"):
            totals[f"{snapshot}_{key}"] = snapshot_total(snapshot, key)

    return _trend_report(ranked, "customer", win, fleet_months, totals)


lifetime_trend_rows = _scoped_rows_fn(
    "customer",
    "report did not come from lifetime_trend_report",
    entry_fields=("customer_code", "rank", "direction"),
    required_entry_keys=("customer_code",),
    required_period_keys=("month", "cumulative_historical_value_cents"),
)


customer_lifetime_trend = _scoped_single_fn(lifetime_trend_report, "customer", "customer_code")
