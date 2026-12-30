"""Cohort loading for the category damage trend report.

The returned-rental cohort and the still-out open-damage list are
loaded here and folded into per-category, fleet and unattributed
month buckets, with every money figure split across the rental's
lines by the house rule. Report assembly lives in
``category_damage_trend``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_damage_trend import _DAMAGE_SUMS, _SEVERE_NET_CENTS, _split
from kitward.scoped_trend_support import cohort_blank_fn
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

blank_month = cohort_blank_fn(
    ("set", "customers"),
    ("zero", "max_net_cents returns lines damaged charges gross_cents"),
    ("zero", "credits_cents net_cents severe"),
)


def lines_by_rental(
    store: Store, *, returned: bool, params: tuple[str, ...]
) -> dict[int, list[dict[str, Any]]]:
    """Reservation lines for the returned cohort or the still-out list."""
    if returned:
        where = (
            "WHERE lines.reservation_id IN (SELECT reservation_id FROM rentals "
            "WHERE status = 'returned' AND returned_at >= ? AND returned_at < ?)"
        )
    else:
        where = (
            "WHERE lines.reservation_id IN (SELECT reservation_id FROM rentals "
            "WHERE status = 'out' AND checked_out_at < ?)"
        )
    lines = store.fetch_all(
        "SELECT lines.reservation_id AS reservation_id, assets.code AS asset_code, "
        "categories.code AS category_code, depots.code AS depot_code "
        "FROM reservation_lines AS lines "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN categories ON categories.id = assets.category_id "
        "JOIN depots ON depots.id = assets.depot_id " + where,
        params,
    )
    grouped: dict[int, list[dict[str, Any]]] = {}
    for line in lines:
        grouped.setdefault(int(line["reservation_id"]), []).append(line)
    for group in grouped.values():
        group.sort(key=lambda line: (str(line["depot_code"]), str(line["asset_code"])))
    return grouped


def shares(
    amount: int, all_lines: list[dict[str, Any]], matched: list[dict[str, Any]]
) -> dict[str, int]:
    """House-split shares of one amount, collected per matched category."""
    share, remainder = _split(amount, len(all_lines)) if all_lines else (0, 0)
    per_category: dict[str, int] = {}
    for line in matched:
        code = str(line["category_code"])
        per_category[code] = per_category.get(code, 0) + share
        if line is all_lines[0]:
            per_category[code] += remainder
    return per_category


def collect(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    depot: str | None,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Per-category, fleet and unattributed return buckets by month."""
    count = len(month_index)
    window = (format_instant(starts), format_instant(ends))
    rentals = store.fetch_all(
        "SELECT rentals.id AS id, rentals.reservation_id AS reservation_id, "
        "reservations.customer_id AS customer_id, rentals.returned_at AS returned_at, "
        + _DAMAGE_SUMS
        + "FROM rentals JOIN reservations ON reservations.id = rentals.reservation_id "
        "WHERE rentals.status = 'returned' "
        "AND rentals.returned_at >= ? AND rentals.returned_at < ? ORDER BY rentals.id",
        window,
    )
    grouped_lines = lines_by_rental(store, returned=True, params=window)
    by_category: dict[str, list[dict[str, Any]]] = {}
    fleet = [blank_month() for _ in range(count)]
    unattributed = [blank_month() for _ in range(count)]
    for row in rentals:
        all_lines = grouped_lines.get(int(row["reservation_id"]), [])
        matched = [line for line in all_lines if depot is None or line["depot_code"] == depot]
        if depot is not None and not matched:
            continue
        returned = parse_instant(str(row["returned_at"]))
        position = month_index[(returned.year, returned.month)]
        gross = int(row["gross_cents"])
        credits = int(row["credits_cents"])
        gross_by = shares(gross, all_lines, matched)
        credits_by = shares(credits, all_lines, matched)
        line_counts: dict[str, int] = {}
        for line in matched:
            code = str(line["category_code"])
            line_counts[code] = line_counts.get(code, 0) + 1
        # (bucket, line count, gross share, credits share)
        if all_lines:
            targets = [
                (fleet[position], len(matched), sum(gross_by.values()), sum(credits_by.values()))
            ]
        else:
            targets = [
                (fleet[position], 0, gross, credits),
                (unattributed[position], 0, gross, credits),
            ]
        targets += [
            (
                by_category.setdefault(code, [blank_month() for _ in range(count)])[position],
                line_counts[code],
                gross_by[code],
                credits_by[code],
            )
            for code in line_counts
        ]
        for bucket, line_count, bucket_gross, bucket_credits in targets:
            net = bucket_gross + bucket_credits
            bucket["returns"] += 1
            bucket["lines"] += line_count
            bucket["customers"].add(int(row["customer_id"]))
            if gross > 0:
                bucket["damaged"] += 1
            bucket["charges"] += int(row["charges"])
            bucket["gross_cents"] += bucket_gross
            bucket["credits_cents"] += bucket_credits
            bucket["net_cents"] += net
            bucket["max_net_cents"] = max(int(bucket["max_net_cents"]), net)
            if net >= _SEVERE_NET_CENTS:
                bucket["severe"] += 1
    return by_category, fleet, unattributed


def open_damage(
    store: Store, ends: datetime, depot: str | None
) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    """Damage charged on rentals still out at the window end, per category."""
    rentals = store.fetch_all(
        "SELECT rentals.id AS id, rentals.reservation_id AS reservation_id, "
        + _DAMAGE_SUMS
        + "FROM rentals WHERE rentals.status = 'out' AND rentals.checked_out_at < ? "
        "ORDER BY rentals.id",
        (format_instant(ends),),
    )
    grouped_lines = lines_by_rental(store, returned=False, params=(format_instant(ends),))
    blank = {"open_damaged": 0, "open_net_cents": 0}
    per_category: dict[str, dict[str, int]] = {}
    fleet = dict(blank)
    for row in rentals:
        gross = int(row["gross_cents"])
        if gross <= 0:
            continue
        all_lines = grouped_lines.get(int(row["reservation_id"]), [])
        matched = [line for line in all_lines if depot is None or line["depot_code"] == depot]
        if depot is not None and not matched:
            continue
        net_by = shares(gross + int(row["credits_cents"]), all_lines, matched)
        fleet["open_damaged"] += 1
        fleet["open_net_cents"] += (
            sum(net_by.values()) if all_lines else gross + int(row["credits_cents"])
        )
        for code, net in net_by.items():
            entry = per_category.setdefault(code, dict(blank))
            entry["open_damaged"] += 1
            entry["open_net_cents"] += net
    return per_category, fleet
