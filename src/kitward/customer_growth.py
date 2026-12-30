"""Customer growth: revenue movement against the prior window.

The current half-open window is compared with the equally long
window immediately before it, so growth never compares unequal
spans. Revenue is the net of charges created in each window --
credits reduce it, deposits and payments never count -- the same
recording basis as the revenue breakdown, so per-customer figures
sum to the fleet net for each window exactly.

Growth is stated only where the prior figure is positive; a
customer with no prior revenue is ``new``, not infinite percent,
and one whose revenue vanished is ``lost``. Contribution states
each customer's share of the fleet change and is ``None`` only
when the fleet did not move at all. The report is read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import MAX_WINDOW_DAYS as _MAX_WINDOW_DAYS
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import moment as _moment
from kitward.trend_support import rounded as _rounded
from kitward.validation import require_code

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


def growth_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked customer growth for the window against the prior window.

    Read-only. ``limit`` caps the ranked customer list only; totals
    and band counts cover every registered customer.
    """
    start = _moment(starts_at, field="starts_at")
    end = _moment(ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=_MAX_WINDOW_DAYS):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    cap = _checked_limit(limit)
    prior_start = start - (end - start)

    customers = store.fetch_all("SELECT code, name, blocked FROM customers ORDER BY code")
    current: dict[str, int] = {}
    prior: dict[str, int] = {}
    hires: dict[str, int] = {}
    prior_hires: dict[str, int] = {}
    for row in store.fetch_all(
        "SELECT c.code AS code, ch.amount_cents AS amount, ch.created_at AS created "
        "FROM charges ch JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "JOIN customers c ON c.id = res.customer_id"
    ):
        created = parse_instant(row["created"])
        if start <= created < end:
            current[row["code"]] = current.get(row["code"], 0) + int(row["amount"])
        elif prior_start <= created < start:
            prior[row["code"]] = prior.get(row["code"], 0) + int(row["amount"])
    for row in store.fetch_all(
        "SELECT c.code AS code, r.checked_out_at AS out_at FROM rentals r "
        "JOIN reservations res ON res.id = r.reservation_id "
        "JOIN customers c ON c.id = res.customer_id"
    ):
        out_at = parse_instant(row["out_at"])
        if start <= out_at < end:
            hires[row["code"]] = hires.get(row["code"], 0) + 1
        elif prior_start <= out_at < start:
            prior_hires[row["code"]] = prior_hires.get(row["code"], 0) + 1

    fleet_current = sum(current.values())
    fleet_prior = sum(prior.values())
    fleet_change = fleet_current - fleet_prior

    entries: list[dict[str, Any]] = []
    for customer in customers:
        code = customer["code"]
        cur = current.get(code, 0)
        pri = prior.get(code, 0)
        change = cur - pri
        entries.append(
            {
                "customer_code": code,
                "name": customer["name"],
                "blocked": bool(customer["blocked"]),
                "current_cents": cur,
                "prior_cents": pri,
                "change_cents": change,
                "growth_percent": _rounded(Fraction(change * 100, pri)) if pri > 0 else None,
                "contribution_percent": (
                    _rounded(Fraction(change * 100, fleet_change)) if fleet_change else None
                ),
                "current_share_percent": (
                    _rounded(Fraction(cur * 100, fleet_current)) if fleet_current > 0 else None
                ),
                "prior_share_percent": (
                    _rounded(Fraction(pri * 100, fleet_prior)) if fleet_prior > 0 else None
                ),
                "hires": hires.get(code, 0),
                "prior_hires": prior_hires.get(code, 0),
                "band": _band(cur, pri),
            }
        )
    entries.sort(key=lambda e: (-e["change_cents"], -e["current_cents"], e["customer_code"]))
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank

    bands: dict[str, int] = {}
    for entry in entries:
        bands[entry["band"]] = bands.get(entry["band"], 0) + 1
    for name in (
        "surging",
        "growing",
        "steady",
        "shrinking",
        "collapsing",
        "new",
        "lost",
        "dormant",
    ):
        bands.setdefault(name, 0)

    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "prior_starts_at": format_instant(prior_start),
        "customers": entries[:cap] if cap is not None else entries,
        "totals": {
            "customer_count": len(entries),
            "current_cents": fleet_current,
            "prior_cents": fleet_prior,
            "change_cents": fleet_change,
            "growth_percent": (
                _rounded(Fraction(fleet_change * 100, fleet_prior)) if fleet_prior > 0 else None
            ),
            "band_counts": bands,
            "fastest_growing": entries[0]["customer_code"] if entries else None,
        },
    }


def customer_growth(
    store: Store, customer_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One customer's growth row, keeping its fleet rank."""
    code = require_code(customer_code, field="customer_code")
    report = growth_report(store, starts_at, ends_at)
    for entry in report["customers"]:
        if entry["customer_code"] == code:
            return dict(entry)
    raise NotFoundError(f"customer {code} not found", code="customer_not_found")


def growth_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten the ranked customers for CSV/table rendering."""
    if not isinstance(report, Mapping) or "customers" not in report or "totals" not in report:
        raise ValidationError("not a customer growth report", code="bad_report")
    return [dict(entry) for entry in report["customers"]]
