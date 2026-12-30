"""Attribution for downtime analysis.

Split from kitward.asset_downtime at the attribution seam: exact
percents, merged gross seconds, the segment sweep that attributes
every second to one cause, and the per-cause and per-kind rows.
"""

from __future__ import annotations

from datetime import datetime
from itertools import pairwise
from typing import Any

from kitward.asset_report_support import merged_seconds
from kitward.trend_support import percent as percent

CAUSES = ("maintenance", "transfer")
# Attribution priority when causes overlap: workshop time is the
# harder fact, so it wins the second over time in transit.
CAUSE_PRIORITY = {"maintenance": 0, "transfer": 1}


def attribute(
    events: list[dict[str, Any]],
) -> tuple[dict[str, int], dict[str, int], int]:
    """Sweep segments; winner is priority cause, earliest start, lowest id."""
    by_cause = {cause: 0 for cause in CAUSES}
    by_kind: dict[str, int] = {}
    if not events:
        return by_cause, by_kind, 0
    points = sorted(
        {event["starts_at"] for event in events} | {event["ends_at"] for event in events}
    )
    total = 0
    for segment_start, segment_end in pairwise(points):
        covering = [
            event
            for event in events
            if event["starts_at"] <= segment_start and segment_end <= event["ends_at"]
        ]
        if not covering:
            continue
        winner = min(
            covering,
            key=lambda event: (
                CAUSE_PRIORITY[str(event["cause"])],
                event["starts_at"],
                int(event["source_id"]),
            ),
        )
        seconds = int((segment_end - segment_start).total_seconds())
        total += seconds
        by_cause[str(winner["cause"])] += seconds
        if winner["cause"] == "maintenance":
            key = str(winner["kind"]).strip().casefold()
            by_kind[key] = by_kind.get(key, 0) + seconds
    return by_cause, by_kind, total


def cause_rows(
    events: list[dict[str, Any]],
    attributed: dict[str, int],
    downtime_seconds: int,
    window_seconds: int,
) -> list[dict[str, Any]]:
    rows = []
    for cause in CAUSES:
        cause_events = [event for event in events if event["cause"] == cause]
        gross = merged_seconds([(event["starts_at"], event["ends_at"]) for event in cause_events])
        rows.append(
            {
                "cause": cause,
                "event_count": len(cause_events),
                "gross_seconds": gross,
                "attributed_seconds": attributed[cause],
                "share_of_downtime_percent": percent(attributed[cause], downtime_seconds),
                "percent_of_window": percent(attributed[cause], window_seconds),
                "longest_event_seconds": max(
                    (
                        int((event["ends_at"] - event["starts_at"]).total_seconds())
                        for event in cause_events
                    ),
                    default=0,
                ),
            }
        )
    return rows


def kind_rows(
    events: list[dict[str, Any]], attributed_by_kind: dict[str, int], downtime_seconds: int
) -> list[dict[str, Any]]:
    kinds: dict[str, dict[str, Any]] = {}
    intervals: dict[str, list[tuple[datetime, datetime]]] = {}
    for event in sorted(events, key=lambda item: (item["starts_at"], int(item["source_id"]))):
        if event["cause"] != "maintenance":
            continue
        key = str(event["kind"]).strip().casefold()
        entry = kinds.setdefault(
            key,
            {
                "kind": str(event["kind"]).strip(),
                "event_count": 0,
                "attributed_seconds": attributed_by_kind.get(key, 0),
            },
        )
        entry["event_count"] += 1
        intervals.setdefault(key, []).append((event["starts_at"], event["ends_at"]))
    for key, entry in kinds.items():
        entry["gross_seconds"] = merged_seconds(intervals[key])
        entry["share_of_downtime_percent"] = percent(
            int(entry["attributed_seconds"]), downtime_seconds
        )
    return sorted(
        kinds.values(), key=lambda entry: (-int(entry["attributed_seconds"]), str(entry["kind"]))
    )
