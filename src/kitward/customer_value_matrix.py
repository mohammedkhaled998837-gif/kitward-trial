"""Customer value matrix: lifetime value band by recent trend.

Every customer who has completed at least one rental by ``as_of`` is
placed in one cell of a three-by-four matrix. The row is a value
band from the customer's share of rated lifetime value, where value
is net charges of every kind recorded at or before ``as_of`` on
rentals checked out by then — exactly as RFM segments and lifetime
value measure spend, so credits reduce it and deposit custody and
payments never count:

- ``high``: at least a tenth of rated value;
- ``medium``: at least a fiftieth (two percent);
- ``low``: below that, including zero and negative value.

Shares divide by rated value only; when it is not positive every
rated customer reads ``low`` and shares are ``None``. Band decisions
use exact fractions, so exactly a tenth is ``high``.

The column is a trend from billed value in two trailing windows,
recent ``(as_of - 365 days, as_of]`` against prior
``(as_of - 730 days, as_of - 365 days]``, judged by charge creation:

- ``new``: the first completed checkout is inside the recent window,
  so there is no prior year to grow from;
- ``growing``: recent value beats a positive prior year by at least
  a tenth, or a positive recent year follows a non-positive prior
  year (a restart);
- ``declining``: recent value falls at least a tenth below a
  positive prior year, or neither year billed anything positive;
- ``stable``: everything else, within a tenth either way.

Growth percent reads ``None`` when the prior year is not positive.
Each cell carries a plain action label (``stars``, ``core``,
``protect``, ``rising`` and so on), and the raw figures ride beside
it so every placement can be audited.

Balance is value less cash collected (payments less ordinary
refunds) less write-offs; a deposit refund is custody returning.
Friction is net late, damage and cleaning charges, beside value.
No completed rental by ``as_of`` means unrated, listed last with no
band, trend or cell. Customers registered after ``as_of`` are
excluded and counted. Blocked customers are placed and flagged.
The report is read-only.
"""

from __future__ import annotations

from typing import Any

from kitward.customer_segments_support import customer_rows_fn as _customer_rows_fn
from kitward.customer_value_matrix_entry import cell_summary as _cell_summary
from kitward.customer_value_matrix_entry import customer_rows as _rows
from kitward.customer_value_matrix_history import history as _history
from kitward.customer_value_matrix_support import BANDS as _BANDS
from kitward.customer_value_matrix_support import YEAR as _YEAR
from kitward.customer_value_matrix_support import Instant
from kitward.customer_value_matrix_support import checked_limit as _checked_limit
from kitward.customer_value_matrix_support import evaluation_instant as _evaluation_instant
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "customer_value_cell",
    "value_matrix_report",
    "value_matrix_rows",
]


def value_matrix_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read-only customer value matrix at ``as_of``.

    Rated customers rank by lifetime value, then code, with unrated
    customers last; ``limit`` caps that list only, while cells and
    totals always cover everyone. ``matrix`` nests the twelve cells
    by value band, ``cells`` lists them flat in band-then-trend
    order, both zero-filled. ``as_of`` is an aware datetime or
    ISO-8601 text with an explicit offset; fractional seconds are
    refused (``bad_time``) rather than truncated.
    """
    checked_limit = _checked_limit(limit)
    moment = _evaluation_instant(as_of)
    as_of_text = format_instant(moment)
    history = _history(
        store,
        as_of_text,
        format_instant(moment - _YEAR),
        format_instant(moment - 2 * _YEAR),
    )
    excluded = store.fetch_one(
        "SELECT COUNT(*) AS n FROM customers WHERE created_at > ?", (as_of_text,)
    )
    rows = _rows(history, moment)
    rated = [row for row in rows if row["rated"]]
    rated_total = sum(int(row["value_cents"]) for row in rated)
    cells = _cell_summary(rows, rated_total)
    by_cell = {str(cell["cell"]): cell for cell in cells}
    return {
        "as_of": as_of_text,
        "recent_window": {
            "starts_after": format_instant(moment - _YEAR),
            "ends_at": as_of_text,
        },
        "prior_window": {
            "starts_after": format_instant(moment - 2 * _YEAR),
            "ends_at": format_instant(moment - _YEAR),
        },
        "thresholds": {
            "high_value_cents": (-(-rated_total // 10) if rated_total > 0 else None),
            "medium_value_cents": (-(-rated_total // 50) if rated_total > 0 else None),
        },
        "customers": rows[:checked_limit] if checked_limit is not None else rows,
        "cells": cells,
        "matrix": {band: [cell for cell in cells if cell["value_band"] == band] for band in _BANDS},
        "totals": {
            "customer_count": len(rows),
            "rated_customer_count": len(rated),
            "unrated_customer_count": len(rows) - len(rated),
            "excluded_registered_after_count": int(excluded["n"]) if excluded else 0,
            "completed_rentals": sum(int(row["completed_rentals"]) for row in rows),
            "rated_value_cents": rated_total,
            "value_cents": sum(int(row["value_cents"]) for row in rows),
            "recent_cents": sum(int(row["recent_cents"]) for row in rated),
            "prior_cents": sum(int(row["prior_cents"]) for row in rated),
            "balance_cents": sum(int(row["balance_cents"]) for row in rated),
            "friction_cents": sum(int(row["friction_cents"]) for row in rated),
            "stars_value_cents": int(by_cell["stars"]["value_cents"]),
            "protect_value_cents": int(by_cell["protect"]["value_cents"]),
            "declining_value_cents": sum(
                int(cell["value_cents"]) for cell in cells if cell["trend"] == "declining"
            ),
            "cell_counts": {str(cell["cell"]): int(cell["customer_count"]) for cell in cells},
        },
    }


def customer_value_cell(
    store: Store,
    customer_code: str,
    *,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """One customer's matrix placement, keeping its rated rank.

    An unknown code is ``customer_not_found``; a customer registered
    after ``as_of`` is ``bad_time``, because that day's matrix cannot
    place someone who did not exist yet.
    """
    code = require_code(customer_code, field="customer code")
    moment = _evaluation_instant(as_of)
    known = store.fetch_one("SELECT created_at FROM customers WHERE code = ?", (code,))
    if known is None:
        raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")
    if str(known["created_at"]) > format_instant(moment):
        raise ValidationError(f"customer {code!r} was registered after as_of", code="bad_time")
    report = value_matrix_report(store, as_of=moment)
    for row in report["customers"]:
        if row["customer_code"] == code:
            return {"as_of": report["as_of"], **row}
    raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")


value_matrix_rows = _customer_rows_fn(
    "cell",
    "value_matrix_report",
    "rank customer_code name blocked value_band trend cell value_cents "
    "value_share_percent recent_cents prior_cents growth_percent completed_rentals "
    "balance_cents friction_cents friction_percent",
)
