"""Cohort loading for the customer discount trend report.

Per-customer monthly discount cells in scope, depth-band cells, and
the out-of-scope/window reconciliation totals. The whole booking
belongs to its customer, line-less included; depot/category scope
is judged by the first line (depot then asset code), current
register values.
"""

from __future__ import annotations

from typing import Any

from kitward.discount_effectiveness import _BANDS, _band
from kitward.pricing import GRACE
from kitward.scoped_trend_support import (
    finish_seen_counts,
    month_seen_sets,
    scoped_blank_month_fn,
    segments_by_month,
)
from kitward.store import Store
from kitward.timeparse import billable_days, parse_instant

SUM_KEYS = (
    "list_cents",
    "quoted_cents",
    "net_discount_cents",
    "gross_discount_cents",
    "gross_uplift_cents",
    "no_list_quoted_cents",
    "reservation_count",
    "discounted_count",
    "undiscounted_count",
    "premium_count",
    "no_list_count",
    "ever_confirmed_count",
    "cancelled_count",
    "line_count",
    "line_days",
)
BAND_SUM_KEYS = (
    "reservation_count",
    "list_cents",
    "quoted_cents",
    "net_discount_cents",
    "gross_discount_cents",
    "gross_uplift_cents",
)


blank_month = scoped_blank_month_fn(SUM_KEYS, ("asset_count",))


def blank_band(band: str) -> dict[str, Any]:
    return {"band": band, **dict.fromkeys(BAND_SUM_KEYS, 0)}


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
    category: str | None,
) -> dict[str, Any]:
    """Per-customer monthly discount cells in scope, plus reconciliation."""
    blank = segments_by_month(segments)
    reservations = store.fetch_all(
        """
        SELECT r.id, r.customer_id, r.status, r.starts_at, r.ends_at,
               r.quoted_cents, substr(r.created_at, 1, 7) AS month,
               EXISTS (SELECT 1 FROM rentals rt WHERE rt.reservation_id = r.id)
                   AS has_rental,
               EXISTS (SELECT 1 FROM audit_log a WHERE a.entity = 'reservation'
                   AND a.action = 'reservation.confirmed' AND a.entity_id = r.id)
                   AS confirmed_audit
        FROM reservations r
        WHERE r.created_at >= ? AND r.created_at < ?
        ORDER BY r.id
        """,
        (start_text, end_text),
    )
    lines_by: dict[int, list[Any]] = {}
    if reservations:
        marks = ", ".join("?" for _ in reservations)
        for row in store.fetch_all(
            "SELECT l.reservation_id, l.asset_id, l.daily_rate_cents, "  # noqa: S608
            "d.code AS depot_code, c.code AS category_code "
            "FROM reservation_lines l JOIN assets a ON a.id = l.asset_id "
            "JOIN depots d ON d.id = a.depot_id "
            "JOIN categories c ON c.id = a.category_id "
            f"WHERE l.reservation_id IN ({marks}) ORDER BY d.code, a.code",
            tuple(int(row["id"]) for row in reservations),
        ):
            lines_by.setdefault(int(row["reservation_id"]), []).append(row)
    cells: dict[tuple[int, str], dict[str, Any]] = {}
    bands: dict[int, dict[str, dict[str, Any]]] = {}
    assets_seen: dict[tuple[int, str], set[int]] = {}
    scope_by_month = month_seen_sets(blank)
    outside, window = dict.fromkeys(SUM_KEYS, 0), dict.fromkeys(SUM_KEYS, 0)
    for row in reservations:
        customer_id, month = int(row["customer_id"]), str(row["month"])
        own = lines_by.get(int(row["id"]), [])
        starts = parse_instant(str(row["starts_at"]), field="starts_at")
        ends = parse_instant(str(row["ends_at"]), field="ends_at")
        days = billable_days(starts, ends, grace=GRACE)
        list_cents = sum(int(line["daily_rate_cents"]) for line in own) * days
        quoted = int(row["quoted_cents"])
        discount = list_cents - quoted
        band = _band(list_cents, discount)
        figures = dict.fromkeys(SUM_KEYS, 0)
        figures.update(
            list_cents=list_cents,
            quoted_cents=quoted,
            net_discount_cents=discount,
            gross_discount_cents=max(discount, 0),
            gross_uplift_cents=max(-discount, 0) if band == "premium" else 0,
            no_list_quoted_cents=quoted if band == "no_list" else 0,
            reservation_count=1,
            discounted_count=int(band in ("shallow", "standard", "deep", "extreme")),
            undiscounted_count=int(band == "none"),
            premium_count=int(band == "premium"),
            no_list_count=int(band == "no_list"),
            ever_confirmed_count=int(
                bool(row["confirmed_audit"])
                or str(row["status"]) in ("confirmed", "fulfilled")
                or bool(row["has_rental"])
            ),
            cancelled_count=int(str(row["status"]) in ("cancelled", "expired")),
            line_count=len(own),
            line_days=days * len(own),
        )
        for key in SUM_KEYS:
            window[key] += figures[key]
        home = (str(own[0]["depot_code"]), str(own[0]["category_code"])) if own else None
        in_scope = not (
            (depot is not None and (home is None or home[0] != depot))
            or (category is not None and (home is None or home[1] != category))
        )
        if not in_scope:
            for key in SUM_KEYS:
                outside[key] += figures[key]
            continue
        cell = cells.setdefault((customer_id, month), blank_month(blank[month]))
        for key in SUM_KEYS:
            cell[key] += figures[key]
        assets_seen.setdefault((customer_id, month), set()).update(
            int(line["asset_id"]) for line in own
        )
        scope_by_month[month].add(customer_id)
        by_band = bands.setdefault(customer_id, {name: blank_band(name) for name in _BANDS})
        entry = by_band[band]
        for key in BAND_SUM_KEYS:
            entry[key] += figures[key]
    finish_seen_counts(cells, {"asset_count": assets_seen})
    return dict(
        monthly=cells,
        bands=bands,
        scope_by_month=scope_by_month,
        outside=outside,
        window=window,
    )
