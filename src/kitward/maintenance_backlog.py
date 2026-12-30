"""Maintenance backlog: open orders aged, overdue and prioritised.

The order book (:mod:`kitward.maintenance`) records windows and
statuses; this report answers what work is still open, how long
each job has waited, which jobs missed their moment, and in what
order the workshop should pick them up.

The backlog is every order still open at the evaluation instant —
``scheduled`` or ``in_progress`` — judged into one of four states:

- ``scheduled_upcoming`` — booked, window not yet started.
- ``scheduled_overdue`` — booked, the window start has been reached
  and the job still has not started (a missed start).
- ``in_progress`` — started, planned end still ahead.
- ``in_progress_overrun`` — started, the planned end has been
  reached and the job is still open.

Windows are half-open, as everywhere else: at the start instant a
scheduled job is due to start and counts as a missed start with zero
overdue seconds, and at the planned end an in-progress job counts as
overrunning with zero overrun seconds. ``overdue_seconds`` measures
from the missed start or the planned end, whichever the state
implies; on-time states report zero, never a negative figure.

Waiting age runs from the order's ``created_at`` — when the job
entered the book — in whole 24-hour days, bucketed ``days_0_7``,
``days_8_30``, ``days_31_60``, ``days_61_90`` and ``days_over_90``.
Orders created after the evaluation instant did not exist yet and
are excluded, counted in ``not_yet_created_count``; done and
cancelled orders are excluded and counted likewise, so the totals
reconcile with the whole order book in scope. Nothing is silently
dropped.

Priority is an exact integer score, broken down per entry in
``priority_points`` so the ranking can always be explained: state
(40 overrun, 30 missed start, 10 in progress on time, 0 upcoming),
one point per whole day waited capped at 30, two points per whole
overdue day capped at 40, 15 when the asset is off hire in
``maintenance`` status, and 10 when the asset is past its service
interval (the same rule as
:func:`kitward.maintenance.maintenance_due`). Bands are ``critical``
at 80 or more, ``high`` at 50, ``normal`` at 25 and ``low`` below
that. Entries rank by score, then overdue seconds, then waiting
age, then order id, so the order is fully deterministic. Open
orders on retired or lost assets are listed but flagged
``actionable: False`` and excluded from actionable cost.

Honest limits, stated rather than papered over. Orders carry no
started-at instant, only their planned window, so an in-progress
job's age is its waiting age since creation and its overrun is
judged against the planned end. ``cost_cents`` on an open order is
the planned cost, not money spent. Asset status, depot, category
and meter figures are current register values, so a past ``as_of``
reproduces which orders were open and how old they were, but reads
today's register for the asset facts beside them.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.backlog_rollups import _group_totals, _rollup
from kitward.errors import ValidationError
from kitward.maintenance_backlog_entries import judge_row as _judge_row
from kitward.maintenance_backlog_entries import rank_entries as _rank_entries
from kitward.maintenance_backlog_support import BANDS as _BANDS
from kitward.maintenance_backlog_support import BUCKETS as _BUCKETS
from kitward.maintenance_backlog_support import SECONDS_PER_DAY as _SECONDS_PER_DAY
from kitward.maintenance_backlog_support import STATES as _STATES
from kitward.maintenance_backlog_support import Instant
from kitward.maintenance_backlog_support import bounded_int as _bounded_int
from kitward.maintenance_backlog_support import evaluation_instant as _evaluation_instant
from kitward.maintenance_backlog_support import filter_code as _filter_code
from kitward.maintenance_backlog_support import two_decimals as _two_decimals
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_text

__all__ = [
    "Instant",
    "asset_backlog",
    "backlog_report",
    "backlog_rows",
    "overdue_backlog",
]


def backlog_report(
    store: Store,
    as_of: Instant | None = None,
    *,
    asset_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    kind: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Open maintenance orders at ``as_of``, aged and prioritised.

    Read-only, one set-based query. ``as_of`` is an aware datetime or
    ISO-8601 text with an explicit offset; fractional seconds are
    refused (``bad_time``) rather than truncated across a boundary.
    Unknown asset, depot or category filters are typed not-found
    errors, never an empty report; ``kind`` matches
    case-insensitively and an unmatched kind is an empty answer.
    ``limit`` (1-1000) caps the ranked entries only; totals and
    rollups always cover the whole backlog in scope. See the module
    docstring for states, buckets, scoring and limits.
    """
    moment = _evaluation_instant(as_of)
    asset = _filter_code(
        store, asset_code, field="asset_code", table="assets", code="asset_not_found"
    )
    depot = _filter_code(
        store, depot_code, field="depot_code", table="depots", code="depot_not_found"
    )
    category = _filter_code(
        store,
        category_code,
        field="category_code",
        table="categories",
        code="category_not_found",
    )
    kind_text = require_text(kind, field="kind", max_length=80).lower() if kind else None
    if limit is not None:
        limit = _bounded_int(limit, field="limit", minimum=1, maximum=1000)
    rows = store.fetch_all(
        """
        SELECT m.id AS order_id, m.kind, m.starts_at, m.ends_at, m.status,
               m.cost_cents, m.note, m.created_at,
               a.code AS asset_code, a.name AS asset_name,
               a.status AS asset_status, a.meter_hours,
               a.last_service_meter, a.service_interval_hours,
               d.code AS depot_code, c.code AS category_code
        FROM maintenance_orders m
        JOIN assets a ON a.id = m.asset_id
        JOIN depots d ON d.id = a.depot_id
        JOIN categories c ON c.id = a.category_id
        WHERE (? IS NULL OR a.code = ?)
          AND (? IS NULL OR d.code = ?)
          AND (? IS NULL OR c.code = ?)
          AND (? IS NULL OR lower(m.kind) = ?)
        ORDER BY m.id
        """,
        (asset, asset, depot, depot, category, category, kind_text, kind_text),
    )

    entries: list[dict[str, Any]] = []
    excluded = {"done_count": 0, "cancelled_count": 0, "not_yet_created_count": 0}
    for row in rows:
        entry, counter = _judge_row(row, moment)
        if entry is None:
            excluded[str(counter)] += 1
        else:
            entries.append(entry)

    _rank_entries(entries)

    by_state = _group_totals(entries, "state", _STATES)
    overdue_count = (
        by_state["scheduled_overdue"]["count"] + by_state["in_progress_overrun"]["count"]
    )
    actionable_count = sum(1 for e in entries if e["actionable"])
    totals: dict[str, Any] = {
        "open_count": len(entries),
        "scheduled_count": sum(1 for e in entries if e["status"] == "scheduled"),
        "in_progress_count": sum(1 for e in entries if e["status"] == "in_progress"),
        "upcoming_count": by_state["scheduled_upcoming"]["count"],
        "missed_start_count": by_state["scheduled_overdue"]["count"],
        "in_progress_on_time_count": by_state["in_progress"]["count"],
        "overrun_count": by_state["in_progress_overrun"]["count"],
        "overdue_count": overdue_count,
        "overdue_share_percent": (
            _two_decimals(Fraction(overdue_count * 100, len(entries))) if entries else None
        ),
        "actionable_count": actionable_count,
        "non_actionable_count": len(entries) - actionable_count,
        "asset_count": len({str(e["asset_code"]) for e in entries}),
        "off_hire_asset_count": len(
            {str(e["asset_code"]) for e in entries if e["asset_status"] == "maintenance"}
        ),
        "planned_cost_cents": sum(int(e["planned_cost_cents"]) for e in entries),
        "actionable_planned_cost_cents": sum(
            int(e["planned_cost_cents"]) for e in entries if e["actionable"]
        ),
        "oldest_age_days": max((int(e["age_days"]) for e in entries), default=None),
        "mean_age_days": (
            _two_decimals(
                Fraction(
                    sum(int(e["age_seconds"]) for e in entries),
                    len(entries) * _SECONDS_PER_DAY,
                )
            )
            if entries
            else None
        ),
        **excluded,
    }
    by_band = _group_totals(entries, "priority_band", _BANDS)
    buckets = _group_totals(entries, "bucket", _BUCKETS)
    listed = entries if limit is None else entries[:limit]
    return {
        "as_of": format_instant(moment),
        "asset_code": asset,
        "depot_code": depot,
        "category_code": category,
        "kind": kind_text,
        "entries": listed,
        "entry_count": len(listed),
        "total_entries": len(entries),
        "truncated": len(listed) < len(entries),
        "by_state": by_state,
        "by_band": by_band,
        "buckets": buckets,
        "by_depot": _rollup(entries, "depot_code"),
        "by_category": _rollup(entries, "category_code"),
        "by_kind": _rollup(
            [{**entry, "kind": str(entry["kind"]).lower()} for entry in entries], "kind"
        ),
        "totals": totals,
    }


def asset_backlog(store: Store, asset_code: str, as_of: Instant | None = None) -> dict[str, Any]:
    """One asset's open orders, ranked as in the full backlog.

    An unknown asset is ``asset_not_found``, never an empty backlog:
    a mistyped code must not read as a clear workshop card.
    """
    report = backlog_report(store, as_of, asset_code=asset_code)
    return {
        "as_of": report["as_of"],
        "asset_code": report["asset_code"],
        "count": report["total_entries"],
        "overdue_count": report["totals"]["overdue_count"],
        "planned_cost_cents": report["totals"]["planned_cost_cents"],
        "highest_priority_score": (
            report["entries"][0]["priority_score"] if report["entries"] else None
        ),
        "entries": report["entries"],
    }


def overdue_backlog(
    store: Store,
    as_of: Instant | None = None,
    *,
    min_overdue_days: int = 0,
    asset_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
) -> dict[str, Any]:
    """The exact action list: missed starts and overruns.

    Only ``scheduled_overdue`` and ``in_progress_overrun`` entries
    whose whole overdue days reach ``min_overdue_days`` (0-36500),
    in priority order. A job exactly at its start or planned end is
    overdue by zero whole days and appears only at the default 0.
    """
    min_overdue_days = _bounded_int(
        min_overdue_days, field="min_overdue_days", minimum=0, maximum=36500
    )
    report = backlog_report(
        store,
        as_of,
        asset_code=asset_code,
        depot_code=depot_code,
        category_code=category_code,
    )
    listed = [
        entry
        for entry in report["entries"]
        if entry["state"] in ("scheduled_overdue", "in_progress_overrun")
        and int(entry["overdue_days"]) >= min_overdue_days
    ]
    return {
        "as_of": report["as_of"],
        "min_overdue_days": min_overdue_days,
        "count": len(listed),
        "planned_cost_cents": sum(int(entry["planned_cost_cents"]) for entry in listed),
        "orders": listed,
    }


def backlog_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat rows for CSV/table rendering, one per listed order."""
    entries = report.get("entries") if isinstance(report, Mapping) else None
    if not isinstance(entries, list) or any(
        not isinstance(entry, Mapping) or "order_id" not in entry for entry in entries
    ):
        raise ValidationError("expected a maintenance backlog report", code="bad_report")
    return [
        {
            "rank": entry["rank"],
            "order_id": entry["order_id"],
            "asset_code": entry["asset_code"],
            "depot_code": entry["depot_code"],
            "category_code": entry["category_code"],
            "kind": entry["kind"],
            "status": entry["status"],
            "state": entry["state"],
            "starts_at": entry["starts_at"],
            "ends_at": entry["ends_at"],
            "age_days": entry["age_days"],
            "bucket": entry["bucket"],
            "overdue_days": entry["overdue_days"],
            "planned_cost_cents": entry["planned_cost_cents"],
            "priority_score": entry["priority_score"],
            "priority_band": entry["priority_band"],
            "actionable": entry["actionable"],
        }
        for entry in entries
    ]
