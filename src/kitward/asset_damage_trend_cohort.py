"""Cohort loading for the asset damage trend report."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_revenue_trend_cohort import split as split
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import cohort_month as _cohort_month
from kitward.trend_support import grouped_cohort_head as _grouped_cohort_head
from kitward.trend_support import grouped_rows as _grouped_rows

SEVERE_NET_CENTS = 50000


blank_month = _blank_month_fn(
    ("max_net_cents returns damaged charges gross_cents credits_cents net_cents severe",),
    set_keys=("customers",),
)


DAMAGE_SUMS = (
    "(SELECT COALESCE(SUM(amount_cents), 0) FROM charges "
    "WHERE charges.rental_id = rentals.id AND charges.kind = 'damage' "
    "AND charges.amount_cents > 0) AS gross_cents, "
    "(SELECT COALESCE(SUM(amount_cents), 0) FROM charges "
    "WHERE charges.rental_id = rentals.id AND charges.kind = 'damage' "
    "AND charges.amount_cents < 0) AS credits_cents, "
    "(SELECT COUNT(*) FROM charges "
    "WHERE charges.rental_id = rentals.id AND charges.kind = 'damage') AS charges "
)


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
) -> dict[str, list[dict[str, Any]]]:
    """Returned-rental damage figures per asset-month, by return month."""
    rows = store.fetch_all(
        "SELECT rentals.id AS rental_id, reservations.customer_id AS customer_id, "
        "rentals.returned_at AS returned_at, assets.code AS asset_code, "
        + DAMAGE_SUMS
        + "FROM rentals "
        "JOIN reservations ON reservations.id = rentals.reservation_id "
        "JOIN reservation_lines AS lines ON lines.reservation_id = rentals.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE rentals.status = 'returned' "
        "AND rentals.returned_at >= ? AND rentals.returned_at < ? "
        "ORDER BY rentals.id, depots.code, assets.code",
        (format_instant(starts), format_instant(ends)),
    )
    # Group lines per rental first: the money split needs every line,
    # not only the lines that survive the depot/category scope.
    grouped = _grouped_rows(rows, "rental_id")
    count = len(month_index)
    per_asset: dict[str, list[dict[str, Any]]] = {}
    for lines in grouped.values():
        first, _, position, _, _ = _grouped_cohort_head(lines, month_index, "returned_at")
        gross = int(first["gross_cents"])
        credits = int(first["credits_cents"])
        gross_share, gross_rest = split(gross, len(lines))
        credit_share, credit_rest = split(credits, len(lines))
        for offset, row in enumerate(lines):
            month = _cohort_month(per_asset, row, count, blank_month, position)
            month["returns"] += 1
            month["customers"].add(int(row["customer_id"]))
            if gross > 0:
                month["damaged"] += 1
            month["charges"] += int(first["charges"])
            share_gross = gross_share + (gross_rest if offset == 0 else 0)
            share_credits = credit_share + (credit_rest if offset == 0 else 0)
            month["gross_cents"] += share_gross
            month["credits_cents"] += share_credits
            month["net_cents"] += share_gross + share_credits
            month["max_net_cents"] = max(int(month["max_net_cents"]), share_gross + share_credits)
            if share_gross + share_credits >= SEVERE_NET_CENTS:
                month["severe"] += 1
    return per_asset


def open_damage(store: Store, ends: datetime) -> dict[str, dict[str, int]]:
    """Damage charged on rentals still out at the window end, per asset."""
    rows = store.fetch_all(
        "SELECT rentals.id AS rental_id, assets.code AS asset_code, "
        + DAMAGE_SUMS
        + "FROM rentals "
        "JOIN reservation_lines AS lines ON lines.reservation_id = rentals.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE rentals.status = 'out' AND rentals.checked_out_at < ? "
        "ORDER BY rentals.id, depots.code, assets.code",
        (format_instant(ends),),
    )
    grouped = _grouped_rows(rows, "rental_id")
    per_asset: dict[str, dict[str, int]] = {}
    for lines in grouped.values():
        first = lines[0]
        gross = int(first["gross_cents"])
        if gross <= 0:
            continue
        net_share, net_rest = split(gross + int(first["credits_cents"]), len(lines))
        for offset, row in enumerate(lines):
            entry = per_asset.setdefault(
                str(row["asset_code"]), {"open_damaged": 0, "open_net_cents": 0}
            )
            entry["open_damaged"] += 1
            entry["open_net_cents"] += net_share + (net_rest if offset == 0 else 0)
    return per_asset
