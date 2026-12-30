"""Damage analytics cohort: window loading and bucket accumulation.

The inspections, damage-charge shares, claims and returned rentals of
the half-open window behind :mod:`kitward.damage_analytics`,
accumulated into the per-asset, per-customer, per-month, severity,
claim-status and totals buckets the report finishes; the views can
describe the same damage, so they accumulate side by side and are
never summed into one invented total.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kitward.claims import CLAIM_STATUSES
from kitward.damage_analytics_support import SEVERITY_BANDS
from kitward.damage_analytics_support import blank as _blank
from kitward.damage_data import _charge_shares
from kitward.store import Store
from kitward.timeparse import parse_instant


@dataclass(frozen=True)
class CohortData:
    """Accumulated damage buckets for one report window."""

    by_asset: dict[int, dict[str, Any]]
    by_customer: dict[str, dict[str, Any]]
    by_month: dict[str, dict[str, Any]]
    severity: dict[str, dict[str, Any]]
    totals: dict[str, Any]
    by_status: dict[str, dict[str, Any]]
    assessed_claimed: int
    settlement_lags: list[int]
    damaged_rentals: set[int]
    returned_rentals: set[int]
    excluded_unattributed_net: int


def load(
    store: Store,
    assets: list[dict[str, Any]],
    scope: set[int],
    month_keys: list[str],
    start_text: str,
    end_text: str,
    filtered: bool,
) -> CohortData:
    """Load the window's damage views into their report buckets."""
    by_asset: dict[int, dict[str, Any]] = {
        int(a["id"]): dict(
            asset_code=a["code"],
            depot_code=a["depot_code"],
            category_code=a["category_code"],
            status=a["status"],
            **_blank(),
            settled_claimed_cents=0,
            _damaged_rentals=set(),
        )
        for a in assets
    }
    by_customer: dict[str, dict[str, Any]] = {}
    by_month: dict[str, dict[str, Any]] = {
        key: {"month": key, **_blank(), "settled_claimed_cents": 0} for key in month_keys
    }
    severity: dict[str, dict[str, Any]] = {
        name: {"band": name, "event_count": 0, "amount_cents": 0} for name, _, _ in SEVERITY_BANDS
    }
    totals: dict[str, Any] = {**_blank(), "settled_claimed_cents": 0}
    by_status = {
        status: {"count": 0, "claimed_cents": 0, "assessed_cents": 0} for status in CLAIM_STATUSES
    }
    assessed_claimed = 0
    settlement_lags: list[int] = []
    damaged_rentals: set[int] = set()
    returned_rentals: set[int] = set()

    def customer(code: str) -> dict[str, Any]:
        blank = dict(
            customer_code=code, **_blank(), settled_claimed_cents=0, _damaged_rentals=set()
        )
        return by_customer.setdefault(code, blank)

    def band(amount: int) -> None:
        for name, low, high in SEVERITY_BANDS:
            if amount >= low and (high is None or amount < high):
                severity[name]["event_count"] += 1
                severity[name]["amount_cents"] += amount
                return

    inspections = store.fetch_all(
        "SELECT asset_id, result, damage_cents, created_at FROM inspections "
        "WHERE created_at >= ? AND created_at < ? ORDER BY id",
        (start_text, end_text),
    )
    for row in inspections:
        asset_id = int(row["asset_id"])
        if asset_id not in scope:
            continue
        damage = int(row["damage_cents"])
        for entry in (by_asset[asset_id], by_month[str(row["created_at"])[:7]], totals):
            entry["inspections"] += 1
            entry["failed_inspections"] += row["result"] == "fail"
            entry["inspection_damage_cents"] += damage
            entry["damage_events"] += damage > 0
        if damage > 0:
            band(damage)

    shares, excluded_unattributed_net = _charge_shares(store, start_text, end_text, scope, filtered)
    for share in shares:
        amount = int(share["amount_cents"])
        gross, credits = max(amount, 0), max(-amount, 0)
        targets = [by_month[share["month"]], totals, customer(str(share["customer_code"]))]
        if share["asset_id"] is not None:
            targets.append(by_asset[int(share["asset_id"])])
        for entry in targets:
            entry["charge_gross_cents"] += gross
            entry["charge_credits_cents"] += credits
        if amount > 0:
            damaged_rentals.add(int(share["rental_id"]))
            customer(str(share["customer_code"]))["_damaged_rentals"].add(share["rental_id"])
            if share["asset_id"] is not None:
                by_asset[int(share["asset_id"])]["_damaged_rentals"].add(share["rental_id"])

    claims = store.fetch_all(
        "SELECT cl.asset_id, cl.status, cl.claimed_cents, cl.assessed_cents, cl.created_at, "
        "cl.settled_at, cu.code AS customer_code FROM claims cl "
        "JOIN rentals rt ON rt.id = cl.rental_id JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers cu ON cu.id = r.customer_id "
        "WHERE cl.created_at >= ? AND cl.created_at < ? ORDER BY cl.id",
        (start_text, end_text),
    )
    for row in claims:
        asset_id = int(row["asset_id"])
        if asset_id not in scope:
            continue
        claimed = int(row["claimed_cents"])
        assessed = row["assessed_cents"]
        status = str(row["status"])
        by_status[status]["count"] += 1
        by_status[status]["claimed_cents"] += claimed
        by_status[status]["assessed_cents"] += int(assessed or 0)
        if assessed is not None:
            assessed_claimed += claimed
        claim_targets = (
            by_asset[asset_id],
            by_month[str(row["created_at"])[:7]],
            totals,
            customer(str(row["customer_code"])),
        )
        for entry in claim_targets:
            entry["claims"] += 1
            entry["claimed_cents"] += claimed
            entry["assessed_cents"] += int(assessed or 0)
            entry["damage_events"] += 1
            if status == "settled":
                entry["settled_claims"] += 1
                entry["settled_recovery_cents"] += int(assessed or 0)
                entry["settled_claimed_cents"] += claimed
        band(claimed)
        if status == "settled" and row["settled_at"]:
            opened = parse_instant(str(row["created_at"]), field="created_at")
            settled = parse_instant(str(row["settled_at"]), field="settled_at")
            settlement_lags.append(int((settled - opened).total_seconds()))

    returned_lines = store.fetch_all(
        "SELECT rt.id AS rental_id, rl.asset_id FROM rentals rt "
        "JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id "
        "WHERE rt.returned_at >= ? AND rt.returned_at < ?",
        (start_text, end_text),
    )
    scoped_rentals: set[int] = set()
    for row in returned_lines:
        asset_id = int(row["asset_id"])
        if asset_id not in scope:
            continue
        by_asset[asset_id]["rentals_returned"] += 1
        scoped_rentals.add(int(row["rental_id"]))
    returned = store.fetch_all(
        "SELECT rt.id AS rental_id, rt.returned_at, cu.code AS customer_code FROM rentals rt "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers cu ON cu.id = r.customer_id "
        "WHERE rt.returned_at >= ? AND rt.returned_at < ?",
        (start_text, end_text),
    )
    for row in returned:
        # Unfiltered, a returned rental with no lines still counts;
        # filtered, only rentals carrying an in-scope asset count.
        if filtered and int(row["rental_id"]) not in scoped_rentals:
            continue
        returned_rentals.add(int(row["rental_id"]))
        totals["rentals_returned"] += 1
        by_month[str(row["returned_at"])[:7]]["rentals_returned"] += 1
        customer(str(row["customer_code"]))["rentals_returned"] += 1

    return CohortData(
        by_asset=by_asset,
        by_customer=by_customer,
        by_month=by_month,
        severity=severity,
        totals=totals,
        by_status=by_status,
        assessed_claimed=assessed_claimed,
        settlement_lags=settlement_lags,
        damaged_rentals=damaged_rentals,
        returned_rentals=returned_rentals,
        excluded_unattributed_net=excluded_unattributed_net,
    )
