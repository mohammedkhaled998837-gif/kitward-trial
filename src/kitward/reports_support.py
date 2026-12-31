"""Shared support for the operational reports in :mod:`kitward.reports`.

Window validation (instants may be aware datetimes or ISO-8601 text with
an explicit offset; windows are half-open ``[starts_at, ends_at)``), the
depot charge split the revenue and depot-profit reports share, and the
entry-list check every report's flat-rows function applies before it
renders a mapping it did not produce.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import Instant as Instant
from kitward.timeparse import aware_instant, format_instant, require_window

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


def checked_report_entries(
    report: object,
    collection: str,
    message: str,
    required_keys: tuple[str, ...] = (),
    *,
    mapping_keys: tuple[str, ...] = (),
    list_keys: tuple[str, ...] = (),
) -> list[Mapping[str, Any]]:
    """The entries of one report collection, foreign mappings refused.

    A report is recognised by its ``collection`` list whose entries are
    mappings carrying every ``required_keys`` entry, a mapping at each
    ``mapping_keys`` entry, and a list at each ``list_keys`` entry;
    anything else is refused ``bad_report`` with the caller's
    ``message``, so a hand-built dict is never rendered as if it were
    measured.
    """
    entries = report.get(collection) if isinstance(report, Mapping) else None
    if not isinstance(entries, list) or any(
        not isinstance(entry, Mapping)
        or any(key not in entry for key in required_keys)
        or any(not isinstance(entry.get(key), Mapping) for key in mapping_keys)
        or any(not isinstance(entry.get(key), list) for key in list_keys)
        for entry in entries
    ):
        raise ValidationError(message, code="bad_report")
    return entries


def instant_text(value: Instant, *, field: str) -> tuple[datetime, str]:
    moment = aware_instant(value, field=field, fractional="keep")
    return moment, format_instant(moment)


def window(starts_at: Instant, ends_at: Instant) -> tuple[str, str, int]:
    start, start_text = instant_text(starts_at, field="starts_at")
    end, end_text = instant_text(ends_at, field="ends_at")
    require_window(start, end)
    return start_text, end_text, int((end - start).total_seconds())


def checked_window_pair(
    starts_at: Any,
    ends_at: Any,
    checker: Callable[..., datetime],
    *,
    starts_field: str = "starts_at",
    ends_field: str = "ends_at",
    window_field: str = "window",
    refusal: str | None = None,
) -> tuple[datetime, datetime]:
    """Parse both window bounds with the caller's checker, end after start.

    Each bound keeps the caller's own instant law (fractional seconds,
    naive text, stored markers) through ``checker``; only the pairing
    and the order check are shared. ``refusal`` keeps a caller's own
    bad-window wording; without it ``require_window`` names
    ``window_field`` and both instants.
    """
    start = checker(starts_at, field=starts_field)
    end = checker(ends_at, field=ends_field)
    if refusal is not None:
        if end <= start:
            raise ValidationError(refusal, code="bad_window")
    else:
        require_window(start, end, field=window_field)
    return start, end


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
