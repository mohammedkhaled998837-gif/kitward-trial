"""Raw window figures and shared arithmetic for depot profitability.

The loading layer behind :mod:`kitward.depot_profitability`: maintenance,
write-offs, homed fleet exposure/wear/booked time, and the raw per-depot
rows for one window (``unattributed`` included), plus the exact-arithmetic
helpers the report assembly shares. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from functools import partial
from typing import Any

from kitward import revenue_by_category
from kitward.scoped_trend_support import scoped_moment
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import checked_int as checked_int
from kitward.trend_support import percent as percent
from kitward.trend_support import threshold_band

Instant = datetime | str
UNATTRIBUTED = "unattributed"
RENTABLE = ("available", "maintenance")
DAY = 86400


moment = partial(scoped_moment, type_name="an aware datetime or ISO-8601 text")


def round_half_up(value: Fraction) -> int:
    """An exact fraction as whole units, halves away from zero."""
    if value < 0:
        return -round_half_up(-value)
    return (value.numerator * 2 + value.denominator) // (2 * value.denominator)


def margin(profit: int, net: int) -> Fraction | None:
    return None if net <= 0 else Fraction(profit, net)


def band(net: int, economic: int) -> str:
    exact = margin(economic, net)
    if exact is None:
        return "no_revenue"
    floors = ((Fraction(1, 4), "strong"), (Fraction(1, 10), "healthy"))
    if exact > 0:
        return threshold_band(exact, floors, "thin")
    return "break_even" if exact == 0 else "loss_making"


def maintenance(store: Store, start_text: str, end_text: str) -> dict[str, dict[str, int]]:
    """Done and committed maintenance by home depot for the window."""
    rows = store.fetch_all(
        """
        SELECT d.code AS depot_code, mo.status AS status,
               SUM(mo.cost_cents) AS cost_cents, COUNT(*) AS order_count
        FROM maintenance_orders mo
        JOIN assets a ON a.id = mo.asset_id JOIN depots d ON d.id = a.depot_id
        WHERE mo.starts_at >= ? AND mo.starts_at < ?
          AND mo.status IN ('done', 'scheduled', 'in_progress')
        GROUP BY d.code, mo.status
        """, (start_text, end_text))  # fmt: skip
    by_depot: dict[str, dict[str, int]] = {}
    for row in rows:
        entry = by_depot.setdefault(
            str(row["depot_code"]),
            {"done_cents": 0, "done_orders": 0, "committed_cents": 0, "committed_orders": 0},
        )
        prefix = "done" if row["status"] == "done" else "committed"
        entry[f"{prefix}_cents"] += int(row["cost_cents"])
        entry[f"{prefix}_orders"] += int(row["order_count"])
    return by_depot


def writeoffs(store: Store, start_text: str, end_text: str) -> tuple[int, int]:
    row = store.fetch_one(
        """
        SELECT COALESCE(SUM(amount_cents), 0) AS total_cents, COUNT(*) AS writeoff_count
        FROM payments WHERE kind = 'writeoff' AND created_at >= ? AND created_at < ?
        """, (start_text, end_text))  # fmt: skip
    return (int(row["total_cents"]), int(row["writeoff_count"])) if row else (0, 0)


def fleet(
    store: Store, start: datetime, end: datetime, life_years: int
) -> dict[str, dict[str, Any]]:
    """Homed fleet, exposure, depreciation and booked time by depot."""
    assets = store.fetch_all(
        """
        SELECT a.id AS asset_id, a.status AS status, a.replacement_cents AS replacement_cents,
               a.created_at AS created_at, d.code AS depot_code
        FROM assets a JOIN depots d ON d.id = a.depot_id ORDER BY a.id
        """, ())  # fmt: skip
    by_depot: dict[str, dict[str, Any]] = {}
    rentable: dict[int, tuple[str, datetime]] = {}
    for row in assets:
        code = str(row["depot_code"])
        entry = by_depot.setdefault(code, {
            "asset_count": 0, "replacement_cents": 0, "excluded_count": 0,
            "excluded_cents": 0, "exposure_seconds": 0, "booked_seconds": 0,
            "wear_numerator": 0,
        })  # fmt: skip
        replacement = int(row["replacement_cents"])
        if str(row["status"]) not in RENTABLE:
            entry["excluded_count"] += 1
            entry["excluded_cents"] += replacement
            continue
        created = parse_instant(str(row["created_at"]), field="created_at")
        entry["asset_count"] += 1
        entry["replacement_cents"] += replacement
        exposure = max(0, int((end - max(start, created)).total_seconds()))
        entry["exposure_seconds"] += exposure
        entry["wear_numerator"] += replacement * exposure
        rentable[int(row["asset_id"])] = (code, created)
    lines = store.fetch_all(
        """
        SELECT rl.asset_id AS asset_id, r.starts_at AS starts_at, r.ends_at AS ends_at
        FROM reservation_lines rl JOIN reservations r ON r.id = rl.reservation_id
        WHERE r.status IN ('confirmed', 'fulfilled') AND r.starts_at < ? AND r.ends_at > ?
        ORDER BY rl.asset_id, r.starts_at, r.ends_at
        """, (format_instant(end), format_instant(start)))  # fmt: skip
    merged: dict[int, list[tuple[datetime, datetime]]] = {}
    for row in lines:
        asset_id = int(row["asset_id"])
        home = rentable.get(asset_id)
        if home is None:
            continue
        low = max(start, home[1], parse_instant(str(row["starts_at"]), field="starts_at"))
        high = min(end, parse_instant(str(row["ends_at"]), field="ends_at"))
        if high <= low:
            continue
        spans = merged.setdefault(asset_id, [])
        if spans and low <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], high))
        else:
            spans.append((low, high))
    for asset_id, spans in merged.items():
        by_depot[rentable[asset_id][0]]["booked_seconds"] += sum(
            int((high - low).total_seconds()) for low, high in spans
        )
    life_seconds = life_years * 365 * DAY
    for entry in by_depot.values():
        entry["depreciation_cents"] = round_half_up(
            Fraction(int(entry.pop("wear_numerator")), life_seconds)
        )
    return by_depot


EMPTY_MAINTENANCE = {
    "done_cents": 0,
    "done_orders": 0,
    "committed_cents": 0,
    "committed_orders": 0,
}
EMPTY_FLEET: dict[str, Any] = {
    "asset_count": 0, "replacement_cents": 0, "excluded_count": 0, "excluded_cents": 0,
    "exposure_seconds": 0, "booked_seconds": 0, "depreciation_cents": 0,
}  # fmt: skip


def window_rows(
    store: Store, start: datetime, end: datetime, life_years: int
) -> dict[str, dict[str, Any]]:
    """Raw per-depot figures for one window, unattributed included."""
    breakdown = revenue_by_category.revenue_breakdown(store, start, end)
    start_text, end_text = format_instant(start), format_instant(end)
    upkeep = maintenance(store, start_text, end_text)
    writeoff_cents, writeoff_count = writeoffs(store, start_text, end_text)
    homed = fleet(store, start, end, life_years)
    rows: dict[str, dict[str, Any]] = {}
    for row in breakdown["by_depot"]:
        code = str(row["depot_code"])
        rows[code] = {
            "depot_code": code, "name": str(row["name"]), "active": row["active"],
            "gross_cents": int(row["gross_cents"]), "credits_cents": int(row["credits_cents"]),
            "net_cents": int(row["total_cents"]), "charge_count": int(row["charge_count"]),
            "rental_count": int(row["rental_count"]),
            "maintenance": upkeep.get(code, EMPTY_MAINTENANCE),
            "fleet": homed.get(code, EMPTY_FLEET),
            "writeoff_cents": writeoff_cents if code == UNATTRIBUTED else 0,
            "writeoff_count": writeoff_count if code == UNATTRIBUTED else 0,
        }  # fmt: skip
    if writeoff_cents > 0 and UNATTRIBUTED not in rows:
        rows[UNATTRIBUTED] = {
            "depot_code": UNATTRIBUTED, "name": "Unattributed", "active": None,
            "gross_cents": 0, "credits_cents": 0, "net_cents": 0,
            "charge_count": 0, "rental_count": 0,
            "maintenance": EMPTY_MAINTENANCE, "fleet": EMPTY_FLEET,
            "writeoff_cents": writeoff_cents, "writeoff_count": writeoff_count,
        }  # fmt: skip
    return rows


def economic(raw: Mapping[str, Any]) -> int:
    return (
        int(raw["net_cents"])
        - int(raw["maintenance"]["done_cents"])
        - int(raw["writeoff_cents"])
        - int(raw["fleet"]["depreciation_cents"])
    )
