"""Depot scorecard: one exact row per depot for a half-open window.

The scorecard composes the existing reports rather than recomputing
their figures a second way, so it can never disagree with them:

- utilization sums :func:`kitward.reports.utilization` booked seconds
  over the assets homed at each depot, against ``asset_count`` times
  the window length (every homed asset counts, retired included,
  exactly as the utilization report lists them);
- revenue, maintenance cost and profit are the depot row of
  :func:`kitward.reports.depot_profit` unchanged, including its even
  split of cross-depot charges and its ``unattributed`` bucket, which
  appears here as a flagged pseudo-depot only when it holds money;
- survey count, average and low-score count are the depot row of
  :func:`kitward.customer_surveys.survey_summary` over the window, so
  a cross-depot hire's survey counts once in each depot it touched
  and depot survey counts can sum above the headline total.

Overdue rate is the one figure with no existing report, defined here
line by line: a reservation line is *due* in the window when its
rental's ``due_at`` falls inside it, and *overdue* when the rental
came back after ``due_at`` or is still out with ``due_at`` before the
window end (the window end is the evaluation instant). A cross-depot
rental contributes one due line to each depot it touched. The rate
is ``None`` when no line fell due, never a fabricated zero.

Every registered depot appears, zero-filled and flagged when
inactive, so a silent depot reads as no data rather than vanishing.
Totals reconcile: booked seconds, revenue, maintenance and profit
sum across depot rows (unattributed included); the headline survey
figures count each survey once.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward import customer_surveys, markers, reports
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import percent as _percent

Instant = datetime | str


def _overdue_lines(store: Store, start_text: str, end_text: str) -> dict[str, dict[str, int]]:
    """Due and overdue reservation lines per depot for the window."""
    rows = store.fetch_all(
        """
        SELECT d.code AS depot_code,
               COUNT(*) AS due_lines,
               SUM(CASE
                       WHEN rt.returned_at IS NOT NULL
                            AND rt.returned_at > rt.due_at THEN 1
                       WHEN rt.status = 'out' AND rt.due_at < ? THEN 1
                       ELSE 0 END) AS overdue_lines
        FROM rentals rt
        JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id
        JOIN assets a ON a.id = rl.asset_id
        JOIN depots d ON d.id = a.depot_id
        WHERE rt.due_at >= ? AND rt.due_at < ?
        GROUP BY d.code
        """,
        (end_text, start_text, end_text),
    )
    return {
        row["depot_code"]: {
            "due_lines": int(row["due_lines"]),
            "overdue_lines": int(row["overdue_lines"]),
        }
        for row in rows
    }


def depot_scorecard(store: Store, starts_at: Instant, ends_at: Instant) -> dict[str, Any]:
    """Exact per-depot scorecard for the half-open window.

    Instants may be aware datetimes or ISO-8601 text with an offset;
    fractional seconds are refused rather than truncated across a
    boundary. Read-only.
    """
    start = markers.stored_moment(starts_at, field="starts_at")
    end = markers.stored_moment(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    start_text, end_text = format_instant(start), format_instant(end)
    window_seconds = int((end - start).total_seconds())

    utilization: dict[str, dict[str, int]] = {}
    for row in reports.utilization(store, start, end):
        bucket = utilization.setdefault(row["depot_code"], {"asset_count": 0, "booked_seconds": 0})
        bucket["asset_count"] += 1
        bucket["booked_seconds"] += int(row["booked_seconds"])

    profit = {row["depot_code"]: row for row in reports.depot_profit(store, start, end)["depots"]}
    surveys = customer_surveys.survey_summary(store, starts_at=start, ends_at=end)
    survey_by_depot = {row["code"]: row for row in surveys["by_depot"]}
    overdue = _overdue_lines(store, start_text, end_text)

    depot_rows = store.fetch_all("SELECT code, name, active FROM depots ORDER BY code")
    codes = [row["code"] for row in depot_rows]
    unattributed = profit.get("unattributed")
    if unattributed is not None and (
        unattributed["revenue_cents"] or unattributed["maintenance_cost_cents"]
    ):
        codes.append("unattributed")

    depots: list[dict[str, Any]] = []
    for row in depot_rows:
        code = row["code"]
        depots.append(
            _scorecard_row(
                code,
                name=row["name"],
                active=bool(row["active"]),
                window_seconds=window_seconds,
                utilization=utilization.get(code),
                profit=profit.get(code),
                survey=survey_by_depot.get(code),
                overdue=overdue.get(code),
            )
        )
    if "unattributed" in codes:
        depots.append(
            _scorecard_row(
                "unattributed",
                name="Unattributed",
                active=False,
                window_seconds=window_seconds,
                utilization=None,
                profit=unattributed,
                survey=None,
                overdue=None,
            )
        )

    totals = {
        "asset_count": sum(row["asset_count"] for row in depots),
        "booked_seconds": sum(row["booked_seconds"] for row in depots),
        "revenue_cents": sum(row["revenue_cents"] for row in depots),
        "maintenance_cost_cents": sum(row["maintenance_cost_cents"] for row in depots),
        "profit_cents": sum(row["profit_cents"] for row in depots),
        "due_lines": sum(row["due_lines"] for row in depots),
        "overdue_lines": sum(row["overdue_lines"] for row in depots),
        "survey_count": surveys["count"],
        "survey_average_score": surveys["average_score"],
        "survey_low_score_count": surveys["low_score_count"],
    }
    totals["utilization_percent"] = _percent(
        totals["booked_seconds"], totals["asset_count"] * window_seconds
    )
    totals["overdue_rate_percent"] = _percent(totals["overdue_lines"], totals["due_lines"])
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": window_seconds,
        "depots": depots,
        "totals": totals,
        "survey_unreadable_records": surveys["unreadable_records"],
    }


def _scorecard_row(
    code: str,
    *,
    name: str,
    active: bool,
    window_seconds: int,
    utilization: dict[str, int] | None,
    profit: dict[str, Any] | None,
    survey: dict[str, Any] | None,
    overdue: dict[str, int] | None,
) -> dict[str, Any]:
    asset_count = utilization["asset_count"] if utilization else 0
    booked = utilization["booked_seconds"] if utilization else 0
    capacity = asset_count * window_seconds
    due_lines = overdue["due_lines"] if overdue else 0
    overdue_lines = overdue["overdue_lines"] if overdue else 0
    return {
        "depot_code": code,
        "name": name,
        "active": active,
        "asset_count": asset_count,
        "booked_seconds": booked,
        "capacity_seconds": capacity,
        "utilization_percent": _percent(booked, capacity),
        "revenue_cents": int(profit["revenue_cents"]) if profit else 0,
        "maintenance_cost_cents": (int(profit["maintenance_cost_cents"]) if profit else 0),
        "profit_cents": int(profit["profit_cents"]) if profit else 0,
        "due_lines": due_lines,
        "overdue_lines": overdue_lines,
        "overdue_rate_percent": _percent(overdue_lines, due_lines),
        "survey_count": int(survey["count"]) if survey else 0,
        "survey_average_score": survey["average_score"] if survey else None,
        "survey_low_score_count": (int(survey["low_score_count"]) if survey else 0),
    }


def scorecard_rows(scorecard: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a scorecard to one row per depot for CSV/table output."""
    depots = scorecard.get("depots")
    if not isinstance(depots, list) or not all(
        isinstance(row, Mapping) and "depot_code" in row for row in depots
    ):
        raise ValidationError("scorecard_rows needs a depot_scorecard result", code="bad_report")
    return [dict(row) for row in depots]
