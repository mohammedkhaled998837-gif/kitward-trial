"""Raw window figures and shared arithmetic for cash conversion.

The loading layer behind :mod:`kitward.cash_conversion`: per-customer
opening/closing balances and window flows, rentable fleet stock,
unreceived supplier commitment, and zero-filled monthly flows, plus
the exact-arithmetic and boundary checks the report assembly shares.
Read-only.
"""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import moment as moment
from kitward.trend_support import two_decimals as two_decimals

Instant = datetime | str

UTC = timezone.utc
DAY_SECONDS = 86400
MAX_MONTHS = 600
COMMITTED = ("placed", "partially_received", "received")


def percent(part: Fraction, total: Fraction) -> float | None:
    if total <= 0:
        return None
    return two_decimals(part * 100 / total)


def days(average_stock: Fraction, flow: int, window_days: Fraction) -> Fraction | None:
    if flow <= 0:
        return None
    return average_stock * window_days / flow


def months(start: datetime, end: datetime) -> list[tuple[str, datetime, datetime]]:
    """UTC calendar months intersecting ``[start, end)``, clipped."""
    result: list[tuple[str, datetime, datetime]] = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cursor < end:
        last = calendar.monthrange(cursor.year, cursor.month)[1]
        following = cursor + timedelta(days=last)
        result.append(
            (f"{cursor.year:04d}-{cursor.month:02d}", max(cursor, start), min(following, end))
        )
        if len(result) > MAX_MONTHS:
            raise ValidationError(f"window spans more than {MAX_MONTHS} months", code="bad_window")
        cursor = following
    return result


def customer_figures(store: Store, start: datetime, end: datetime) -> dict[int, dict[str, int]]:
    """Opening/closing balances and window flows per customer id."""
    figures: dict[int, dict[str, int]] = {}

    def entry(customer_id: int) -> dict[str, int]:
        return figures.setdefault(
            customer_id,
            {
                "opening_balance_cents": 0,
                "closing_balance_cents": 0,
                "billed_gross_cents": 0,
                "billed_credits_cents": 0,
                "collected_cents": 0,
                "writeoff_cents": 0,
            },
        )

    start_text, end_text = format_instant(start), format_instant(end)
    for row in store.fetch_all(
        "SELECT r.customer_id AS cid, "
        "SUM(CASE WHEN c.created_at < ? THEN c.amount_cents ELSE 0 END) AS opening, "
        "SUM(c.amount_cents) AS closing, "
        "SUM(CASE WHEN c.created_at >= ? AND c.amount_cents > 0 "
        "THEN c.amount_cents ELSE 0 END) AS gross, "
        "SUM(CASE WHEN c.created_at >= ? AND c.amount_cents < 0 "
        "THEN -c.amount_cents ELSE 0 END) AS credits "
        "FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "WHERE c.created_at < ? GROUP BY r.customer_id",
        (start_text, start_text, start_text, end_text),
    ):
        item = entry(int(row["cid"]))
        item["opening_balance_cents"] += int(row["opening"])
        item["closing_balance_cents"] += int(row["closing"])
        item["billed_gross_cents"] += int(row["gross"])
        item["billed_credits_cents"] += int(row["credits"])
    # Settlement movements only: deposit rows and deposit refunds
    # (the ledger marker, case-insensitive) are custody, excluded.
    for row in store.fetch_all(
        "SELECT customer_id AS cid, kind, amount_cents, note, created_at "
        "FROM payments WHERE created_at < ? AND kind != 'deposit'",
        (end_text,),
    ):
        kind = str(row["kind"])
        if kind == "refund" and str(row["note"]).lower().startswith("deposit refund"):
            continue
        amount = int(row["amount_cents"])
        effect = amount if kind == "refund" else -amount
        item = entry(int(row["cid"]))
        if str(row["created_at"]) < start_text:
            item["opening_balance_cents"] += effect
        elif kind == "writeoff":
            item["writeoff_cents"] += amount
        elif kind == "refund":
            item["collected_cents"] -= amount
        else:
            item["collected_cents"] += amount
        item["closing_balance_cents"] += effect
    return figures


def fleet_stock(store: Store, bound: datetime) -> tuple[int, int, int]:
    """Rentable replacement value, rentable count, excluded count."""
    row = store.fetch_one(
        "SELECT "
        "COALESCE(SUM(CASE WHEN status IN ('available', 'maintenance') "
        "THEN replacement_cents ELSE 0 END), 0) AS value_cents, "
        "SUM(CASE WHEN status IN ('available', 'maintenance') THEN 1 ELSE 0 END) "
        "AS rentable, "
        "SUM(CASE WHEN status IN ('retired', 'lost') THEN 1 ELSE 0 END) AS excluded "
        "FROM assets WHERE created_at < ?",
        (format_instant(bound),),
    )
    assert row is not None
    return int(row["value_cents"]), int(row["rentable"] or 0), int(row["excluded"] or 0)


def supplier_figures(store: Store, start: datetime, end: datetime) -> dict[str, int]:
    """Unreceived commitment stocks and ordered flow, exact cents."""
    placeholders = ", ".join("?" for _ in COMMITTED)
    row = store.fetch_one(
        "SELECT "  # noqa: S608 - placeholders only, values bound
        "COALESCE(SUM(CASE WHEN po.ordered_at < ? "
        "THEN (l.quantity - l.received_quantity) * l.unit_cost_cents ELSE 0 END), 0) "
        "AS opening_cents, "
        "COALESCE(SUM((l.quantity - l.received_quantity) * l.unit_cost_cents), 0) "
        "AS closing_cents, "
        "COALESCE(SUM(CASE WHEN po.ordered_at >= ? "
        "THEN l.quantity * l.unit_cost_cents ELSE 0 END), 0) AS ordered_cents, "
        "COALESCE(SUM(CASE WHEN po.ordered_at >= ? "
        "THEN l.received_quantity * l.unit_cost_cents ELSE 0 END), 0) AS received_cents "
        "FROM purchase_orders po JOIN purchase_order_lines l ON l.po_id = po.id "
        f"WHERE po.status IN ({placeholders}) "
        "AND po.ordered_at IS NOT NULL AND po.ordered_at < ?",
        (
            format_instant(start),
            format_instant(start),
            format_instant(start),
            *COMMITTED,
            format_instant(end),
        ),
    )
    assert row is not None
    counts = store.fetch_one(
        "SELECT "  # noqa: S608 - placeholders only, values bound
        f"SUM(CASE WHEN status IN ({placeholders}) AND ordered_at IS NULL "
        "THEN 1 ELSE 0 END) AS undated, "
        "SUM(CASE WHEN status = 'draft' THEN 1 ELSE 0 END) AS drafts, "
        "SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled "
        "FROM purchase_orders",
        COMMITTED,
    )
    assert counts is not None
    return {
        "opening_commitment_cents": int(row["opening_cents"]),
        "closing_commitment_cents": int(row["closing_cents"]),
        "ordered_cents": int(row["ordered_cents"]),
        "received_cents": int(row["received_cents"]),
        "undated_orders": int(counts["undated"] or 0),
        "draft_orders": int(counts["drafts"] or 0),
        "cancelled_orders": int(counts["cancelled"] or 0),
    }


def monthly_flows(store: Store, start: datetime, end: datetime) -> list[dict[str, Any]]:
    spans = months(start, end)
    billed = {label: 0 for label, _, _ in spans}
    collected = {label: 0 for label, _, _ in spans}
    writeoffs = {label: 0 for label, _, _ in spans}
    bounds = (format_instant(start), format_instant(end))
    for row in store.fetch_all(
        "SELECT substr(created_at, 1, 7) AS month, SUM(amount_cents) AS net "
        "FROM charges WHERE created_at >= ? AND created_at < ? GROUP BY month",
        bounds,
    ):
        billed[str(row["month"])] = int(row["net"])
    for row in store.fetch_all(
        "SELECT substr(created_at, 1, 7) AS month, kind, amount_cents, note "
        "FROM payments WHERE created_at >= ? AND created_at < ? AND kind != 'deposit'",
        bounds,
    ):
        kind = str(row["kind"])
        if kind == "refund" and str(row["note"]).lower().startswith("deposit refund"):
            continue
        label = str(row["month"])
        amount = int(row["amount_cents"])
        if kind == "writeoff":
            writeoffs[label] += amount
        elif kind == "refund":
            collected[label] -= amount
        else:
            collected[label] += amount
    return [
        {
            "month": label,
            "starts_at": format_instant(month_start),
            "ends_at": format_instant(month_end),
            "billed_net_cents": billed[label],
            "collected_cents": collected[label],
            "writeoff_cents": writeoffs[label],
        }
        for label, month_start, month_end in spans
    ]
