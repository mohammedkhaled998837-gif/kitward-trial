"""Revenue growth: fleet revenue movement against the prior window.

The current half-open window is compared with the equally long
window immediately before it, so growth never compares unequal
spans. Revenue is recognised when a charge is created -- the same
recording basis as the revenue breakdown -- split into gross
(positive charges), credits (the magnitude of negative charges)
and net. Deposits are custody and payments are settlement, so
neither counts as revenue here.

The net change is decomposed two exact ways. By charge kind, each
kind's change sums to the fleet change to the cent, with its
contribution share beside it. By volume and rate, the change is
split into the hires gained or lost valued at the prior net per
hire and the remainder from net per hire moving; both effects are
exact fractions presented half-up, so their presented cents may
differ from the change by a cent of rounding. Growth percent is
stated only where the prior figure is positive -- new revenue is
``new``, never infinite percent. The report is read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.ledger import CHARGE_KINDS
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import MAX_WINDOW_DAYS as _MAX_WINDOW_DAYS
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import moment as _moment
from kitward.trend_support import rounded as _rounded

Instant = datetime | str


def _band(current: int, prior: int) -> str:
    if prior <= 0:
        return "new" if current > 0 else "dormant"
    if current <= 0:
        return "lost"
    growth = Fraction(current - prior, prior)
    if growth >= Fraction(1, 2):
        return "surging"
    if growth >= Fraction(1, 10):
        return "growing"
    if growth > Fraction(-1, 10):
        return "steady"
    if growth > Fraction(-1, 2):
        return "shrinking"
    return "collapsing"


def _period(gross: int, credits: int, charges: int, days: Fraction) -> dict[str, Any]:
    net = gross - credits
    return {
        "gross_cents": gross,
        "credits_cents": credits,
        "net_cents": net,
        "charge_count": charges,
        "credit_rate_percent": _rounded(Fraction(credits * 100, gross)) if gross > 0 else None,
        "average_charge_cents": _rounded(Fraction(net, charges)) if charges else None,
        "net_per_day_cents": _rounded(Fraction(net) / days),
        "annualised_net_cents": _rounded(Fraction(net * 365) / days),
    }


def revenue_growth_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Fleet revenue growth for the window against the prior window.

    Read-only. ``limit`` caps the ranked charge-kind list only;
    totals, the monthly series and the decomposition cover every
    charge in both windows.
    """
    start = _moment(starts_at, field="starts_at")
    end = _moment(ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=_MAX_WINDOW_DAYS):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    cap = _checked_limit(limit)
    prior_start = start - (end - start)
    days = Fraction(int((end - start).total_seconds()), 86400)

    kind_current: dict[str, int] = dict.fromkeys(CHARGE_KINDS, 0)
    kind_prior: dict[str, int] = dict.fromkeys(CHARGE_KINDS, 0)
    gross = {"current": 0, "prior": 0}
    credits = {"current": 0, "prior": 0}
    counts = {"current": 0, "prior": 0}
    rentals_billed: dict[str, set[int]] = {"current": set(), "prior": set()}
    customers_billed: dict[str, set[int]] = {"current": set(), "prior": set()}
    months: dict[str, dict[str, int]] = {}
    cursor = prior_start.replace(day=1, hour=0, minute=0, second=0)
    while cursor < end:
        months[cursor.strftime("%Y-%m")] = {"gross": 0, "credits": 0, "charges": 0}
        cursor = (cursor + timedelta(days=32)).replace(day=1)

    for row in store.fetch_all(
        "SELECT ch.kind AS kind, ch.amount_cents AS amount, ch.created_at AS created, "
        "ch.rental_id AS rental_id, res.customer_id AS customer_id FROM charges ch "
        "JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id"
    ):
        created = parse_instant(row["created"])
        if start <= created < end:
            period = "current"
        elif prior_start <= created < start:
            period = "prior"
        else:
            continue
        amount = int(row["amount"])
        if period == "current":
            kind_current[row["kind"]] += amount
        else:
            kind_prior[row["kind"]] += amount
        if amount >= 0:
            gross[period] += amount
        else:
            credits[period] += -amount
        counts[period] += 1
        rentals_billed[period].add(int(row["rental_id"]))
        customers_billed[period].add(int(row["customer_id"]))
        month = months[created.strftime("%Y-%m")]
        if amount >= 0:
            month["gross"] += amount
        else:
            month["credits"] += -amount
        month["charges"] += 1

    hires = {"current": 0, "prior": 0}
    for row in store.fetch_all("SELECT checked_out_at FROM rentals"):
        out_at = parse_instant(row["checked_out_at"])
        if start <= out_at < end:
            hires["current"] += 1
        elif prior_start <= out_at < start:
            hires["prior"] += 1

    current = _period(gross["current"], credits["current"], counts["current"], days)
    prior = _period(gross["prior"], credits["prior"], counts["prior"], days)
    net_change = current["net_cents"] - prior["net_cents"]

    kinds: list[dict[str, Any]] = []
    for kind in CHARGE_KINDS:
        cur, pri = kind_current[kind], kind_prior[kind]
        change = cur - pri
        kinds.append(
            {
                "kind": kind,
                "current_cents": cur,
                "prior_cents": pri,
                "change_cents": change,
                "growth_percent": _rounded(Fraction(change * 100, pri)) if pri > 0 else None,
                "contribution_percent": (
                    _rounded(Fraction(change * 100, net_change)) if net_change else None
                ),
                "current_share_percent": (
                    _rounded(Fraction(cur * 100, current["net_cents"]))
                    if current["net_cents"] > 0
                    else None
                ),
                "band": _band(cur, pri),
            }
        )
    kinds.sort(key=lambda e: (-e["change_cents"], -e["current_cents"], e["kind"]))
    for rank, entry in enumerate(kinds, start=1):
        entry["rank"] = rank

    month_rows: list[dict[str, Any]] = []
    previous_net: int | None = None
    for name in sorted(months):
        figures = months[name]
        net = figures["gross"] - figures["credits"]
        month_rows.append(
            {
                "month": name,
                "gross_cents": figures["gross"],
                "credits_cents": figures["credits"],
                "net_cents": net,
                "charge_count": figures["charges"],
                "growth_percent": (
                    _rounded(Fraction((net - previous_net) * 100, previous_net))
                    if previous_net is not None and previous_net > 0
                    else None
                ),
            }
        )
        previous_net = net

    net_per_hire_current = (
        Fraction(current["net_cents"], hires["current"]) if hires["current"] else None
    )
    net_per_hire_prior = Fraction(prior["net_cents"], hires["prior"]) if hires["prior"] else None
    volume_effect: Fraction | None = None
    rate_effect: Fraction | None = None
    if net_per_hire_prior is not None:
        volume_effect = (hires["current"] - hires["prior"]) * net_per_hire_prior
        rate_effect = Fraction(net_change) - volume_effect

    reasons: list[str] = []
    if prior["net_cents"] <= 0 and current["net_cents"] > 0:
        reasons.append("new_revenue")
    if net_change < 0:
        reasons.append("net_declining")
    if current["credit_rate_percent"] is not None and current["credit_rate_percent"] > 10:
        reasons.append("credits_heavy")
    if hires["current"] < hires["prior"]:
        reasons.append("fewer_hires")
    if (
        net_per_hire_current is not None
        and net_per_hire_prior is not None
        and net_per_hire_current < net_per_hire_prior
    ):
        reasons.append("net_per_hire_falling")

    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "prior_starts_at": format_instant(prior_start),
        "window_days": _rounded(days),
        "current": current,
        "prior": prior,
        "totals": {
            "net_change_cents": net_change,
            "growth_percent": (
                _rounded(Fraction(net_change * 100, prior["net_cents"]))
                if prior["net_cents"] > 0
                else None
            ),
            "gross_growth_percent": (
                _rounded(Fraction((gross["current"] - gross["prior"]) * 100, gross["prior"]))
                if gross["prior"] > 0
                else None
            ),
            "band": _band(current["net_cents"], prior["net_cents"]),
            "hires": hires["current"],
            "prior_hires": hires["prior"],
            "rentals_billed": len(rentals_billed["current"]),
            "prior_rentals_billed": len(rentals_billed["prior"]),
            "customers_billed": len(customers_billed["current"]),
            "prior_customers_billed": len(customers_billed["prior"]),
            "net_per_hire_cents": (
                _rounded(net_per_hire_current) if net_per_hire_current is not None else None
            ),
            "prior_net_per_hire_cents": (
                _rounded(net_per_hire_prior) if net_per_hire_prior is not None else None
            ),
            "volume_effect_cents": _rounded(volume_effect) if volume_effect is not None else None,
            "rate_effect_cents": _rounded(rate_effect) if rate_effect is not None else None,
            "largest_driver": kinds[0]["kind"] if kinds and kinds[0]["change_cents"] else None,
            "reasons": reasons,
        },
        "by_kind": kinds[:cap] if cap is not None else kinds,
        "by_month": month_rows,
    }


def revenue_growth_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten the ranked charge kinds for CSV/table rendering."""
    if not isinstance(report, Mapping) or "by_kind" not in report or "totals" not in report:
        raise ValidationError("not a revenue growth report", code="bad_report")
    return [dict(entry) for entry in report["by_kind"]]
