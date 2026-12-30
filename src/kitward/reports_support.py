"""Shared support for the operational reports in :mod:`kitward.reports`.

Window validation (instants may be aware datetimes or ISO-8601 text with
an explicit offset; windows are half-open ``[starts_at, ends_at)``) and
the depot charge split the revenue and depot-profit reports share.
"""

from __future__ import annotations

from datetime import datetime

from kitward.store import Store
from kitward.timeparse import aware_instant, format_instant, require_window

Instant = datetime | str

# Money columns of a depot-profit row, in report order; the totals row
# sums exactly these, so a column can never be added to one and missed
# from the other.
PROFIT_COLUMNS = (
    "gross_revenue_cents",
    "delivery_reversals_cents",
    "delivery_fees_net_cents",
    "revenue_cents",
    "maintenance_cost_cents",
    "profit_cents",
)


def instant_text(value: Instant, *, field: str) -> tuple[datetime, str]:
    moment = aware_instant(value, field=field, fractional="keep")
    return moment, format_instant(moment)


def window(starts_at: Instant, ends_at: Instant) -> tuple[str, str, int]:
    start, start_text = instant_text(starts_at, field="starts_at")
    end, end_text = instant_text(ends_at, field="ends_at")
    require_window(start, end)
    return start_text, end_text, int((end - start).total_seconds())


def depot_charge_totals(
    store: Store, start_text: str, end_text: str, mode: str = "all"
) -> dict[str, int]:
    """Window charges split by depot; see :func:`kitward.reports.revenue`.

    ``mode`` selects a charge subset: all charges, ``gross`` of delivery
    reversals, ``delivery_reversals`` only, or ``delivery_net`` fees. It
    is bound as a parameter, never interpolated into the SQL text.
    """
    rows = store.fetch_all(
        """
        WITH window_charges AS (
            SELECT id, amount_cents, reservation_id
            FROM (
                SELECT c.id AS id,
                       c.amount_cents AS amount_cents,
                       rt.reservation_id AS reservation_id,
                       c.kind = 'delivery' AS is_delivery,
                       c.kind = 'delivery' AND c.amount_cents < 0
                           AS is_delivery_reversal
                FROM charges c
                JOIN rentals rt ON rt.id = c.rental_id
                WHERE c.created_at >= ? AND c.created_at < ?
            )
            WHERE ? = 'all'
               OR (? = 'gross' AND NOT is_delivery_reversal)
               OR (? = 'delivery_reversals' AND is_delivery_reversal)
               OR (? = 'delivery_net' AND is_delivery)
        ),
        line_counts AS (
            SELECT wc.id AS charge_id, COUNT(rl.asset_id) AS line_count
            FROM window_charges wc
            LEFT JOIN reservation_lines rl ON rl.reservation_id = wc.reservation_id
            GROUP BY wc.id
        ),
        first_lines AS (
            SELECT reservation_id, depot_id
            FROM (
                SELECT rl.reservation_id AS reservation_id,
                       a.depot_id AS depot_id,
                       ROW_NUMBER() OVER (
                           PARTITION BY rl.reservation_id
                           ORDER BY d.code, a.code
                       ) AS position
                FROM reservation_lines rl
                JOIN (SELECT DISTINCT reservation_id FROM window_charges) wc
                  ON wc.reservation_id = rl.reservation_id
                JOIN assets a ON a.id = rl.asset_id
                JOIN depots d ON d.id = a.depot_id
            )
            WHERE position = 1
        ),
        depot_lines AS (
            SELECT wc.id AS charge_id,
                   wc.amount_cents AS amount_cents,
                   lc.line_count AS line_count,
                   a.depot_id AS depot_id,
                   d.code AS depot_code,
                   fl.depot_id AS first_depot_id,
                   COUNT(*) AS depot_line_count
            FROM window_charges wc
            JOIN line_counts lc ON lc.charge_id = wc.id
            LEFT JOIN reservation_lines rl ON rl.reservation_id = wc.reservation_id
            LEFT JOIN assets a ON a.id = rl.asset_id
            LEFT JOIN depots d ON d.id = a.depot_id
            LEFT JOIN first_lines fl ON fl.reservation_id = wc.reservation_id
            GROUP BY wc.id, wc.amount_cents, lc.line_count,
                     a.depot_id, d.code, fl.depot_id
        )
        SELECT COALESCE(depot_code, 'unattributed') AS depot_code,
               SUM(
                   CASE WHEN line_count = 0 THEN amount_cents
                        ELSE (amount_cents / line_count) * depot_line_count
                             + CASE WHEN depot_id = first_depot_id
                                    THEN amount_cents
                                         - (amount_cents / line_count) * line_count
                                    ELSE 0 END
                   END
               ) AS total_cents
        FROM depot_lines
        GROUP BY depot_code
        ORDER BY depot_code
        """,
        (start_text, end_text, mode, mode, mode, mode),
    )
    return {row["depot_code"]: int(row["total_cents"]) for row in rows}
