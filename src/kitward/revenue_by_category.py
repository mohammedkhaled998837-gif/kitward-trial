"""Revenue split by category, depot and month, reconciling exactly.

The report is read-only and uses a half-open window
``[starts_at, ends_at)``. A charge belongs to the window -- and to the
UTC calendar month -- in which it was created, matching
:func:`kitward.reports.revenue`, so every view here reconciles
cent-for-cent with that report's window total and depot figures.

A charge belongs to a rental, and a rental may span assets from
several categories and depots. Following the established revenue
rule, the charge is split evenly across the rental's reservation
lines: each line receives the truncating integer-division share, and
the remainder cents (which carry the sign of the charge, so negative
adjustment charges split exactly too) go to the first line ordered by
depot code then asset code. Each line's share is then attributed to
that asset's category, its home depot, the charge's month and the
charge's kind. A charge whose rental has no lines at all is
attributed to ``unattributed`` for both category and depot rather
than dropped, so the total still reconciles; the unattributed row
appears only when it actually holds charges.

Money is exact integer cents. Positive charges are gross billed
revenue; negative charges are credits (for example a delivery
reversal or a damage credit), reported as a positive magnitude.
``total_cents`` is gross less credits in every bucket.

Every registered category and depot appears, zero-filled, including
inactive depots and categories with no activity in the window, and
every UTC month intersecting the window appears, zero-filled, with
its clipped bounds. Category and depot rows rank by total
descending, then code, so ties are deterministic; months are
chronological and kinds follow the ledger's fixed order.

``charge_count`` and ``rental_count`` count distinct charges and
rentals touching a bucket. A multi-category rental therefore counts
once in each category it touches, so those counts can sum to more
than the headline counts across categories or depots; across months
and kinds they sum exactly. ``share_percent`` is a bucket's share of
the window total, two decimals half-up, and is ``None`` when the
window total is not positive, because a share of zero or negative
revenue is not a meaningful percentage. Rounded shares may sum to
99.99 or 100.01 while the cents reconcile exactly.

The ``cells`` list carries every category-by-depot-by-month
combination that holds at least one charge, so any cross-view can be
rebuilt from it. Asset category and depot are the register's current
values: the schema keeps no history of either, so reclassifying an
asset or moving its home depot also moves its past revenue in this
report. That limit is stated rather than papered over.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.revenue_by_category_cohort import load as _load
from kitward.revenue_by_category_support import CHARGE_KINDS as _CHARGE_KINDS
from kitward.revenue_by_category_support import UNATTRIBUTED as _UNATTRIBUTED
from kitward.revenue_by_category_support import Bucket as _Bucket
from kitward.revenue_by_category_support import Instant
from kitward.revenue_by_category_support import moment as _moment
from kitward.revenue_by_category_support import months as _months
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.validation import require_code

__all__ = ["Instant", "category_revenue", "revenue_breakdown", "revenue_rows"]


def revenue_breakdown(store: Store, starts_at: Instant, ends_at: Instant) -> dict[str, Any]:
    """Window revenue by category, depot, month and kind.

    Read-only. See the module docstring for the split rule, the
    counting rules and the register-history limit. Every view sums
    back to ``totals.total_cents`` exactly.
    """
    start = _moment(starts_at, field="starts_at")
    end = _moment(ends_at, field="ends_at")
    require_window(start, end)
    months = _months(start, end)
    start_text, end_text = format_instant(start), format_instant(end)
    month_keys = [key for key, _, _ in months]

    cohort = _load(store, start_text, end_text, month_keys)
    categories = cohort.categories
    depots = cohort.depots
    totals = cohort.totals
    by_category = cohort.by_category
    by_depot = cohort.by_depot
    by_month = cohort.by_month
    by_kind = cohort.by_kind
    category_kind = cohort.category_kind
    category_depot = cohort.category_depot
    category_month = cohort.category_month
    depot_kind = cohort.depot_kind
    depot_month = cohort.depot_month
    month_kind = cohort.month_kind
    cells = cohort.cells
    category_codes = [row["code"] for row in categories]
    depot_codes = [row["code"] for row in depots]

    def bucket(table: dict[Any, _Bucket], key: Any) -> _Bucket:
        found = table.get(key)
        if found is None:
            found = table[key] = _Bucket()
        return found

    window_total = totals.total_cents
    category_names = {row["code"]: row["name"] for row in categories}
    depot_names = {row["code"]: row["name"] for row in depots}
    depot_active = {row["code"]: bool(row["active"]) for row in depots}
    shown_categories = category_codes + ([_UNATTRIBUTED] if _UNATTRIBUTED in by_category else [])
    shown_depots = depot_codes + ([_UNATTRIBUTED] if _UNATTRIBUTED in by_depot else [])

    def kind_rows(table: dict[tuple[str, str], _Bucket], key: str) -> list[dict[str, Any]]:
        return [
            {"kind": kind, **bucket(table, (key, kind)).figures(window_total)}
            for kind in _CHARGE_KINDS
        ]

    def ranked(codes: list[str], table: dict[str, _Bucket]) -> list[str]:
        return sorted(codes, key=lambda code: (-table[code].total_cents, code))

    category_rows = []
    for rank, code in enumerate(ranked(shown_categories, by_category), start=1):
        category_rows.append(
            {
                "rank": rank,
                "category_code": code,
                "name": category_names.get(code, "Unattributed"),
                **by_category[code].figures(window_total),
                "by_kind": kind_rows(category_kind, code),
                "by_depot": [
                    {
                        "depot_code": depot_code,
                        **bucket(category_depot, (code, depot_code)).figures(window_total),
                    }
                    for depot_code in shown_depots
                ],
                "by_month": [
                    {
                        "month": month,
                        **bucket(category_month, (code, month)).figures(window_total),
                    }
                    for month in month_keys
                ],
            }
        )
    depot_rows = []
    for rank, code in enumerate(ranked(shown_depots, by_depot), start=1):
        depot_rows.append(
            {
                "rank": rank,
                "depot_code": code,
                "name": depot_names.get(code, "Unattributed"),
                "active": depot_active.get(code),
                **by_depot[code].figures(window_total),
                "by_kind": kind_rows(depot_kind, code),
                "by_category": [
                    {
                        "category_code": category_code,
                        **bucket(category_depot, (category_code, code)).figures(window_total),
                    }
                    for category_code in shown_categories
                ],
                "by_month": [
                    {
                        "month": month,
                        **bucket(depot_month, (code, month)).figures(window_total),
                    }
                    for month in month_keys
                ],
            }
        )
    month_rows = [
        {
            "month": key,
            "starts_at": format_instant(month_start),
            "ends_at": format_instant(month_end),
            **by_month[key].figures(window_total),
            "by_kind": kind_rows(month_kind, key),
            "by_category": [
                {
                    "category_code": code,
                    **bucket(category_month, (code, key)).figures(window_total),
                }
                for code in shown_categories
            ],
            "by_depot": [
                {
                    "depot_code": code,
                    **bucket(depot_month, (code, key)).figures(window_total),
                }
                for code in shown_depots
            ],
        }
        for key, month_start, month_end in months
    ]
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "totals": {
            **totals.figures(window_total),
            "unattributed_cents": (
                by_category[_UNATTRIBUTED].total_cents if _UNATTRIBUTED in by_category else 0
            ),
            "category_count": len(category_codes),
            "depot_count": len(depot_codes),
            "month_count": len(month_keys),
        },
        "by_category": category_rows,
        "by_depot": depot_rows,
        "by_month": month_rows,
        "by_kind": [
            {"kind": kind, **by_kind[kind].figures(window_total)} for kind in _CHARGE_KINDS
        ],
        "cells": [
            {
                "category_code": category_code,
                "depot_code": depot_code,
                "month": month,
                **cell.figures(window_total),
            }
            for (category_code, depot_code, month), cell in sorted(cells.items())
        ],
    }


def category_revenue(
    store: Store, category_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One category's row from :func:`revenue_breakdown`, with the window.

    An unknown category is ``category_not_found``, never a zero-filled
    row: a mistyped code must not read as a quiet category.
    """
    code = require_code(category_code, field="category_code")
    report = revenue_breakdown(store, starts_at, ends_at)
    for row in report["by_category"]:
        if row["category_code"] == code:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                **row,
            }
    raise NotFoundError(f"category {code} not found", code="category_not_found")


def revenue_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a breakdown to one row per category-by-depot-by-month cell.

    Refuses mappings that did not come from :func:`revenue_breakdown`,
    so a hand-built dict cannot be rendered as if it were measured.
    """
    cells = report.get("cells") if isinstance(report, Mapping) else None
    if not isinstance(cells, list) or not all(
        isinstance(row, Mapping)
        and "category_code" in row
        and "depot_code" in row
        and "month" in row
        and "total_cents" in row
        for row in cells
    ):
        raise ValidationError("report did not come from revenue_breakdown", code="bad_report")
    return [dict(row) for row in cells]
