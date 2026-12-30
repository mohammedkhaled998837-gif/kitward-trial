"""Cash conversion cycle: how long cash stays tied up before it returns.

Read-only over the half-open window ``[starts_at, ends_at)``. The
classic cycle -- days sales outstanding plus days inventory held
less days payables outstanding -- is adapted to a rental ledger,
where the "inventory" is the rentable fleet itself:

* ``receivables_days`` (DSO) is average receivables over net billed
  revenue in the window, scaled to window days. Receivables are
  positive customer balances (charges less settlements, exactly as
  the customer balance defines them; deposit custody is never
  settlement) at the opening (movements before ``starts_at``) and
  closing (before ``ends_at``), averaged. Customer credit is shown
  beside receivables, never netted into the average.
* ``fleet_days`` is average rentable fleet replacement value over
  the same net billed revenue, scaled to window days: how many
  days of billing the fleet capital represents. Rentable means
  currently ``available`` or ``maintenance`` and registered before
  the instant; the register keeps no status history, so an asset
  retired mid-window is excluded at both ends -- stated, not
  guessed around. Retired and lost assets are counted beside.
* ``supplier_days`` (DPO analogue) is average unreceived purchase
  commitment over the value ordered in the window, scaled to
  window days. No vendor payments are recorded, so received value
  cannot be shown as paid or unpaid; the unreceived remainder of
  placed orders is the supplier funding the ledger can prove.
  Draft/cancelled orders are memo counts and a committed order
  with no ``ordered_at`` is counted undated, never guessed into a
  window. Received quantities are current and cannot be rewound,
  so a later receipt still lowers the closing commitment.

``cash_conversion_days`` is receivables plus fleet less supplier
days, present only when every leg is measurable: a leg is ``None``
when its flow denominator is not positive (no net billing, or
nothing ordered), because dividing by zero or negative flow would
invent a figure. Bands judge the exact fraction, not the rounded
presentation: ``efficient`` at most 180 days, ``moderate`` at most
365, ``slow`` at most 730, ``strained`` beyond, ``unrated`` when
the cycle itself is ``None``. The thresholds are wide because the
fleet leg dominates a rental cycle: replacement capital is
recovered over years of billing, not weeks.

The identity closing net receivables equals opening net
receivables plus billed net less cash collected less write-offs
holds to the cent, where cash collected is settlement payments
less ordinary refunds in the window and deposit movements are
custody, excluded throughout. Per-customer rows rank the average
receivables contribution so the customers tying up the cash are
named; ``limit`` caps that list only. Monthly billed, collected
and write-off figures are zero-filled and sum to the window
totals. Money is exact integer cents; averages may carry a half
cent and days are exact fractions shown two decimals half-up.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.cash_conversion_data import DAY_SECONDS as _DAY_SECONDS
from kitward.cash_conversion_data import UTC, Instant
from kitward.cash_conversion_data import checked_limit as _checked_limit
from kitward.cash_conversion_data import customer_figures as _customer_figures
from kitward.cash_conversion_data import days as _days
from kitward.cash_conversion_data import fleet_stock as _fleet_stock
from kitward.cash_conversion_data import moment as _moment
from kitward.cash_conversion_data import monthly_flows as _monthly_flows
from kitward.cash_conversion_data import percent as _percent
from kitward.cash_conversion_data import supplier_figures as _supplier_figures
from kitward.cash_conversion_data import two_decimals as _two_decimals
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.trend_support import MAX_WINDOW_DAYS as _MAX_WINDOW_DAYS
from kitward.validation import require_code

__all__ = [
    "UTC",
    "Instant",
    "cash_conversion_report",
    "cash_conversion_rows",
    "customer_cash_conversion",
]


def cash_conversion_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Cash conversion cycle over ``[starts_at, ends_at)``. Read-only.

    ``limit`` caps the ranked per-customer list only; every total
    and leg covers the whole ledger.
    """
    start = _moment(starts_at, field="starts_at")
    end = _moment(ends_at, field="ends_at")
    require_window(start, end)
    window_days = Fraction(int((end - start).total_seconds()), _DAY_SECONDS)
    if window_days > _MAX_WINDOW_DAYS:
        raise ValidationError(f"window spans more than {_MAX_WINDOW_DAYS} days", code="bad_window")
    checked_limit = _checked_limit(limit)

    figures = _customer_figures(store, start, end)
    codes = {
        int(row["id"]): str(row["code"])
        for row in store.fetch_all("SELECT id, code FROM customers")
    }

    def stock(field: str, *, positive: bool) -> int:
        return sum(
            max(item[field], 0) if positive else max(-item[field], 0) for item in figures.values()
        )

    opening_receivables = stock("opening_balance_cents", positive=True)
    closing_receivables = stock("closing_balance_cents", positive=True)
    opening_credit = stock("opening_balance_cents", positive=False)
    closing_credit = stock("closing_balance_cents", positive=False)
    average_receivables = Fraction(opening_receivables + closing_receivables, 2)
    billed_gross = sum(item["billed_gross_cents"] for item in figures.values())
    billed_credits = sum(item["billed_credits_cents"] for item in figures.values())
    billed_net = billed_gross - billed_credits
    collected = sum(item["collected_cents"] for item in figures.values())
    writeoffs = sum(item["writeoff_cents"] for item in figures.values())

    opening_fleet, opening_rentable, opening_excluded = _fleet_stock(store, start)
    closing_fleet, closing_rentable, closing_excluded = _fleet_stock(store, end)
    average_fleet = Fraction(opening_fleet + closing_fleet, 2)

    supplier = _supplier_figures(store, start, end)
    average_commitment = Fraction(
        supplier["opening_commitment_cents"] + supplier["closing_commitment_cents"], 2
    )

    receivables_days = _days(average_receivables, billed_net, window_days)
    fleet_days = _days(average_fleet, billed_net, window_days)
    supplier_days = _days(average_commitment, supplier["ordered_cents"], window_days)
    if receivables_days is None or fleet_days is None or supplier_days is None:
        cycle: Fraction | None = None
    else:
        cycle = receivables_days + fleet_days - supplier_days
    if cycle is None:
        band = "unrated"
    elif cycle <= 180:
        band = "efficient"
    elif cycle <= 365:
        band = "moderate"
    elif cycle <= 730:
        band = "slow"
    else:
        band = "strained"

    flags: list[str] = []
    if billed_net == 0:
        flags.append("no_billing")
    elif billed_net < 0:
        flags.append("negative_billing")
    if supplier["ordered_cents"] <= 0:
        flags.append("no_supplier_orders")
    if closing_receivables > opening_receivables:
        flags.append("receivables_growing")
    if closing_fleet > opening_fleet:
        flags.append("fleet_growing")
    if receivables_days is not None and receivables_days > 60:
        flags.append("slow_collection")
    if cycle is not None and cycle < 0:
        flags.append("supplier_funded")

    customers: list[dict[str, Any]] = []
    for customer_id, item in figures.items():
        average = Fraction(
            max(item["opening_balance_cents"], 0) + max(item["closing_balance_cents"], 0), 2
        )
        customer_billed = item["billed_gross_cents"] - item["billed_credits_cents"]
        if average == 0 and customer_billed == 0 and item["collected_cents"] == 0:
            continue
        customers.append(
            {
                "customer_code": codes.get(customer_id, ""),
                "opening_balance_cents": item["opening_balance_cents"],
                "closing_balance_cents": item["closing_balance_cents"],
                "average_receivables_cents": _two_decimals(average),
                "share_of_average_receivables_percent": _percent(average, average_receivables),
                "billed_net_cents": customer_billed,
                "collected_cents": item["collected_cents"],
                "writeoff_cents": item["writeoff_cents"],
                "_average": average,
            }
        )
    customers.sort(key=lambda row: (-row["_average"], row["customer_code"]))
    for rank, row in enumerate(customers, start=1):
        row["rank"] = rank
        del row["_average"]
    customer_count = len(customers)
    if checked_limit is not None:
        customers = customers[:checked_limit]

    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "window_days": _two_decimals(window_days),
        "band": band,
        "flags": flags,
        "receivables_days": (
            _two_decimals(receivables_days) if receivables_days is not None else None
        ),
        "fleet_days": _two_decimals(fleet_days) if fleet_days is not None else None,
        "supplier_days": (_two_decimals(supplier_days) if supplier_days is not None else None),
        "cash_conversion_days": _two_decimals(cycle) if cycle is not None else None,
        "totals": {
            "opening_receivables_cents": opening_receivables,
            "closing_receivables_cents": closing_receivables,
            "average_receivables_cents": _two_decimals(average_receivables),
            "opening_customer_credit_cents": opening_credit,
            "closing_customer_credit_cents": closing_credit,
            "opening_net_receivables_cents": opening_receivables - opening_credit,
            "closing_net_receivables_cents": closing_receivables - closing_credit,
            "billed_gross_cents": billed_gross,
            "billed_credits_cents": billed_credits,
            "billed_net_cents": billed_net,
            "collected_cents": collected,
            "writeoff_cents": writeoffs,
            "opening_fleet_cents": opening_fleet,
            "closing_fleet_cents": closing_fleet,
            "average_fleet_cents": _two_decimals(average_fleet),
            "opening_rentable_assets": opening_rentable,
            "closing_rentable_assets": closing_rentable,
            "opening_excluded_assets": opening_excluded,
            "closing_excluded_assets": closing_excluded,
            **supplier,
            "average_commitment_cents": _two_decimals(average_commitment),
            "customer_count": customer_count,
        },
        "customers": customers,
        "by_month": _monthly_flows(store, start, end),
    }


def customer_cash_conversion(
    store: Store, customer_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One customer's conversion row, keeping its fleet rank.

    An unknown code is ``customer_not_found``; a registered but
    quiet customer answers a zero row with ``rank`` ``None``.
    """
    code = require_code(customer_code, field="customer_code")
    row = store.fetch_one("SELECT id FROM customers WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"customer {code} not found", code="customer_not_found")
    report = cash_conversion_report(store, starts_at, ends_at)
    entries: list[dict[str, Any]] = report["customers"]
    for entry in entries:
        if entry["customer_code"] == code:
            return entry
    return {
        "customer_code": code,
        "opening_balance_cents": 0,
        "closing_balance_cents": 0,
        "average_receivables_cents": 0.0,
        "share_of_average_receivables_percent": None,
        "billed_net_cents": 0,
        "collected_cents": 0,
        "writeoff_cents": 0,
        "rank": None,
    }


def cash_conversion_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten per-customer rows for CSV/table rendering.

    A mapping that is not a cash conversion report is refused with
    ``bad_report`` rather than rendered as nonsense rows.
    """
    customers = report.get("customers") if isinstance(report, Mapping) else None
    if not isinstance(customers, list) or not all(
        isinstance(entry, Mapping) and "customer_code" in entry for entry in customers
    ):
        raise ValidationError("not a cash conversion report", code="bad_report")
    return [dict(entry) for entry in customers]
