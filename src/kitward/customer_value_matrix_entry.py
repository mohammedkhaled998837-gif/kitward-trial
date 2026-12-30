"""Customer value matrix entry shaping: customer rows and cell totals."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.customer_value_matrix_support import (
    BANDS,
    CELLS,
    SECONDS_PER_DAY,
    TRENDS,
    percent,
    trend,
)
from kitward.customer_value_matrix_support import band as value_band
from kitward.timeparse import parse_instant
from kitward.trend_support import rounded as two_decimals


def customer_rows(history: list[dict[str, Any]], moment: datetime) -> list[dict[str, Any]]:
    rated_total = sum(
        int(row["value_cents"]) for row in history if int(row["completed_rentals"]) > 0
    )
    rows: list[dict[str, Any]] = []
    for row in history:
        completed = int(row["completed_rentals"])
        value = int(row["value_cents"])
        recent = int(row["recent_cents"])
        prior = int(row["prior_cents"])
        gross = int(row["gross_cents"])
        friction = int(row["friction_cents"])
        cash = int(row["cash_cents"])
        writeoffs = int(row["writeoff_cents"])
        base: dict[str, Any] = {
            "customer_code": str(row["customer_code"]),
            "name": str(row["name"]),
            "contact": str(row["contact"]),
            "blocked": bool(row["blocked"]),
            "completed_rentals": completed,
            "first_completed_checkout_at": row["first_completed_checkout_at"],
            "last_returned_at": row["last_returned_at"],
            "value_cents": value,
            "recent_cents": recent,
            "prior_cents": prior,
            "gross_cents": gross,
            "credits_cents": int(row["credits_cents"]),
            "friction_cents": friction,
            "friction_percent": percent(friction, gross),
            "cash_collected_cents": cash,
            "writeoff_cents": writeoffs,
            "balance_cents": value - cash - writeoffs,
        }
        if completed > 0:
            first = parse_instant(str(row["first_completed_checkout_at"]), field="checked_out_at")
            band = value_band(value, rated_total)
            column = trend(first, recent, prior, moment)
            base.update(
                {
                    "rated": True,
                    "value_band": band,
                    "trend": column,
                    "cell": CELLS[(band, column)],
                    "value_share_percent": percent(value, rated_total),
                    "growth_percent": (
                        two_decimals(Fraction((recent - prior) * 100, prior)) if prior > 0 else None
                    ),
                    "tenure_days": int((moment - first).total_seconds()) // SECONDS_PER_DAY,
                    "average_rental_cents": two_decimals(Fraction(value, completed)),
                }
            )
        else:
            base.update(
                {
                    "rated": False,
                    "value_band": None,
                    "trend": None,
                    "cell": None,
                    "value_share_percent": None,
                    "growth_percent": None,
                    "tenure_days": None,
                    "average_rental_cents": None,
                }
            )
        rows.append(base)
    # Rated customers by value, unrated last; code breaks every tie.
    rows.sort(
        key=lambda row: (
            not row["rated"],
            -int(row["value_cents"]),
            str(row["customer_code"]),
        )
    )
    rank = 0
    for row in rows:
        if row["rated"]:
            rank += 1
            row["rank"] = rank
        else:
            row["rank"] = None
    return rows


def cell_summary(rows: list[dict[str, Any]], rated_total: int) -> list[dict[str, Any]]:
    rated = [row for row in rows if row["rated"]]
    cells: list[dict[str, Any]] = []
    for band in BANDS:
        for column in TRENDS:
            members = [row for row in rated if row["value_band"] == band and row["trend"] == column]
            value = sum(int(row["value_cents"]) for row in members)
            cells.append(
                {
                    "value_band": band,
                    "trend": column,
                    "cell": CELLS[(band, column)],
                    "customer_count": len(members),
                    "customer_share_percent": percent(len(members), len(rated)),
                    "value_cents": value,
                    "value_share_percent": percent(value, rated_total),
                    "recent_cents": sum(int(row["recent_cents"]) for row in members),
                    "prior_cents": sum(int(row["prior_cents"]) for row in members),
                    "completed_rentals": sum(int(row["completed_rentals"]) for row in members),
                    "balance_cents": sum(int(row["balance_cents"]) for row in members),
                    "friction_cents": sum(int(row["friction_cents"]) for row in members),
                    "blocked_count": sum(1 for row in members if row["blocked"]),
                    "average_value_cents": (
                        two_decimals(Fraction(value, len(members))) if members else None
                    ),
                    "customer_codes": [str(row["customer_code"]) for row in members],
                }
            )
    return cells
