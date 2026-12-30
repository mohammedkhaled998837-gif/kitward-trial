"""Working capital: what customers owe, what is owed back, and the gap.

Read-only, judged at ``as_of`` and reconstructed from recording
times: charges and payments recorded at or before ``as_of`` count,
later rows are invisible, and a deposit counts from its rental's
checkout less deposit refunds recorded by then. A past instant
therefore reproduces that day's position exactly.

Receivables are the sum of positive customer balances (charges
less settlements, exactly as
:func:`kitward.reports.customer_balances` defines them; deposit
money is never settlement); customer credit is the magnitude of
negative balances. Deposit custody -- deposits held less deposit
refunds (the ``deposit refund`` marker, case-insensitive) -- is
the customer's money in the till: a current liability, never
revenue and never netted against receivables in the headlines.
Refunds exceeding deposits held (direct database writes only) are
shown as an over-refunded asset rather than clamped away.
Operating current assets are receivables plus over-refunded
custody; liabilities are customer credit plus custody held;
``current_ratio`` is ``None`` with no liabilities rather than an
invented infinity.

Purchase orders sit beside the operating position, not inside
it: the ledger records no vendor payments, so whether a received
order was paid is unknown. Received value and unreceived
commitments are stated separately, with working capital after
each; draft/cancelled orders are memo counts, and an order with
no ``ordered_at`` is counted undated, never guessed.

``days_sales_outstanding`` is receivables times ``trailing_days``
over trailing net billed revenue, ``None`` when that billing is
not positive -- a stock-over-flow average, not an invoice age.
The trend repeats the operating snapshot at recent month-ends
plus ``as_of`` itself; purchase obligations are excluded there
because received quantities cannot be rewound. Money is exact
integer cents; ratios are exact fractions shown two decimals
half-up, banding on the exact value. Fleet replacement value is
fixed capital and deliberately absent, as is any bank balance,
which the ledger does not know.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_int_between as _checked_int
from kitward.trend_support import floor_percent as _percent
from kitward.working_capital_position import Position as _Position
from kitward.working_capital_position import events as _events
from kitward.working_capital_position import month_ends as _month_ends
from kitward.working_capital_position import purchase_obligations as _purchase_obligations
from kitward.working_capital_support import Instant
from kitward.working_capital_support import band as _band
from kitward.working_capital_support import moment as _moment
from kitward.working_capital_support import ratio as _ratio
from kitward.working_capital_support import two_decimals as _two_decimals

__all__ = [
    "Instant",
    "working_capital_report",
    "working_capital_rows",
]

_DAY = timedelta(days=1)


def working_capital_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    trailing_days: int = 365,
    months: int = 12,
    limit: int | None = None,
) -> dict[str, Any]:
    """Operating working capital at ``as_of``, exact cents, read-only.

    ``trailing_days`` 1-3650, ``months`` 1-36, ``limit`` 1-1000
    (caps the customer list only). Fractional/naive ``as_of`` is
    ``bad_time``; absurd counts are ``bad_int``, never rendered.
    """
    moment = _moment(as_of)
    trailing_days = _checked_int(trailing_days, field="trailing_days", minimum=1, maximum=3650)
    months = _checked_int(months, field="months", minimum=1, maximum=36)
    if limit is not None:
        limit = _checked_int(limit, field="limit", minimum=1, maximum=1000)

    customers = store.fetch_all(
        "SELECT id, code, name, blocked, credit_limit_cents FROM customers ORDER BY code"
    )
    customer_ids = [int(row["id"]) for row in customers]
    events = _events(store, moment)

    position = _Position(customer_ids)
    for _instant, customer_id, kind, cents in events:
        target = position.balance if kind == "balance" else position.custody
        target[customer_id] = target.get(customer_id, 0) + cents
    figures = position.figures()

    trailing_start = moment - trailing_days * _DAY
    trailing = store.fetch_one(
        """
        SELECT COALESCE(SUM(CASE WHEN amount_cents > 0
                                 THEN amount_cents ELSE 0 END), 0) AS gross,
               COALESCE(SUM(CASE WHEN amount_cents < 0
                                 THEN -amount_cents ELSE 0 END), 0) AS credits,
               COUNT(*) AS charge_count
        FROM charges WHERE created_at > ? AND created_at <= ?
        """,
        (format_instant(trailing_start), format_instant(moment)),
    )
    gross = int(trailing["gross"]) if trailing is not None else 0
    credits = int(trailing["credits"]) if trailing is not None else 0
    billed_net = gross - credits
    dso = (
        _two_decimals(Fraction(figures["receivables_cents"] * trailing_days, billed_net))
        if billed_net > 0
        else None
    )

    obligations = _purchase_obligations(store, moment)
    assets = figures["current_assets_cents"]
    liabilities = figures["current_liabilities_cents"]

    rows: list[dict[str, Any]] = []
    for row in customers:
        customer_id = int(row["id"])
        balance = position.balance.get(customer_id, 0)
        custody = position.custody.get(customer_id, 0)
        rows.append(
            {
                "customer_code": row["code"],
                "customer_name": row["name"],
                "blocked": bool(row["blocked"]),
                "credit_limit_cents": int(row["credit_limit_cents"]),
                "balance_cents": balance,
                "receivable_cents": max(balance, 0),
                "customer_credit_cents": max(-balance, 0),
                "deposit_custody_cents": custody,
                "custody_held_cents": max(custody, 0),
                "over_refunded_cents": max(-custody, 0),
                # What would remain owed if custody were applied to
                # the balance; stated beside, never netted above.
                "net_position_cents": balance - custody,
                "receivable_share_percent": _percent(max(balance, 0), figures["receivables_cents"]),
            }
        )
    rows.sort(key=lambda entry: (-entry["receivable_cents"], entry["customer_code"]))
    for rank, entry in enumerate(rows, start=1):
        entry["rank"] = rank
    top1 = sum(entry["receivable_cents"] for entry in rows[:1])
    top5 = sum(entry["receivable_cents"] for entry in rows[:5])

    trend_points = _month_ends(moment, months)
    if not trend_points or trend_points[-1] != moment:
        trend_points.append(moment)
    trend: list[dict[str, Any]] = []
    replay = _Position(customer_ids)
    cursor = 0
    previous_nwc: int | None = None
    for point in trend_points:
        while cursor < len(events) and events[cursor][0] <= point:
            _instant, customer_id, kind, cents = events[cursor]
            target = replay.balance if kind == "balance" else replay.custody
            target[customer_id] = target.get(customer_id, 0) + cents
            cursor += 1
        point_figures = replay.figures()
        nwc = point_figures["net_working_capital_cents"]
        trend.append(
            {
                "as_of": format_instant(point),
                "receivables_cents": point_figures["receivables_cents"],
                "customer_credit_cents": point_figures["customer_credit_cents"],
                "deposit_custody_held_cents": point_figures["deposit_custody_held_cents"],
                "current_assets_cents": point_figures["current_assets_cents"],
                "current_liabilities_cents": point_figures["current_liabilities_cents"],
                "net_working_capital_cents": nwc,
                "change_cents": None if previous_nwc is None else nwc - previous_nwc,
                "current_ratio": _ratio(
                    point_figures["current_assets_cents"],
                    point_figures["current_liabilities_cents"],
                ),
            }
        )
        previous_nwc = nwc

    totals = {
        **figures,
        "customer_count": len(customers),
        "owing_customer_count": sum(1 for entry in rows if entry["balance_cents"] > 0),
        "credit_customer_count": sum(1 for entry in rows if entry["balance_cents"] < 0),
        "custody_customer_count": sum(1 for entry in rows if entry["deposit_custody_cents"] > 0),
        "current_ratio": _ratio(assets, liabilities),
        "band": _band(assets, liabilities),
        "custody_coverage_ratio": _ratio(
            figures["receivables_cents"], figures["deposit_custody_held_cents"]
        ),
        "top1_receivable_cents": top1,
        "top1_share_percent": _percent(top1, figures["receivables_cents"]),
        "top5_receivable_cents": top5,
        "top5_share_percent": _percent(top5, figures["receivables_cents"]),
        "trailing_billed_gross_cents": gross,
        "trailing_billed_credits_cents": credits,
        "trailing_billed_net_cents": billed_net,
        "trailing_charge_count": int(trailing["charge_count"]) if trailing else 0,
        "days_sales_outstanding": dso,
        "receivables_percent_of_trailing_billed": _percent(
            figures["receivables_cents"], billed_net
        ),
        "net_working_capital_percent_of_trailing_billed": _percent(
            figures["net_working_capital_cents"], billed_net
        ),
        "working_capital_after_received_payables_cents": (
            figures["net_working_capital_cents"] - obligations["received_cents"]
        ),
        "working_capital_after_all_commitments_cents": (
            figures["net_working_capital_cents"] - obligations["total_cents"]
        ),
        "current_ratio_after_received_payables": _ratio(
            assets, liabilities + obligations["received_cents"]
        ),
    }
    listed = rows if limit is None else rows[:limit]
    return {
        "as_of": format_instant(moment),
        "trailing_days": trailing_days,
        "trailing_starts_at": format_instant(trailing_start),
        "totals": totals,
        "purchase_obligations": obligations,
        "customers": listed,
        "customer_count": len(rows),
        "trend": trend,
    }


def working_capital_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a working-capital report to component rows.

    One row per component with its side (asset or liability) and
    signed contribution to net working capital, so the rows sum to
    the headline figure. Foreign mappings are refused ``bad_report``.
    """
    totals = report.get("totals") if isinstance(report, Mapping) else None
    obligations = report.get("purchase_obligations") if isinstance(report, Mapping) else None
    if not isinstance(totals, Mapping) or not isinstance(obligations, Mapping):
        raise ValidationError("not a working capital report", code="bad_report")
    required = (
        "receivables_cents",
        "deposit_over_refunded_cents",
        "customer_credit_cents",
        "deposit_custody_held_cents",
        "net_working_capital_cents",
    )
    if any(key not in totals for key in required) or "received_cents" not in obligations:
        raise ValidationError("not a working capital report", code="bad_report")
    components = [
        ("receivables", "asset", int(totals["receivables_cents"])),
        ("deposit_over_refunded", "asset", int(totals["deposit_over_refunded_cents"])),
        ("customer_credit", "liability", -int(totals["customer_credit_cents"])),
        ("deposit_custody_held", "liability", -int(totals["deposit_custody_held_cents"])),
    ]
    components += [
        ("net_working_capital", "total", int(totals["net_working_capital_cents"])),
        ("purchase_received_memo", "memo", -int(obligations["received_cents"])),
        (
            "purchase_unreceived_memo",
            "memo",
            -int(obligations["unreceived_commitments_cents"]),
        ),
    ]
    return [
        {"component": name, "side": side, "amount_cents": abs(signed), "signed_cents": signed}
        for name, side, signed in components
    ]
