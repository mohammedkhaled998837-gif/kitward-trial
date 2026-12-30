"""Revenue quality: how good the billed revenue in a window is.

Read-only, half-open window ``[starts_at, ends_at)``; a charge belongs to
the window in which it was created, matching :func:`kitward.reports.revenue`.
Settlement is judged at ``as_of`` (default: now, truncated to the second):
charges created after ``as_of`` are invisible and only payments recorded at
or before it count, so a past instant reproduces that day exactly.
``as_of`` before the window start is refused, not reported as empty.

Quality is measured on the cohort of rentals carrying at least one charge
in the window. Cash collected is settlement money linked to those rentals
-- ``payment`` rows less ordinary ``refund`` rows, whenever recorded up to
``as_of`` -- so collecting last month's billing never inflates this window,
and this window's billing collected late counts once ``as_of`` passes it.
Deposit money is custody, never revenue: ``deposit`` rows and deposit
refunds (``refund`` rows whose note starts with the ledger's
``"deposit refund"`` marker, case-insensitively as the balance calculation
matches it) are excluded from cash and shown beside it as a memo.
Write-offs linked to the cohort are leakage, not cash. Outstanding is net
billed less cash less write-offs, exactly, and may be negative when a
cohort is over-collected; that is flagged, never clamped in the figures.

The mix splits net by charge kind: core is ``rental`` plus ``delivery``
(the hire and getting it to the customer), friction is ``late`` plus
``damage`` plus ``cleaning`` (money earned because something went wrong),
``other`` is neither. A repeat customer completed a rental returned
before the window opened; everyone else billed is new as far as this
window can tell, even if they hire twice inside it.

The score is 100 points in four exact components, decided on exact
fractions, presented to two decimals half-up: collection 40 (cash over
net, clamped 0..1 for scoring; the unclamped percent is shown), core mix
20 (core net over net, clamped), leakage 20 (one less credits plus
write-offs over gross, floored at zero), repeat share 20 (repeat net over
net, clamped). Bands: ``excellent`` at 85, ``good`` at 70, ``fair`` at
50, ``poor`` below. No gross billing scores ``None``/``no_revenue``, never
an invented zero; gross with non-positive net scores ``None``/
``negative_net``, because ratios over a non-positive denominator would be
fiction, while leakage figures still show.

Per-customer rows rank by net descending, then code; ``limit`` caps that
list only, while totals, mix, months and score cover every billed
customer. Monthly rows are zero-filled UTC months of charge creation,
billed figures only -- cash is a cohort figure, not sliced by payment
month. An optional customer filter restricts the whole report; an unknown
code is refused. Money is exact integer cents throughout.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timezone
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.errors import NotFoundError, ValidationError
from kitward.revenue_quality_cohort import KINDS as _KINDS
from kitward.revenue_quality_cohort import load_cohort
from kitward.revenue_quality_support import Instant
from kitward.revenue_quality_support import band as _band
from kitward.revenue_quality_support import checked_limit as _checked_limit
from kitward.revenue_quality_support import clamped_share as _clamped_share
from kitward.revenue_quality_support import moment as _moment
from kitward.revenue_quality_support import months as _months
from kitward.revenue_quality_support import percent as _percent
from kitward.revenue_quality_support import rounded as _rounded
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import require_window_cap
from kitward.validation import require_code

UTC = timezone.utc

__all__ = [
    "Instant",
    "customer_revenue_quality",
    "revenue_quality_report",
    "revenue_quality_rows",
]


def revenue_quality_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    as_of: Instant | None = None,
    customer_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Revenue quality for charges created in the window.

    Read-only. See the module docstring for the cohort, settlement,
    mix, repeat-customer and scoring rules. Instants may be aware
    datetimes or ISO-8601 text with an offset; fractional seconds,
    naive or offset-less instants, reversed or empty windows and
    windows over ten years are refused.
    """
    start = _moment(starts_at, field="starts_at")
    end = _moment(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("window must end after it starts", code="bad_window")
    require_window_cap(start, end)
    moment = markers.evaluation_moment(
        _moment(as_of, field="as_of") if as_of is not None else None, field="as_of"
    )
    if moment < start:
        raise ValidationError("as_of must not precede the window start", code="bad_time")
    checked_limit = _checked_limit(limit)

    customer_id: int | None = None
    if customer_code is not None:
        code = require_code(customer_code, field="customer_code")
        row = store.fetch_one("SELECT id FROM customers WHERE code = ?", (code,))
        if row is None:
            raise NotFoundError(f"no customer with code {code!r}", code="customer_not_found")
        customer_id = int(row["id"])

    start_text, end_text, moment_text = (
        format_instant(start),
        format_instant(end),
        format_instant(moment),
    )
    customers, kinds, deposit_memo_cents, registered_count = load_cohort(
        store, start_text, end_text, moment_text, customer_id
    )
    # The optional customer filter travels as a bound parameter:
    # NULL means every customer.
    customer_params = (customer_id, customer_id)
    month_rows = store.fetch_all(
        "SELECT substr(ch.created_at, 1, 7) AS month, "
        "SUM(CASE WHEN ch.amount_cents > 0 THEN ch.amount_cents ELSE 0 END) AS gross, "
        "SUM(CASE WHEN ch.amount_cents < 0 THEN -ch.amount_cents ELSE 0 END) AS credits, "
        "SUM(ch.amount_cents) AS net, COUNT(*) AS charge_count "
        "FROM charges ch JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? AND ch.created_at <= ? "
        "AND (? IS NULL OR res.customer_id = ?) GROUP BY month",
        (start_text, end_text, moment_text, *customer_params),
    )
    gross_total = sum(e["gross_cents"] for e in customers.values())
    credits_total = sum(e["credits_cents"] for e in customers.values())
    net_total = sum(e["net_cents"] for e in customers.values())
    core_total = sum(e["core_net_cents"] for e in customers.values())
    friction_total = sum(e["friction_net_cents"] for e in customers.values())
    cash_total = sum(e["cash_collected_cents"] for e in customers.values())
    writeoff_total = sum(e["writeoff_cents"] for e in customers.values())
    repeat_net = sum(e["net_cents"] for e in customers.values() if e["repeat_customer"])
    new_net = net_total - repeat_net

    ranked = sorted(customers.values(), key=lambda e: (-e["net_cents"], e["customer_code"]))
    for position, entry in enumerate(ranked, start=1):
        entry["rank"] = position
        entry["outstanding_cents"] = (
            entry["net_cents"] - entry["cash_collected_cents"] - entry["writeoff_cents"]
        )
        entry["collection_percent"] = _percent(entry["cash_collected_cents"], entry["net_cents"])
        entry["net_share_percent"] = _percent(entry["net_cents"], net_total)
        entry["credit_rate_percent"] = _percent(entry["credits_cents"], entry["gross_cents"])

    components: dict[str, float | None] = {
        "collection_points": None,
        "core_mix_points": None,
        "leakage_points": None,
        "repeat_share_points": None,
    }
    score: Fraction | None = None
    if gross_total > 0:
        leakage = 20 * max(Fraction(0), 1 - Fraction(credits_total + writeoff_total, gross_total))
        components["leakage_points"] = _rounded(leakage)
        if net_total > 0:
            collection = 40 * _clamped_share(cash_total, net_total)
            core = 20 * _clamped_share(core_total, net_total)
            repeat = 20 * _clamped_share(repeat_net, net_total)
            components["collection_points"] = _rounded(collection)
            components["core_mix_points"] = _rounded(core)
            components["repeat_share_points"] = _rounded(repeat)
            score = collection + core + leakage + repeat

    flags: list[str] = []
    if gross_total <= 0:
        flags.append("no_revenue")
    elif net_total <= 0:
        flags.append("negative_net")
    if gross_total > 0 and Fraction(credits_total, gross_total) > Fraction(1, 10):
        flags.append("high_credits")
    if writeoff_total > 0:
        flags.append("writeoffs_present")
    if net_total > 0 and Fraction(cash_total, net_total) < Fraction(4, 5):
        flags.append("low_collection")
    if net_total > 0 and cash_total > net_total:
        flags.append("over_collected")
    if net_total > 0 and Fraction(friction_total, net_total) > Fraction(3, 20):
        flags.append("friction_heavy")
    if net_total > 0 and Fraction(repeat_net, net_total) < Fraction(1, 2):
        flags.append("new_customer_heavy")

    month_map = {str(row["month"]): row for row in month_rows}
    by_month = []
    for label in _months(start, end):
        row = month_map.get(label)
        by_month.append(
            {
                "month": label,
                "gross_cents": int(row["gross"]) if row else 0,
                "credits_cents": int(row["credits"]) if row else 0,
                "net_cents": int(row["net"]) if row else 0,
                "charge_count": int(row["charge_count"]) if row else 0,
            }
        )

    shown = ranked if checked_limit is None else ranked[:checked_limit]
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "as_of": moment_text,
        "customer_code": customer_code,
        "totals": {
            "gross_cents": gross_total,
            "credits_cents": credits_total,
            "net_cents": net_total,
            "core_net_cents": core_total,
            "friction_net_cents": friction_total,
            "other_net_cents": net_total - core_total - friction_total,
            "cash_collected_cents": cash_total,
            "writeoff_cents": writeoff_total,
            "outstanding_cents": net_total - cash_total - writeoff_total,
            "deposit_memo_cents": deposit_memo_cents,
            "repeat_net_cents": repeat_net,
            "new_net_cents": new_net,
            "charge_count": sum(e["charge_count"] for e in customers.values()),
            "rental_count": sum(e["rental_count"] for e in customers.values()),
            "billed_customer_count": len(customers),
            "registered_customer_count": registered_count,
            "repeat_customer_count": sum(1 for e in customers.values() if e["repeat_customer"]),
        },
        "quality": {
            "score": None if score is None else _rounded(score),
            "band": _band(score, gross_total, net_total),
            **components,
            "collection_percent": _percent(cash_total, net_total),
            "core_share_percent": _percent(core_total, net_total),
            "friction_share_percent": _percent(friction_total, net_total),
            "credit_rate_percent": _percent(credits_total, gross_total),
            "leakage_percent": _percent(credits_total + writeoff_total, gross_total),
            "repeat_share_percent": _percent(repeat_net, net_total),
            "flags": flags,
        },
        "by_kind": [
            {
                "kind": kind,
                "gross_cents": kinds[kind]["gross"],
                "credits_cents": kinds[kind]["credits"],
                "net_cents": kinds[kind]["net"],
                "charge_count": kinds[kind]["charge_count"],
                "net_share_percent": _percent(kinds[kind]["net"], net_total),
            }
            for kind in _KINDS
        ],
        "by_month": by_month,
        "customers": shown,
        "shown_count": len(shown),
        "truncated": len(shown) < len(ranked),
    }


def customer_revenue_quality(
    store: Store,
    customer_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """One customer's revenue quality, with the window and totals.

    An unknown code is ``customer_not_found``; a registered customer
    with no billing in the window answers with zero figures and the
    ``no_revenue`` band, never an invented score.
    """
    report = revenue_quality_report(
        store, starts_at, ends_at, as_of=as_of, customer_code=customer_code
    )
    customers = report["customers"]
    entry = customers[0] if customers else None
    return {
        "starts_at": report["starts_at"],
        "ends_at": report["ends_at"],
        "as_of": report["as_of"],
        "customer_code": customer_code,
        "totals": report["totals"],
        "quality": report["quality"],
        "customer": entry,
    }


def revenue_quality_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one row per billed customer.

    Refuses mappings that did not come from
    :func:`revenue_quality_report`, so a hand-built dict cannot be
    rendered as if it were measured.
    """
    customers = report.get("customers") if isinstance(report, Mapping) else None
    if not isinstance(customers, list) or not all(
        isinstance(row, Mapping) and "customer_code" in row and "net_cents" in row
        for row in customers
    ):
        raise ValidationError("report did not come from revenue_quality_report", code="bad_report")
    return [dict(row) for row in customers]
