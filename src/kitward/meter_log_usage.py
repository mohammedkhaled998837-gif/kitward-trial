"""Usage analysis behind the meter log's usage report.

Two judgements sit under :func:`kitward.meter_log.usage_report`: which
readings jumped implausibly, and how the window's hours are shared
between the rentals that held the asset. Both are pure readings of the
history the log already holds; neither writes anything.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

__all__ = ["anomalies", "attribute_to_rentals"]


def elapsed_seconds_of(reading: dict[str, Any], previous: dict[str, Any]) -> int:
    """Whole clock seconds between two readings' recorded instants."""
    elapsed = parse_instant(str(reading["recorded_at"])) - parse_instant(
        str(previous["recorded_at"])
    )
    return int(elapsed.total_seconds())


def anomalous_readings(
    readings: list[dict[str, Any]],
    baseline: dict[str, Any] | None,
    *,
    threshold_hours: int | None = None,
    clock_only: bool = False,
) -> list[dict[str, Any]]:
    """Readings whose jump is implausible, judged against the clock.

    With ``threshold_hours`` a jump over it is flagged outright and
    the reasons are named; ``clock_only`` keeps only the readings
    that gained more meter hours than the clock allowed, in the
    fuel report's narrower shape. The first reading is judged
    against ``baseline`` when there is one.
    """
    flagged: list[dict[str, Any]] = []
    previous = baseline
    for reading in readings:
        delta = int(reading["delta_hours"])
        reasons: list[str] = []
        if threshold_hours is not None and delta > threshold_hours:
            reasons.append("jump_over_threshold")
        elapsed_seconds: int | None = None
        if previous is not None:
            elapsed_seconds = elapsed_seconds_of(reading, previous)
            if delta * 3600 > elapsed_seconds:
                reasons.append("exceeds_elapsed")
        if reasons:
            if clock_only:
                flagged.append(
                    {
                        "reading_id": int(reading["id"]),
                        "recorded_at": reading["recorded_at"],
                        "delta_hours": delta,
                        "elapsed_seconds": elapsed_seconds,
                    }
                )
            else:
                flagged.append(
                    {
                        "reading_id": int(reading["id"]),
                        "recorded_at": reading["recorded_at"],
                        "meter_hours": int(reading["meter_hours"]),
                        "delta_hours": delta,
                        "elapsed_seconds": elapsed_seconds,
                        "reasons": reasons,
                    }
                )
        previous = reading
    return flagged


def anomalies(
    readings: list[dict[str, Any]],
    baseline: dict[str, Any] | None,
    threshold_hours: int,
) -> list[dict[str, Any]]:
    """Readings whose jump is implausible, with the reason named.

    A jump is flagged when it exceeds ``threshold_hours`` outright, or
    when the meter gained more hours than the clock allowed since the
    previous reading -- an engine cannot run more hours than have passed,
    so that reading (or its predecessor) was mis-keyed. The first reading
    in the window is judged against the baseline before it when there is
    one; without a predecessor only the threshold can judge it.
    """
    return anomalous_readings(readings, baseline, threshold_hours=threshold_hours)


def attribute_to_rentals(
    store: Store,
    asset_id: int,
    start: datetime,
    end: datetime,
    hours_used: int,
) -> tuple[list[dict[str, Any]], int]:
    """Share ``hours_used`` between rentals overlapping the window.

    The share follows overlap duration: a rental holding the asset twice
    as long inside the window is credited twice the hours. Whole hours are
    split by largest remainder so the attributed rows sum to exactly
    ``hours_used``; with no overlapping rental everything is unattributed.
    """
    rows = store.fetch_all(
        "SELECT rentals.id AS rental_id, rentals.checked_out_at AS checked_out_at, "
        "rentals.returned_at AS returned_at, rentals.status AS status, "
        "customers.code AS customer_code FROM rentals "
        "JOIN reservations ON reservations.id = rentals.reservation_id "
        "JOIN reservation_lines ON reservation_lines.reservation_id = reservations.id "
        "JOIN customers ON customers.id = reservations.customer_id "
        "WHERE reservation_lines.asset_id = ? AND rentals.checked_out_at < ? "
        "AND (rentals.returned_at IS NULL OR rentals.returned_at > ?) "
        "ORDER BY rentals.checked_out_at, rentals.id",
        (asset_id, format_instant(end), format_instant(start)),
    )
    overlaps: list[tuple[dict[str, Any], int]] = []
    for row in rows:
        held_from = max(parse_instant(str(row["checked_out_at"])), start)
        returned = row["returned_at"]
        held_to = end if returned is None else min(parse_instant(str(returned)), end)
        seconds = int((held_to - held_from).total_seconds())
        if seconds > 0:
            overlaps.append((row, seconds))
    total_seconds = sum(seconds for _, seconds in overlaps)
    if not overlaps or total_seconds == 0:
        return [], hours_used
    shares = [hours_used * seconds / total_seconds for _, seconds in overlaps]
    attributed = [int(share) for share in shares]
    leftover = hours_used - sum(attributed)
    by_remainder = sorted(
        range(len(overlaps)), key=lambda index: shares[index] - attributed[index], reverse=True
    )
    for index in by_remainder[:leftover]:
        attributed[index] += 1
    rentals = [
        {
            "rental_id": int(row["rental_id"]),
            "customer_code": row["customer_code"],
            "status": row["status"],
            "checked_out_at": row["checked_out_at"],
            "returned_at": row["returned_at"],
            "overlap_seconds": seconds,
            "attributed_hours": attributed[index],
            "share_percent": round(100 * seconds / total_seconds, 2),
        }
        for index, (row, seconds) in enumerate(overlaps)
    ]
    return rentals, hours_used - sum(attributed)
