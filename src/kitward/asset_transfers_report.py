"""Transfer analytics: depot-pair moves, in-transit aging, overdue moves.

The transfers table records a scheduled window and a current status,
but no dispatched-at or received-at instant. This report therefore
never invents actual transit durations: in-transit age is measured
from the scheduled departure (``starts_at``) and is named as such, and
the status counts are the current status of the selected cohort. A
transfer scheduled inside the window but received after ``as_of``
still counts as received, because the table cannot say otherwise.

The optional window selects a cohort by scheduled start, half-open:
a transfer starting exactly at ``starts_at`` is in, one starting
exactly at ``ends_at`` is out. ``as_of`` only judges the live
sections. A planned transfer whose scheduled start is strictly
before ``as_of`` is overdue for dispatch; an in-transit transfer
whose scheduled arrival is strictly before ``as_of`` is overdue for
arrival. Sitting exactly on either boundary is not overdue, matching
the half-open windows used everywhere else.

Everything is read-only and comes from one set-based query; pair,
depot and total figures are aggregated from the same rows, so they
reconcile with each other by construction.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from kitward.asset_transfers_report_sections import depot_rows as _depot_rows
from kitward.asset_transfers_report_sections import live_sections as _live_sections
from kitward.asset_transfers_report_sections import pair_rows as _pair_rows
from kitward.blocks import depot_by_code
from kitward.errors import ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant, require_window
from kitward.transfers import TRANSFER_STATUSES

__all__ = ["Instant", "transfer_pair_rows", "transfer_report"]

Instant = datetime | str

_FRACTION = re.compile(r"T\d{2}:\d{2}:\d{2}\.\d")


def _checked_instant(value: Instant, *, field: str) -> datetime:
    """One instant as aware UTC, whole seconds only.

    Fractional seconds are refused rather than truncated: storage is
    second-precision, and truncating an ``as_of`` could move a
    transfer across an overdue boundary.
    """
    if isinstance(value, str):
        if _FRACTION.search(value):
            raise ValidationError(
                f"{field} must not carry fractional seconds, got {value!r}", code="bad_time"
            )
        return parse_instant(value, field=field)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValidationError(
            f"{field} must be an aware datetime or ISO-8601 text, got {value!r}",
            code="bad_time",
        )
    if value.microsecond:
        raise ValidationError(
            f"{field} must not carry fractional seconds, got {value!r}", code="bad_time"
        )
    return parse_instant(format_instant(value), field=field)


def _selected_transfers(
    store: Store,
    start_text: str | None,
    end_text: str | None,
    from_depot_code: str | None,
    to_depot_code: str | None,
) -> list[dict[str, Any]]:
    return store.fetch_all(
        "SELECT t.id, t.starts_at, t.ends_at, t.status, t.note, "
        "a.code AS asset_code, f.code AS from_depot_code, d.code AS to_depot_code "
        "FROM transfers t "
        "JOIN assets a ON a.id = t.asset_id "
        "JOIN depots f ON f.id = t.from_depot_id "
        "JOIN depots d ON d.id = t.to_depot_id "
        "WHERE (? IS NULL OR (t.starts_at >= ? AND t.starts_at < ?)) "
        "AND (? IS NULL OR f.code = ?) AND (? IS NULL OR d.code = ?) "
        "ORDER BY t.starts_at, t.id",
        (
            start_text,
            start_text,
            end_text,
            from_depot_code,
            from_depot_code,
            to_depot_code,
            to_depot_code,
        ),
    )


def transfer_report(
    store: Store,
    starts_at: Instant | None = None,
    ends_at: Instant | None = None,
    *,
    as_of: Instant | None = None,
    from_depot_code: str | None = None,
    to_depot_code: str | None = None,
) -> dict[str, Any]:
    """Read-only transfer analytics for a scheduled-start cohort.

    ``starts_at`` and ``ends_at`` come together or not at all; the
    half-open window selects transfers by scheduled start. Depot
    filters narrow the cohort to one origin and/or destination and
    must name real depots. ``as_of`` (default now) judges only the
    live sections: in-transit scheduled-age buckets and the overdue
    list (planned past its scheduled start, in-transit past its
    scheduled arrival; exactly on a boundary is not overdue).

    Pair rows sort by volume then depot codes; depot rows cover every
    depot in code order, zero-filled, with ``net_received`` as inbound
    received minus outbound received over the cohort. Totals sum the
    same rows, so pair, depot and headline figures always agree.
    """
    if (starts_at is None) != (ends_at is None):
        raise ValidationError("starts_at and ends_at must be given together", code="bad_window")
    start_text: str | None = None
    end_text: str | None = None
    if starts_at is not None and ends_at is not None:
        start = _checked_instant(starts_at, field="starts_at")
        end = _checked_instant(ends_at, field="ends_at")
        require_window(start, end)
        start_text, end_text = format_instant(start), format_instant(end)
    moment = (
        _checked_instant(as_of, field="as_of")
        if as_of is not None
        else utc_now().replace(microsecond=0)
    )
    from_code = (
        str(depot_by_code(store, from_depot_code, field="from_depot_code")["code"])
        if from_depot_code is not None
        else None
    )
    to_code = (
        str(depot_by_code(store, to_depot_code, field="to_depot_code")["code"])
        if to_depot_code is not None
        else None
    )
    rows = _selected_transfers(store, start_text, end_text, from_code, to_code)
    pairs = _pair_rows(rows)
    in_transit, aging, overdue = _live_sections(rows, moment)
    by_status = {
        status: sum(1 for row in rows if row["status"] == status) for status in TRANSFER_STATUSES
    }
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "as_of": format_instant(moment),
        "from_depot_code": from_code,
        "to_depot_code": to_code,
        "pairs": pairs,
        "depots": _depot_rows(store, rows),
        "in_transit": in_transit,
        "aging": aging,
        "overdue": overdue,
        "totals": {
            "transfer_count": len(rows),
            **by_status,
            "pair_count": len(pairs),
            "distinct_assets": len({str(row["asset_code"]) for row in rows}),
            "in_transit_count": len(in_transit),
            "overdue_count": len(overdue),
            "not_dispatched_count": sum(
                1 for item in overdue if item["reason"] == "not_dispatched"
            ),
            "arrival_overdue_count": sum(
                1 for item in overdue if item["reason"] == "arrival_overdue"
            ),
            "max_overdue_seconds": (
                max(int(item["overdue_seconds"]) for item in overdue) if overdue else None
            ),
        },
    }


def transfer_pair_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a transfer report's pair rows for CSV/table rendering."""
    if not isinstance(report, dict) or not isinstance(report.get("pairs"), list):
        raise ValidationError("not a transfer report", code="bad_report")
    return [
        {
            "from_depot_code": pair["from_depot_code"],
            "to_depot_code": pair["to_depot_code"],
            "total": pair["total"],
            "planned": pair["planned"],
            "in_transit": pair["in_transit"],
            "received": pair["received"],
            "cancelled": pair["cancelled"],
            "distinct_assets": pair["distinct_assets"],
            "received_percent": pair["received_percent"],
            "cancelled_percent": pair["cancelled_percent"],
            "earliest_start": pair["earliest_start"],
            "latest_end": pair["latest_end"],
        }
        for pair in report["pairs"]
    ]
