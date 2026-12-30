"""Scoring components for the asset health index.

Each component returns an exact rational score, a detail mapping
merged into the asset entry, and reason names. Presentation rounds
half-up to two decimals and never feeds a band or ranking decision.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import score_band
from kitward.asset_report_support import two_decimals as present
from kitward.timeparse import parse_instant

DAY_SECONDS = 86_400
YEAR_SECONDS = 365 * DAY_SECONDS


def band(score: Fraction) -> str:
    return score_band(score, ("healthy", "watch", "at_risk", "critical"))


def inspection_component(
    inspections: list[dict[str, Any]], moment: datetime, window_seconds: int
) -> tuple[Fraction, dict[str, Any], list[str]]:
    seen = [row for row in inspections if parse_instant(str(row["created_at"])) <= moment]
    latest = seen[-1] if seen else None
    reasons: list[str] = []
    age_seconds: int | None = None
    if latest is None:
        score = Fraction(0)
        reasons.append("no_inspection")
    else:
        age_seconds = int((moment - parse_instant(str(latest["created_at"]))).total_seconds())
        if latest["result"] == "fail":
            score = Fraction(0)
            reasons.append("latest_inspection_failed")
        elif age_seconds * 2 <= window_seconds:
            score = Fraction(25)
        elif age_seconds <= window_seconds:
            score = Fraction(15)
            reasons.append("stale_inspection")
        else:
            score = Fraction(5)
            reasons.append("stale_inspection")
    age_days = present(Fraction(age_seconds, DAY_SECONDS)) if age_seconds is not None else None
    detail = {
        "inspection_count": len(seen),
        "latest_inspection_age_days": age_days,
        "latest_inspection_result": latest["result"] if latest else None,
        "latest_inspection_at": latest["created_at"] if latest else None,
    }
    return score, detail, reasons


def damage_component(
    asset: dict[str, Any],
    inspections: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    moment: datetime,
    window_days: int,
) -> tuple[Fraction, dict[str, Any], list[str]]:
    start = moment - timedelta(days=window_days)

    def in_window(stamp: str) -> bool:
        return start < parse_instant(stamp) <= moment

    inspection_damage = sum(
        int(row["damage_cents"]) for row in inspections if in_window(str(row["created_at"]))
    )
    claim_damage = sum(
        int(row["assessed_cents"] if row["assessed_cents"] is not None else row["claimed_cents"])
        for row in claims
        if row["status"] != "rejected" and in_window(str(row["created_at"]))
    )
    damage_cents = max(inspection_damage, claim_damage)
    replacement_cents = int(asset["replacement_cents"])
    ratio: Fraction | None = None
    if replacement_cents > 0:
        ratio = Fraction(damage_cents, replacement_cents)
        score = Fraction(20) * max(Fraction(0), 1 - 2 * ratio)
    else:
        score = Fraction(0) if damage_cents > 0 else Fraction(20)
    detail = {
        "inspection_damage_cents": inspection_damage,
        "claim_damage_cents": claim_damage,
        "damage_cents": damage_cents,
        "replacement_cents": replacement_cents,
        "damage_ratio_percent": present(ratio * 100) if ratio is not None else None,
    }
    return score, detail, ["damage_in_window"] if damage_cents > 0 else []


def service_component(
    asset: dict[str, Any], plans: list[dict[str, Any]], moment: datetime
) -> tuple[Fraction, dict[str, Any], list[str]]:
    ratios: list[Fraction] = []
    interval = asset["service_interval_hours"]
    if interval is not None:
        since = int(asset["meter_hours"]) - int(asset["last_service_meter"])
        ratios.append(Fraction(since, int(interval)))
    known_plans = 0
    for plan in plans:
        if parse_instant(str(plan["created_at"])) > moment:
            continue
        known_plans += 1
        elapsed = int((moment - parse_instant(str(plan["last_done_at"]))).total_seconds())
        ratios.append(Fraction(elapsed, int(plan["interval_days"]) * DAY_SECONDS))
        if plan["interval_meter"] is not None:
            since = int(asset["meter_hours"]) - int(plan["last_meter"])
            ratios.append(Fraction(since, int(plan["interval_meter"])))
    reasons: list[str] = []
    if not ratios:
        score = Fraction(10)
        worst: Fraction | None = None
        reasons.append("no_service_signal")
    else:
        worst = max(ratios)
        score = Fraction(20) * max(Fraction(0), 1 - max(worst, Fraction(0)) / 2)
        if worst >= 1:
            reasons.append("service_due")
        elif worst >= Fraction(4, 5):
            reasons.append("service_near_due")
    detail = {
        "service_signal_count": len(ratios),
        "active_service_plans": known_plans,
        "worst_service_ratio_percent": present(worst * 100) if worst is not None else None,
        "service_due": worst is not None and worst >= 1,
    }
    return score, detail, reasons


def backlog_component(
    orders: list[dict[str, Any]], moment: datetime
) -> tuple[Fraction, dict[str, Any], list[str]]:
    overdue = active = upcoming = 0
    oldest_overdue_seconds = 0
    for order in orders:
        if parse_instant(str(order["created_at"])) > moment:
            continue
        starts = parse_instant(str(order["starts_at"]))
        ends = parse_instant(str(order["ends_at"]))
        if order["status"] == "scheduled" and starts > moment:
            upcoming += 1
        elif order["status"] == "in_progress" and ends > moment:
            active += 1
        else:
            overdue += 1
            since = starts if order["status"] == "scheduled" else ends
            oldest_overdue_seconds = max(
                oldest_overdue_seconds, int((moment - since).total_seconds())
            )
    score = Fraction(max(0, 20 - (10 * overdue + 5 * active + 2 * upcoming)))
    reasons = [
        name
        for count, name in (
            (overdue, "maintenance_overdue"),
            (active, "maintenance_in_progress"),
            (upcoming, "maintenance_scheduled"),
        )
        if count
    ]
    detail = {
        "open_maintenance_orders": overdue + active + upcoming,
        "overdue_maintenance_orders": overdue,
        "in_progress_maintenance_orders": active,
        "upcoming_maintenance_orders": upcoming,
        "oldest_overdue_seconds": oldest_overdue_seconds,
    }
    return score, detail, reasons


def age_component(
    asset: dict[str, Any], moment: datetime, life_seconds: int
) -> tuple[Fraction, dict[str, Any], list[str]]:
    in_service = parse_instant(str(asset["created_at"]), field="created_at")
    age_seconds = int((moment - in_service).total_seconds())
    score = Fraction(15) * max(Fraction(0), Fraction(life_seconds - age_seconds, life_seconds))
    reasons: list[str] = []
    if age_seconds > life_seconds:
        reasons.append("past_life")
    elif age_seconds * 5 >= life_seconds * 4:
        reasons.append("near_end_of_life")
    detail = {
        "age_seconds": age_seconds,
        "past_life": age_seconds > life_seconds,
        "age_years": present(Fraction(age_seconds, YEAR_SECONDS)),
    }
    return score, detail, reasons
