"""Depot booking trend entry shaping.

One shaped entry per depot shape -- totals, rates, trend fit,
per-month rows with cumulative intake, deterministic reasons --
zero-filled, sorted by bookings then quoted then code, rank
assigned. Validation, fleet aggregation and report assembly live
in ``depot_booking_trend``.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.depot_booking_trend_cohort import blank_month
from kitward.depot_booking_trend_reading import reasons, trend
from kitward.depot_demand_trend import _percent, _rounded
from kitward.scoped_trend_support import depot_entry_head as _depot_entry_head
from kitward.scoped_trend_support import rank_entries as _rank_entries


def fleet_shapes(depots: list[dict[str, Any]], *, unattributed: bool) -> list[dict[str, Any]]:
    """Register shapes for a depot rate report, plus the unattributed row."""
    shapes: list[dict[str, Any]] = [
        dict(
            **_depot_entry_head(depot),
            fleet_assets=int(depot["fleet_assets"]),
            rentable_assets=int(depot["rentable_assets"]),
        )
        for depot in depots
    ]
    if unattributed:
        shapes.append(
            dict(
                depot_code="unattributed",
                name="Unattributed",
                active=True,
                fleet_assets=0,
                rentable_assets=0,
            )
        )
    return shapes


def registered_entry(
    depot: dict[str, Any],
    months: list[dict[str, Any]],
    data: dict[str, Any],
    depot_id: Any,
    asset_key: str,
) -> dict[str, Any]:
    """Opening fields of a depot money-trend entry, in report order."""
    return dict(
        **_depot_entry_head(depot),
        registered_asset_count=int(depot["asset_count"]),
        months=months,
        rental_count=len(data["depot_rentals"].get(depot_id, set())),
        **{asset_key: len(data["depot_assets"].get(depot_id, set()))},
    )


def depot_entries(
    shapes: list[dict[str, Any]],
    by_depot: dict[str, list[dict[str, int]]],
    *,
    month_count: int,
    exposure: list[int],
    fleet_bookings: list[int],
    fleet_total: int,
    labels: list[str],
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for shape in shapes:
        code = str(shape["depot_code"])
        months = by_depot.get(code, [blank_month() for _ in range(month_count)])
        bookings = [bucket["bookings"] for bucket in months]
        totals = {key: sum(bucket[key] for bucket in months) for key in blank_month()}
        fitted = trend(bookings, exposure, fleet_bookings, labels)
        cumulative_bookings = cumulative_quoted = 0
        month_rows: list[dict[str, Any]] = []
        for pos, bucket in enumerate(months):
            cumulative_bookings += bucket["bookings"]
            cumulative_quoted += bucket["quoted_cents"]
            month_rows.append(
                dict(
                    label=labels[pos],
                    **bucket,
                    rate_bookings_per_day=_rounded(
                        Fraction(bucket["bookings"] * 86400, exposure[pos]), "0.0001"
                    ),
                    share_percent=_percent(bucket["bookings"], fleet_bookings[pos]),
                    confirmation_rate_percent=_percent(bucket["confirmed"], bucket["bookings"]),
                    cancellation_rate_percent=_percent(bucket["cancelled"], bucket["bookings"]),
                    average_quoted_cents=(
                        _rounded(Fraction(bucket["quoted_cents"], bucket["bookings"]))
                        if bucket["bookings"]
                        else None
                    ),
                    cumulative_bookings=cumulative_bookings,
                    cumulative_quoted_cents=cumulative_quoted,
                )
            )
        entry: dict[str, Any] = dict(
            **shape,
            months_touched=month_count,
            **totals,
            share_percent=_percent(totals["bookings"], fleet_total),
            confirmation_rate_percent=_percent(totals["confirmed"], totals["bookings"]),
            checkout_rate_percent=_percent(totals["checked_out"], totals["confirmed"]),
            return_rate_percent=_percent(totals["returned"], totals["checked_out"]),
            cancellation_rate_percent=_percent(totals["cancelled"], totals["bookings"]),
            expiry_rate_percent=_percent(totals["expired"], totals["bookings"]),
            average_quoted_cents=(
                _rounded(Fraction(totals["quoted_cents"], totals["bookings"]))
                if totals["bookings"]
                else None
            ),
            bookings_per_rentable_asset=(
                _rounded(Fraction(totals["bookings"], int(shape["rentable_assets"])), "0.0001")
                if int(shape["rentable_assets"]) > 0
                else None
            ),
            **fitted,
            months=month_rows,
        )
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    return _rank_entries(
        entries, lambda e: (-int(e["bookings"]), -int(e["quoted_cents"]), str(e["depot_code"]))
    )
