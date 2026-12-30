"""Margin analysis: current window against the prior equal window.

Read-only. The current window is half-open ``[starts_at, ends_at)``
and the comparison window is the equally long window immediately
before it. Margin is the recorded operating margin in exact cents:
gross billed revenue less credits is net revenue; less done
maintenance starting in the window is gross profit; less write-offs
recorded in the window is operating profit. Recognition matches
:mod:`kitward.profit_waterfall` and revenue comes from
:func:`kitward.revenue_by_category.revenue_breakdown`, so every view
reconciles cent-for-cent with that report. Procurement (capital)
and deposits (custody) are never subtracted.

Write-offs name a customer, not an asset, so category/depot views
carry them on the ``unattributed`` row; segment rows reconcile to
the fleet figures exactly.

Scopes are judged against ``target_margin_percent`` — the shop's own
target, entered by the user; Kitward supplies none, so with no target
entered the target fields read as not set (``None``) and the band is
``target_not_set``. Judging is on the exact
fraction: target gap cents/points and the sensitivity pair (net
revenue needed at current costs; cost reduction needed at current
net) are exact. Margins/shares/growth are ``None`` over a
non-positive denominator; zero-to-zero change is 0.0, zero-to-
something is ``None``. Percentages are exact fractions at two
decimals, half away from zero. Category/depot are current register
values, as in the breakdown underneath.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from kitward import revenue_by_category
from kitward.errors import NotFoundError, ValidationError
from kitward.margin_analysis_figures import comparison as _comparison
from kitward.margin_analysis_figures import figures as _figures
from kitward.margin_analysis_figures import sensitivity as _sensitivity
from kitward.margin_analysis_segments import segment_rows as _segment_rows
from kitward.store import Store
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import moment as _moment
from kitward.validation import checked_range as _checked
from kitward.validation import require_code

Instant = datetime | str

__all__ = [
    "Instant",
    "category_margin",
    "margin_analysis_report",
    "margin_rows",
]


def _maintenance(store: Store, prior_start: str, start: str, end: str) -> dict[str, dict[str, int]]:
    """Done maintenance by category, depot and month, both windows."""
    rows = store.fetch_all(
        "SELECT CASE WHEN mo.starts_at < ? THEN 'prior' ELSE 'current' END AS period,"
        " cat.code AS category_code, d.code AS depot_code,"
        " substr(mo.starts_at, 1, 7) AS month, SUM(mo.cost_cents) AS cost_cents,"
        " COUNT(*) AS order_count FROM maintenance_orders mo"
        " JOIN assets a ON a.id = mo.asset_id"
        " JOIN categories cat ON cat.id = a.category_id JOIN depots d ON d.id = a.depot_id"
        " WHERE mo.status = 'done' AND mo.starts_at >= ? AND mo.starts_at < ?"
        " GROUP BY period, cat.code, d.code, month",
        (start, prior_start, end),
    )
    keys = (
        "current_category",
        "prior_category",
        "current_depot",
        "prior_depot",
        "current_month",
        "current_total",
        "prior_total",
    )
    found: dict[str, dict[str, int]] = {key: {} for key in keys}
    for row in rows:
        period, cost = str(row["period"]), int(row["cost_cents"])
        for suffix, code in (("category", row["category_code"]), ("depot", row["depot_code"])):
            bucket = found[f"{period}_{suffix}"]
            bucket[str(code)] = bucket.get(str(code), 0) + cost
        if period == "current":
            month = str(row["month"])
            found["current_month"][month] = found["current_month"].get(month, 0) + cost
        total = found[f"{period}_total"]
        total["cents"] = total.get("cents", 0) + cost
        total["orders"] = total.get("orders", 0) + int(row["order_count"])
    return found


def _writeoffs(store: Store, prior_start: str, start: str, end: str) -> dict[str, dict[str, int]]:
    rows = store.fetch_all(
        "SELECT CASE WHEN created_at < ? THEN 'prior' ELSE 'current' END AS period,"
        " substr(created_at, 1, 7) AS month, SUM(amount_cents) AS total_cents,"
        " COUNT(*) AS writeoff_count FROM payments"
        " WHERE kind = 'writeoff' AND created_at >= ? AND created_at < ?"
        " GROUP BY period, month",
        (start, prior_start, end),
    )
    found: dict[str, dict[str, int]] = {"current_month": {}, "current_total": {}, "prior_total": {}}
    for row in rows:
        period, cents = str(row["period"]), int(row["total_cents"])
        if period == "current":
            month = str(row["month"])
            found["current_month"][month] = found["current_month"].get(month, 0) + cents
        total = found[f"{period}_total"]
        total["cents"] = total.get("cents", 0) + cents
        total["count"] = total.get("count", 0) + int(row["writeoff_count"])
    return found


def margin_analysis_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    target_margin_percent: int | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Margin analysis against the prior equal window. Read-only.

    Enter your own target margin; Kitward supplies none, so without
    ``target_margin_percent`` the target fields read as not set.
    ``limit`` caps the ranked category/depot lists only. Fractional
    seconds, offset-less tzinfo, reversed/empty windows and windows
    whose prior comparison starts before year 1 are refused.
    """
    target = (
        None
        if target_margin_percent is None
        else _checked(target_margin_percent, field="target_margin_percent", low=0, high=100)
    )
    checked_limit = _checked_limit(limit)
    start, end = _moment(starts_at, field="starts_at"), _moment(ends_at, field="ends_at")
    current = revenue_by_category.revenue_breakdown(store, start, end)
    try:
        prior_start = start - (end - start)
    except OverflowError:
        raise ValidationError("window has no prior comparison window", code="bad_window") from None
    prior = revenue_by_category.revenue_breakdown(store, prior_start, start)
    start_text, end_text = str(current["starts_at"]), str(current["ends_at"])
    prior_start_text = str(prior["starts_at"])
    maintenance = _maintenance(store, prior_start_text, start_text, end_text)
    writeoffs = _writeoffs(store, prior_start_text, start_text, end_text)
    current_writeoffs = writeoffs["current_total"].get("cents", 0)
    prior_writeoffs = writeoffs["prior_total"].get("cents", 0)
    figures = _figures(
        int(current["totals"]["gross_cents"]),
        int(current["totals"]["credits_cents"]),
        maintenance["current_total"].get("cents", 0),
        current_writeoffs,
        target,
    )
    prior_figures = _figures(
        int(prior["totals"]["gross_cents"]),
        int(prior["totals"]["credits_cents"]),
        maintenance["prior_total"].get("cents", 0),
        prior_writeoffs,
        target,
    )
    comparison = _comparison(figures, prior_figures)
    fleet_delta = int(comparison["operating_profit_delta_cents"])
    by_category = _segment_rows(
        current["by_category"],
        prior["by_category"],
        code_key="category_code",
        current_maintenance=maintenance["current_category"],
        prior_maintenance=maintenance["prior_category"],
        current_writeoffs=current_writeoffs,
        prior_writeoffs=prior_writeoffs,
        fleet_delta=fleet_delta,
        target=target,
    )
    by_depot = _segment_rows(
        current["by_depot"],
        prior["by_depot"],
        code_key="depot_code",
        current_maintenance=maintenance["current_depot"],
        prior_maintenance=maintenance["prior_depot"],
        current_writeoffs=current_writeoffs,
        prior_writeoffs=prior_writeoffs,
        fleet_delta=fleet_delta,
        target=target,
    )
    shown_categories = by_category if checked_limit is None else by_category[:checked_limit]
    shown_depots = by_depot if checked_limit is None else by_depot[:checked_limit]
    by_month = [
        {
            "month": str(row["month"]),
            "starts_at": row["starts_at"],
            "ends_at": row["ends_at"],
            **_figures(
                int(row["gross_cents"]),
                int(row["credits_cents"]),
                maintenance["current_month"].get(str(row["month"]), 0),
                writeoffs["current_month"].get(str(row["month"]), 0),
                target,
            ),
            "charge_count": int(row["charge_count"]),
            "rental_count": int(row["rental_count"]),
        }
        for row in current["by_month"]
    ]

    gross, net = int(figures["gross_billed_revenue_cents"]), int(figures["net_revenue_cents"])
    points = comparison["operating_margin_change_points"]
    flag_checks = (
        ("no_revenue", gross == 0),
        ("negative_net_revenue", net < 0),
        ("operating_loss", int(figures["operating_profit_cents"]) < 0),
        ("below_target", figures["target_met"] is False),
        ("credits_high", gross > 0 and int(figures["credits_cents"]) * 10 > gross),
        ("maintenance_heavy", net > 0 and int(figures["maintenance_cost_cents"]) * 4 > net),
        ("writeoffs_present", current_writeoffs > 0),
        ("margin_declining", isinstance(points, float) and points < 0),
        ("revenue_declining", int(comparison["net_revenue_delta_cents"]) < 0),
    )
    flags = [name for name, present in flag_checks if present]
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "prior_starts_at": prior_start_text,
        "prior_ends_at": start_text,
        "window_seconds": int((end - start) / timedelta(seconds=1)),
        "target_margin_percent": target,
        "band": figures["band"],
        "flags": flags,
        "totals": {
            **figures,
            "charge_count": int(current["totals"]["charge_count"]),
            "rental_count": int(current["totals"]["rental_count"]),
            "maintenance_orders": maintenance["current_total"].get("orders", 0),
            "writeoff_count": writeoffs["current_total"].get("count", 0),
            "category_count": int(current["totals"]["category_count"]),
            "depot_count": int(current["totals"]["depot_count"]),
            "month_count": int(current["totals"]["month_count"]),
        },
        "prior_totals": {
            **prior_figures,
            "charge_count": int(prior["totals"]["charge_count"]),
            "rental_count": int(prior["totals"]["rental_count"]),
            "maintenance_orders": maintenance["prior_total"].get("orders", 0),
            "writeoff_count": writeoffs["prior_total"].get("count", 0),
        },
        "comparison": comparison,
        "sensitivity": _sensitivity(figures, target),
        "by_category": shown_categories,
        "by_depot": shown_depots,
        "segments_truncated": len(shown_categories) < len(by_category)
        or len(shown_depots) < len(by_depot),
        "by_month": by_month,
    }


def category_margin(
    store: Store,
    category_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    target_margin_percent: int | None = None,
) -> dict[str, Any]:
    """One category's margin row, keeping its fleet rank.

    Unknown code is ``category_not_found``; ``unattributed`` answers
    only when it holds revenue or the window's write-offs.
    """
    code = require_code(category_code, field="category_code")
    report = margin_analysis_report(
        store, starts_at, ends_at, target_margin_percent=target_margin_percent
    )
    for row in report["by_category"]:
        if row["category_code"] == code:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "prior_starts_at": report["prior_starts_at"],
                "fleet_operating_margin_percent": report["totals"]["operating_margin_percent"],
                **row,
            }
    raise NotFoundError(f"no category with code {code!r}", code="category_not_found")


def margin_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a margin report to one row per category, refusing
    mappings that did not come from :func:`margin_analysis_report`."""
    rows = report.get("by_category") if isinstance(report, Mapping) else None
    if not isinstance(rows, list) or not all(
        isinstance(row, Mapping) and "category_code" in row and "operating_profit_cents" in row
        for row in rows
    ):
        raise ValidationError("report did not come from margin_analysis_report", code="bad_report")
    return [dict(row) for row in rows]
