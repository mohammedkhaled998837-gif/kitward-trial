"""Per-asset replacement scoring: age, upkeep cost and downtime.

The exact arithmetic behind ``asset_replacement``: each asset's
three measured inputs become capped 0-to-100 scores, weighted age
40, maintenance cost 35, downtime 25 into the replacement score.
Percentages and scores are exact rationals rounded half-up to two
decimals only for presentation; candidate and band decisions use
the exact score.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import rounded_places as percent

SECONDS_PER_DAY = 86_400
WORKING_STATUSES = ("available", "maintenance")


def downtime_seconds(orders: list[dict[str, Any]], in_service: datetime, moment: datetime) -> int:
    """Merged workshop seconds inside the asset's life up to ``moment``."""
    blocks: list[tuple[datetime, datetime]] = []
    for order in orders:
        if order["status"] not in ("done", "in_progress"):
            continue
        starts = max(parse_instant(str(order["starts_at"])), in_service)
        ends = min(parse_instant(str(order["ends_at"])), moment)
        if ends > starts:
            blocks.append((starts, ends))
    blocks.sort()
    total = 0
    current_start: datetime | None = None
    current_end: datetime | None = None
    for starts, ends in blocks:
        if current_start is None or current_end is None or starts > current_end:
            if current_start is not None and current_end is not None:
                total += int((current_end - current_start).total_seconds())
            current_start, current_end = starts, ends
        else:
            current_end = max(current_end, ends)
    if current_start is not None and current_end is not None:
        total += int((current_end - current_start).total_seconds())
    return total


def asset_entry(
    row: dict[str, Any],
    orders: list[dict[str, Any]],
    moment: datetime,
    life_years: int,
    min_score: int,
) -> tuple[dict[str, Any], Fraction]:
    in_service = parse_instant(str(row["created_at"]), field="created_at")
    age_seconds = int((moment - in_service).total_seconds())
    life_seconds = life_years * 365 * SECONDS_PER_DAY
    age_score = min(Fraction(100), Fraction(age_seconds * 100, life_seconds))

    replacement_cents = int(row["replacement_cents"])
    done_orders = [
        order
        for order in orders
        if order["status"] == "done" and parse_instant(str(order["starts_at"])) <= moment
    ]
    maintenance_cents = sum(int(order["cost_cents"]) for order in done_orders)
    cost_ratio: Fraction | None = None
    cost_score: Fraction
    if replacement_cents > 0:
        ratio = Fraction(maintenance_cents * 100, replacement_cents)
        cost_ratio = ratio
        cost_score = min(Fraction(100), ratio)
    else:
        cost_score = Fraction(100) if maintenance_cents > 0 else Fraction(0)

    downtime = downtime_seconds(orders, in_service, moment)
    downtime_percent = Fraction(downtime * 100, age_seconds) if age_seconds > 0 else Fraction(0)
    downtime_score = min(Fraction(100), downtime_percent * 5)

    score = (
        age_score * Fraction(40, 100)
        + cost_score * Fraction(35, 100)
        + downtime_score * Fraction(25, 100)
    )
    status = str(row["status"])
    candidate = status in WORKING_STATUSES and score >= min_score
    if score >= 80:
        band = "replace_now"
    elif score >= 60:
        band = "plan"
    else:
        band = "monitor"
    reasons = []
    if age_seconds >= life_seconds:
        reasons.append("age_at_or_past_life")
    if (cost_ratio is not None and cost_ratio >= 50) or (
        cost_ratio is None and maintenance_cents > 0
    ):
        reasons.append("maintenance_cost_high")
    if downtime_percent >= 10:
        reasons.append("downtime_high")
    if candidate:
        reasons.append("score_at_or_above_threshold")
    return {
        "asset_code": row["code"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "status": status,
        "in_service_at": format_instant(in_service),
        "age_days": age_seconds // SECONDS_PER_DAY,
        "age_seconds": age_seconds,
        "life_years": life_years,
        "age_score": percent(age_score),
        "replacement_cents": replacement_cents,
        "maintenance_orders": len(done_orders),
        "maintenance_cost_cents": maintenance_cents,
        "maintenance_cost_ratio_percent": (percent(cost_ratio) if cost_ratio is not None else None),
        "maintenance_cost_score": percent(cost_score),
        "downtime_seconds": downtime,
        "downtime_percent": percent(downtime_percent),
        "downtime_score": percent(downtime_score),
        "replacement_score": percent(score),
        "band": band,
        "candidate": candidate,
        "reasons": reasons,
    }, score
