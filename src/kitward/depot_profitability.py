"""Depot profitability: recorded profit, capital wear and return.

Read-only. The half-open window ``[starts_at, ends_at)`` is compared with the equally
long window immediately before it. Every registered depot appears zero-filled, ranked
by economic profit; ``limit`` caps that list only, never the totals.

The recorded walk matches :mod:`kitward.profit_waterfall` cent for cent: gross billed
charges created in the window less credits is net revenue (split across reservation
lines by :func:`kitward.revenue_by_category.revenue_breakdown`), less ``done``
maintenance orders starting in the window is gross profit, less write-offs recorded
in the window is operating profit. Write-offs name a customer, not a depot, so they
sit on the ``unattributed`` row; depot rows plus that row reconcile to the fleet
exactly. Scheduled/in-progress maintenance is a committed memo, never subtracted.

Depreciation is the one modelled figure, stated as such: each rentable asset
(``available``/``maintenance`` today) homed at the depot wears its replacement value
straight-line over ``life_years`` 365-day years for the part of the window from its
registration instant, exact rational arithmetic rounded half-up once per depot.
Retired/lost assets are excluded and counted beside the fleet. Operating profit less
depreciation is **economic profit** -- the contribution after capital wear, still not
full net profit: no payroll, rent or fuel ledger exists, so none is invented, and
deposit money is custody, never revenue or cost.

Around the walk: return on the homed fleet's replacement value (window and
annualised), profit per asset and per booked day, utilisation (booked asset-seconds
from confirmed/fulfilled lines, merged per asset and clipped to the window and to
registration, over rentable exposure), and break-even net revenue (maintenance +
write-offs + wear) with shortfall and required uplift. Bands read the exact economic
margin: ``strong`` >= 25%, ``healthy`` >= 10%, ``thin`` above zero, ``break_even`` at
zero, ``loss_making`` below, ``no_revenue`` when net revenue is not positive
(margins ``None`` then). Depot and asset status are current register values: moving
an asset's home depot, or retiring it, restates its past here.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.depot_profitability_data import DAY as _DAY
from kitward.depot_profitability_data import UNATTRIBUTED as _UNATTRIBUTED
from kitward.depot_profitability_data import Instant
from kitward.depot_profitability_data import band as _band
from kitward.depot_profitability_data import checked_int as _checked_int
from kitward.depot_profitability_data import economic as _economic
from kitward.depot_profitability_data import margin as _margin
from kitward.depot_profitability_data import moment as _moment
from kitward.depot_profitability_data import percent as _percent
from kitward.depot_profitability_data import window_rows as _window_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import rounded as _two_decimals
from kitward.validation import require_code

__all__ = [
    "Instant",
    "depot_profitability",
    "depot_profitability_report",
    "depot_profitability_rows",
]

_MAX_LIMIT = 1000
_MAX_LIFE_YEARS = 100
_SUM_FIELDS = (
    "gross_billed_revenue_cents", "credits_cents", "net_revenue_cents", "charge_count",
    "maintenance_cost_cents", "maintenance_orders", "committed_maintenance_cents",
    "gross_profit_cents", "writeoff_cents", "writeoff_count", "operating_profit_cents",
    "depreciation_cents", "economic_profit_cents", "fleet_asset_count",
    "fleet_replacement_cents", "excluded_asset_count", "excluded_replacement_cents",
    "break_even_net_revenue_cents", "break_even_shortfall_cents",
)  # fmt: skip


def _entry(
    raw: Mapping[str, Any],
    prior: Mapping[str, Any] | None,
    window_seconds: int,
    fleet_net: int,
    fleet_economic: int,
) -> dict[str, Any]:
    """One depot's profitability entry with prior-window movement."""
    gross, credits, net = int(raw["gross_cents"]), int(raw["credits_cents"]), int(raw["net_cents"])
    maintenance, fleet = raw["maintenance"], raw["fleet"]
    maintenance_cents = int(maintenance["done_cents"])
    writeoffs = int(raw["writeoff_cents"])
    depreciation = int(fleet["depreciation_cents"])
    gross_profit = net - maintenance_cents
    operating = gross_profit - writeoffs
    economic = operating - depreciation
    asset_count = int(fleet["asset_count"])
    replacement = int(fleet["replacement_cents"])
    exposure, booked = int(fleet["exposure_seconds"]), int(fleet["booked_seconds"])
    break_even = maintenance_cents + writeoffs + depreciation
    shortfall = max(0, break_even - net)
    prior_net = int(prior["net_cents"]) if prior else 0
    prior_maintenance = int(prior["maintenance"]["done_cents"]) if prior else 0
    prior_gross_profit = prior_net - prior_maintenance
    prior_depreciation = int(prior["fleet"]["depreciation_cents"]) if prior else 0
    prior_economic = _economic(prior) if prior else 0
    margin, prior_margin = _margin(economic, net), _margin(prior_economic, prior_net)
    checks = [
        (raw["active"] is False, "inactive_depot"),
        (net <= 0 and replacement > 0, "capital_without_revenue"),
        (economic < 0, "economic_loss"),
        (net > 0 and maintenance_cents * 4 > net, "maintenance_heavy"),
        (gross > 0 and credits * 10 > gross, "credits_heavy"),
        (depreciation > gross_profit > 0, "wear_exceeds_gross_profit"),
        (exposure > 0 and booked * 10 < exposure * 3, "low_utilization"),
        (writeoffs > 0, "writeoffs_present"),
    ]
    reasons = [name for applies, name in checks if applies]
    return {
        "depot_code": str(raw["depot_code"]), "name": str(raw["name"]), "active": raw["active"],
        "gross_billed_revenue_cents": gross, "credits_cents": credits,
        "net_revenue_cents": net, "charge_count": int(raw["charge_count"]),
        "rental_count": int(raw["rental_count"]),
        "share_of_net_revenue_percent": _percent(net, fleet_net),
        "maintenance_cost_cents": maintenance_cents,
        "maintenance_orders": int(maintenance["done_orders"]),
        "committed_maintenance_cents": int(maintenance["committed_cents"]),
        "committed_maintenance_orders": int(maintenance["committed_orders"]),
        "gross_profit_cents": gross_profit, "gross_margin_percent": _percent(gross_profit, net),
        "writeoff_cents": writeoffs, "writeoff_count": int(raw["writeoff_count"]),
        "operating_profit_cents": operating, "operating_margin_percent": _percent(operating, net),
        "depreciation_cents": depreciation, "economic_profit_cents": economic,
        "economic_margin_percent": None if margin is None else _two_decimals(margin * 100),
        "share_of_economic_profit_percent": _percent(economic, fleet_economic),
        "fleet_asset_count": asset_count, "fleet_replacement_cents": replacement,
        "excluded_asset_count": int(fleet["excluded_count"]),
        "excluded_replacement_cents": int(fleet["excluded_cents"]),
        "exposure_asset_days": _two_decimals(Fraction(exposure, _DAY)),
        "booked_asset_days": _two_decimals(Fraction(booked, _DAY)),
        "utilization_percent": _percent(booked, exposure),
        "net_revenue_per_asset_cents": (
            None if asset_count == 0 else _two_decimals(Fraction(net, asset_count))),
        "economic_profit_per_asset_cents": (
            None if asset_count == 0 else _two_decimals(Fraction(economic, asset_count))),
        "economic_profit_per_booked_day_cents": (
            None if booked == 0 else _two_decimals(Fraction(economic * _DAY, booked))),
        "return_on_fleet_capital_percent": _percent(economic, replacement),
        "annualised_return_percent": (
            None if replacement <= 0 or window_seconds <= 0 else _two_decimals(
                Fraction(economic * 100 * 365 * _DAY, replacement * window_seconds))),
        "break_even_net_revenue_cents": break_even, "break_even_shortfall_cents": shortfall,
        "required_uplift_percent": _percent(shortfall, net) if shortfall else 0.0,
        "band": _band(net, economic), "reasons": reasons,
        "prior": {
            "net_revenue_cents": prior_net, "maintenance_cost_cents": prior_maintenance,
            "gross_profit_cents": prior_gross_profit, "depreciation_cents": prior_depreciation,
            "economic_profit_cents": prior_economic,
            "economic_margin_percent": (
                None if prior_margin is None else _two_decimals(prior_margin * 100)),
        },
        "net_revenue_change_cents": net - prior_net,
        "net_revenue_change_percent": _percent(net - prior_net, prior_net),
        "economic_profit_change_cents": economic - prior_economic,
        "margin_change_points": (
            None if margin is None or prior_margin is None
            else _two_decimals((margin - prior_margin) * 100)),
    }  # fmt: skip


def depot_profitability_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    life_years: int = 10,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked depot profitability for the window against the prior one.

    Fractional seconds and offset-less tzinfo are refused rather than
    truncated or read as local time. Read-only.
    """
    start, end = _moment(starts_at, field="starts_at"), _moment(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    checked_life = _checked_int(life_years, field="life_years", minimum=1, maximum=_MAX_LIFE_YEARS)
    checked_limit = (
        None if limit is None else _checked_int(limit, field="limit", minimum=1, maximum=_MAX_LIMIT)
    )
    try:
        prior_start = start - (end - start)
    except OverflowError as exc:
        raise ValidationError("window has no equally long prior window", code="bad_window") from exc
    current = _window_rows(store, start, end, checked_life)
    prior = _window_rows(store, prior_start, start, checked_life)
    window_seconds = int((end - start).total_seconds())
    fleet_net = sum(int(raw["net_cents"]) for raw in current.values())
    fleet_economic = sum(_economic(raw) for raw in current.values())
    entries = [
        _entry(raw, prior.get(code), window_seconds, fleet_net, fleet_economic)
        for code, raw in current.items()
    ]
    ranked = sorted(
        entries,
        key=lambda e: (
            -int(e["economic_profit_cents"]),
            -int(e["net_revenue_cents"]),
            str(e["depot_code"]),
        ),
    )
    for position, entry in enumerate(ranked, start=1):
        entry["rank"] = position
    selected, truncated = ranked, False
    if checked_limit is not None and len(selected) > checked_limit:
        selected, truncated = selected[:checked_limit], True

    def total(field: str) -> int:
        return sum(int(entry[field]) for entry in entries)

    net = total("net_revenue_cents")
    gross_profit, operating = total("gross_profit_cents"), total("operating_profit_cents")
    economic, replacement = total("economic_profit_cents"), total("fleet_replacement_cents")
    prior_net = sum(int(e["prior"]["net_revenue_cents"]) for e in entries)
    prior_economic = sum(int(e["prior"]["economic_profit_cents"]) for e in entries)
    real = [e for e in entries if e["depot_code"] != _UNATTRIBUTED]
    real_ranked = [e for e in ranked if e["depot_code"] != _UNATTRIBUTED]
    flags: list[str] = []
    if total("gross_billed_revenue_cents") == 0:
        flags.append("no_revenue")
    if operating < 0:
        flags.append("operating_loss")
    if economic < 0:
        flags.append("economic_loss")
    if total("writeoff_cents") > 0:
        flags.append("writeoffs_present")
    totals: dict[str, Any] = {field: total(field) for field in _SUM_FIELDS}
    totals.update({
        "gross_margin_percent": _percent(gross_profit, net),
        "operating_margin_percent": _percent(operating, net),
        "economic_margin_percent": _percent(economic, net),
        "return_on_fleet_capital_percent": _percent(economic, replacement),
        "depot_count": len(real),
        "profitable_depot_count": sum(1 for e in real if e["economic_profit_cents"] > 0),
        "loss_making_depot_count": sum(1 for e in real if e["economic_profit_cents"] < 0),
        "best_depot_code": real_ranked[0]["depot_code"] if real_ranked else None,
        "worst_depot_code": real_ranked[-1]["depot_code"] if real_ranked else None,
        "prior_net_revenue_cents": prior_net,
        "prior_economic_profit_cents": prior_economic,
        "net_revenue_change_cents": net - prior_net,
        "net_revenue_change_percent": _percent(net - prior_net, prior_net),
        "economic_profit_change_cents": economic - prior_economic,
    })  # fmt: skip
    return {
        "starts_at": format_instant(start), "ends_at": format_instant(end),
        "prior_starts_at": format_instant(prior_start), "life_years": checked_life,
        "band": _band(net, economic), "flags": flags,
        "depots": selected, "depot_count": len(selected), "truncated": truncated,
        "totals": totals,
    }  # fmt: skip


def depot_profitability(
    store: Store,
    depot_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    life_years: int = 10,
) -> dict[str, Any]:
    """One depot's entry, keeping its fleet rank; unknown ``depot_not_found``.

    The ``unattributed`` row answers only when it holds revenue or
    the window's write-offs.
    """
    if not isinstance(depot_code, str) or len(depot_code) > 64:
        raise ValidationError("depot_code must be a short code", code="bad_code")
    code = require_code(depot_code, field="depot_code")
    report = depot_profitability_report(store, starts_at, ends_at, life_years=life_years)
    for entry in report["depots"]:
        if entry["depot_code"] == code:
            return {
                "starts_at": report["starts_at"], "ends_at": report["ends_at"],
                "life_years": report["life_years"],
                "fleet_economic_profit_cents": report["totals"]["economic_profit_cents"], **entry,
            }  # fmt: skip
    raise NotFoundError(f"no depot with code {code!r}", code="depot_not_found")


def depot_profitability_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One scalar row per depot; foreign mappings refused ``bad_report``."""
    depots = report.get("depots") if isinstance(report, Mapping) else None
    if not isinstance(depots, list) or not all(
        isinstance(e, Mapping) and "depot_code" in e and "economic_profit_cents" in e
        for e in depots
    ):
        raise ValidationError(
            "report did not come from depot_profitability_report", code="bad_report"
        )
    rows = []
    for entry in depots:
        row = {k: v for k, v in entry.items() if not isinstance(v, (dict, list))}
        row["reasons"] = ",".join(str(reason) for reason in entry.get("reasons", []))
        prior = entry.get("prior")
        if isinstance(prior, Mapping):
            for key, value in prior.items():
                row[f"prior_{key}"] = value
        rows.append(row)
    return rows
