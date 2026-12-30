"""Plan judging for service compliance: states, history, summaries.

Each active plan is judged against its own clock (see
:mod:`kitward.service_compliance` for the report contract): the time
interval from ``last_done_at`` and, when set, the meter interval from
``last_meter``. History is judged from the gaps between successive
done services of the plan's kind. Pure shaping over loaded rows; the
report module owns validation, loading, and assembly.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from itertools import pairwise
from typing import Any

from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

DAY_SECONDS = 86_400
WORKING = ("available", "maintenance")
# Worst first; the rank drives plan and asset ordering.
STATES = ("overdue", "due_within_grace", "due_covered", "compliant", "not_applicable")
STATE_RANK = {state: rank for rank, state in enumerate(STATES)}


def history(orders: list[dict[str, Any]], interval_days: int, grace_seconds: int) -> dict[str, Any]:
    """On-time judgement over gaps between successive done services."""
    starts = [parse_instant(str(order["starts_at"])) for order in orders]
    allowed = interval_days * DAY_SECONDS + grace_seconds
    gaps = [int((later - earlier).total_seconds()) for earlier, later in pairwise(starts)]
    late = [gap - allowed for gap in gaps if gap > allowed]
    return {
        "done_order_count": len(orders),
        "gaps_assessed": len(gaps),
        "on_time_count": len(gaps) - len(late),
        "late_count": len(late),
        "on_time_percent": percent(len(gaps) - len(late), len(gaps)),
        "worst_lateness_seconds": max(late) if late else 0,
        "mean_gap_days": (
            None if not gaps else rounded(Fraction(sum(gaps), len(gaps) * DAY_SECONDS))
        ),
        "last_service_started_at": format_instant(starts[-1]) if starts else None,
    }


def plan_entry(
    plan: dict[str, Any],
    asset: dict[str, Any],
    moment: datetime,
    grace_seconds: int,
    open_order: dict[str, Any] | None,
    done_orders: list[dict[str, Any]],
) -> dict[str, Any]:
    try:
        due_at: datetime | None = parse_instant(str(plan["last_done_at"])) + timedelta(
            days=int(plan["interval_days"])
        )
    except OverflowError:
        # Due past the last representable instant: never due by time at
        # any representable as_of, though the meter may still be due.
        due_at = None
    meter_since = int(asset["meter_hours"]) - int(plan["last_meter"])
    interval_meter = plan["interval_meter"]
    reasons: list[str] = []
    overdue_seconds = 0
    if due_at is not None and due_at <= moment:
        reasons.append("time")
        overdue_seconds = int((moment - due_at).total_seconds())
    meter_overdue = 0
    if interval_meter is not None and meter_since >= int(interval_meter):
        reasons.append("meter")
        meter_overdue = meter_since - int(interval_meter)
    if asset["status"] not in WORKING:
        state = "not_applicable"
    elif not reasons:
        state = "compliant"
    elif open_order is not None:
        state = "due_covered"
    elif reasons == ["time"] and grace_seconds > 0 and overdue_seconds <= grace_seconds:
        state = "due_within_grace"
    else:
        state = "overdue"
    return {
        "plan_id": int(plan["id"]),
        "asset_code": asset["code"],
        "asset_name": asset["name"],
        "depot_code": asset["depot_code"],
        "category_code": asset["category_code"],
        "asset_status": asset["status"],
        "plan_name": plan["name"],
        "interval_days": int(plan["interval_days"]),
        "interval_meter": None if interval_meter is None else int(interval_meter),
        "last_done_at": plan["last_done_at"],
        "due_at": None if due_at is None else format_instant(due_at),
        "seconds_until_due": (None if due_at is None else int((due_at - moment).total_seconds())),
        "overdue_seconds": overdue_seconds,
        "overdue_days": rounded(Fraction(overdue_seconds, DAY_SECONDS)),
        "meter_hours": int(asset["meter_hours"]),
        "last_meter": int(plan["last_meter"]),
        "meter_since": meter_since,
        "meter_overdue_hours": meter_overdue,
        "reasons": reasons,
        "state": state,
        "covered": open_order is not None,
        "open_order": (
            None
            if open_order is None
            else {
                "order_id": int(open_order["id"]),
                "status": open_order["status"],
                "starts_at": open_order["starts_at"],
                "ends_at": open_order["ends_at"],
            }
        ),
        "history": history(done_orders, int(plan["interval_days"]), grace_seconds),
    }


def plan_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """State counts and compliance rates for one group of plans."""
    judged = [entry for entry in entries if entry["state"] != "not_applicable"]
    counts = {state: sum(1 for entry in entries if entry["state"] == state) for state in STATES}
    gaps = sum(int(entry["history"]["gaps_assessed"]) for entry in judged)
    on_time = sum(int(entry["history"]["on_time_count"]) for entry in judged)
    return {
        "plan_count": len(entries),
        "judged_plan_count": len(judged),
        **{f"{state}_count": counts[state] for state in STATES},
        "compliance_percent": percent(counts["compliant"] + counts["due_covered"], len(judged)),
        "on_schedule_percent": percent(counts["compliant"], len(judged)),
        "overdue_percent": percent(counts["overdue"], len(judged)),
        "done_order_count": sum(int(entry["history"]["done_order_count"]) for entry in judged),
        "gaps_assessed": gaps,
        "historical_on_time_count": on_time,
        "historical_late_count": gaps - on_time,
        "historical_on_time_percent": percent(on_time, gaps),
        "worst_lateness_seconds": max(
            (int(entry["history"]["worst_lateness_seconds"]) for entry in judged), default=0
        ),
    }
