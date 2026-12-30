"""Breakdowns for the operator activity report.

The grouping layer: exact counts of readable audit events by actor,
action, entity and UTC day, plus the actor/action and actor/day
cross-counts. Shares are percentages of the counted events, rounded
half-up to two decimals from the exact fraction; the underlying
counts always reconcile exactly across every breakdown. When both
window bounds are given and they touch at most 366 UTC dates,
``by_day`` is zero-filled for every date the window touches.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward.timeparse import format_instant

# Zero-filling a year of days is a readable report; zero-filling a
# decade is a data dump. Wider windows list active days only.
ZERO_FILL_MAX_DAYS = 366


def share(part: int, total: int) -> float | None:
    if total <= 0:
        return None
    fraction = Fraction(part * 100, total)
    decimal = Decimal(fraction.numerator) / Decimal(fraction.denominator)
    return float(decimal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def group(events: list[dict[str, Any]], key: str) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        grouped.setdefault(str(event[key]), []).append(event)
    return grouped


def span(events: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    if not events:
        return None, None
    instants = [event["at"] for event in events]
    return format_instant(min(instants)), format_instant(max(instants))


def distinct(events: list[dict[str, Any]], key: str) -> int:
    return len({event[key] for event in events})


def by_actor(
    events: list[dict[str, Any]], operators: Mapping[str, dict[str, Any]], total: int
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for actor, group_events in group(events, "actor").items():
        first_at, last_at = span(group_events)
        by_day = group(group_events, "date")
        busiest_date, busiest = min(by_day.items(), key=lambda item: (-len(item[1]), item[0]))
        by_action = group(group_events, "action")
        top_action, top = min(by_action.items(), key=lambda item: (-len(item[1]), item[0]))
        operator = operators.get(actor)
        rows.append(
            {
                "actor": actor,
                "registered": operator is not None,
                "operator": operator,
                "event_count": len(group_events),
                "share_percent": share(len(group_events), total),
                "action_count": len(by_action),
                "entity_count": distinct(group_events, "entity"),
                "day_count": len(by_day),
                "first_at": first_at,
                "last_at": last_at,
                "busiest_day": {"date": busiest_date, "event_count": len(busiest)},
                "top_action": {"action": top_action, "event_count": len(top)},
            }
        )
    rows.sort(key=lambda row: (-int(row["event_count"]), str(row["actor"])))
    return rows


def by_action(events: list[dict[str, Any]], total: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for action, group_events in group(events, "action").items():
        first_at, last_at = span(group_events)
        rows.append(
            {
                "action": action,
                "event_count": len(group_events),
                "share_percent": share(len(group_events), total),
                "actor_count": distinct(group_events, "actor"),
                "entity_count": distinct(group_events, "entity"),
                "day_count": distinct(group_events, "date"),
                "first_at": first_at,
                "last_at": last_at,
            }
        )
    rows.sort(key=lambda row: (-int(row["event_count"]), str(row["action"])))
    return rows


def by_entity(events: list[dict[str, Any]], total: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for entity, group_events in group(events, "entity").items():
        first_at, last_at = span(group_events)
        rows.append(
            {
                "entity": entity,
                "event_count": len(group_events),
                "share_percent": share(len(group_events), total),
                "actor_count": distinct(group_events, "actor"),
                "action_count": distinct(group_events, "action"),
                "distinct_entity_id_count": len(
                    {event["entity_id"] for event in group_events if event["entity_id"] is not None}
                ),
                "null_entity_id_count": sum(
                    1 for event in group_events if event["entity_id"] is None
                ),
                "first_at": first_at,
                "last_at": last_at,
            }
        )
    rows.sort(key=lambda row: (-int(row["event_count"]), str(row["entity"])))
    return rows


def by_day(
    events: list[dict[str, Any]], starts_at: datetime | None, ends_at: datetime | None
) -> tuple[list[dict[str, Any]], bool]:
    grouped = group(events, "date")
    zero_filled = False
    dates = sorted(grouped)
    if starts_at is not None and ends_at is not None:
        # Every UTC date the half-open window touches: the start date
        # through the date of the last instant inside the window.
        first = starts_at.date()
        last = (ends_at - timedelta(seconds=1)).date()
        span_days = (last - first).days + 1
        if span_days <= ZERO_FILL_MAX_DAYS:
            zero_filled = True
            dates = [(first + timedelta(days=offset)).isoformat() for offset in range(span_days)]
    rows = []
    for day in dates:
        group_events = grouped.get(day, [])
        rows.append(
            {
                "date": day,
                "event_count": len(group_events),
                "actor_count": distinct(group_events, "actor"),
                "action_count": distinct(group_events, "action"),
                "entity_count": distinct(group_events, "entity"),
            }
        )
    return rows, zero_filled


def by_actor_action(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for actor, group_events in group(events, "actor").items():
        for action, subgroup in group(group_events, "action").items():
            first_at, last_at = span(subgroup)
            rows.append(
                {
                    "actor": actor,
                    "action": action,
                    "event_count": len(subgroup),
                    "first_at": first_at,
                    "last_at": last_at,
                }
            )
    rows.sort(key=lambda row: (str(row["actor"]), -int(row["event_count"]), str(row["action"])))
    return rows


def by_actor_day(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for actor, group_events in group(events, "actor").items():
        for day, subgroup in group(group_events, "date").items():
            rows.append({"actor": actor, "date": day, "event_count": len(subgroup)})
    rows.sort(key=lambda row: (str(row["actor"]), str(row["date"])))
    return rows
