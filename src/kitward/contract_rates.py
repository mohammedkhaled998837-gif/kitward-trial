"""Long-term contract rates, recorded as audit markers without a table.

A contract binds one customer to one asset category for a stated
window at a negotiated daily rate: either ``percent`` (1-90) off the
standard daily rate, or a fixed ``daily_rate_cents`` replacing it
outright, higher or lower. Each contract is one audit row on the
customer under ``contract_rate.recorded``. Windows are half-open
``[starts_at, ends_at)``, so a renewal starting when the old contract
ends touches rather than overlaps; two contracts for the same
customer and category may never overlap (refused inside the write
transaction), so at any instant at most one contract prices that
pair. Other categories or customers overlap freely. Unlike
:mod:`kitward.rate_cards` (caller-held, no validity window), a
contract is recorded once with its window, and
:func:`expiring_contracts` is the renewal warning list.

:func:`price_preview` prices a hire beside the standard price and
writes nothing. Each billable day (standard two-hour grace) is
judged by its 24-hour block-start instant: inside a contract window
it prices at the contract rate, outside at standard, so a hire
straddling an expiry splits exactly. Percent contracts round per
asset per day, half away from zero. Deposits are never adjusted.
Availability is not assessed; a blocked customer is flagged, and
retired or lost assets are refused.

A marker that cannot be read back as a well-formed contract is
counted unreadable in listings, and recording or previewing for
that customer refuses rather than risk a hidden overlap or a false
price. Limits: no cancellation or amendment step; folding a
contract rate into a reservation is the caller's job; a contract
prices only its own category, other lines price at standard.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from kitward import ledger, pricing, selection
from kitward.asset_report_support import category_codes as _category_codes
from kitward.contract_rates_register import (
    MAX_WITHIN_DAYS,
    expiring_contracts,
    list_contracts,
    record_contract,
)
from kitward.contract_rates_register import customer_row as _customer_row
from kitward.contract_records import CONTRACT_ACTION
from kitward.contract_records import contracts as _contracts
from kitward.contract_records import refuse_unreadable as _refuse_unreadable
from kitward.errors import ValidationError
from kitward.money import percent_of
from kitward.store import Store
from kitward.trend_support import checked_asset_codes as _checked_asset_codes
from kitward.validation import require_code

__all__ = [
    "CONTRACT_ACTION",
    "MAX_WITHIN_DAYS",
    "expiring_contracts",
    "list_contracts",
    "price_preview",
    "record_contract",
]

_MAX_SELECTION = 1000
_MAX_PREVIEW_DAYS = 3660


def _contract_daily_rate(contract: dict[str, Any], standard_daily: int) -> int:
    if contract["percent"] is not None:
        return standard_daily - percent_of(standard_daily, int(contract["percent"]))
    return int(contract["daily_rate_cents"])


def price_preview(
    store: Store,
    customer_code: str,
    asset_codes: Sequence[str],
    starts_at: datetime,
    ends_at: datetime,
) -> dict[str, Any]:
    """Price a hire window at contract rates beside the standard price.

    Same selection rules as drafting a reservation, minus kits.
    Each line carries contract/standard day counts, exact totals with
    ``saving_cents`` (negative when a fixed contract prices above
    standard), and the contracts that priced at least one day.
    Nothing is written.
    """
    checked_customer = require_code(customer_code, field="customer_code")
    starts_text, ends_text = selection.checked_window(starts_at, ends_at)
    wanted = _checked_asset_codes(asset_codes)

    customer = _customer_row(store, checked_customer)
    contracts, unreadable = _contracts(store, int(customer["id"]))
    _refuse_unreadable(customer, unreadable)
    selected = selection.expand_selection(store, wanted, [])
    category_by_id = _category_codes(store, selected)

    standard = pricing.quote_window(
        starts_at,
        ends_at,
        [int(asset["daily_rate_cents"]) for asset in selected],
        [int(asset["deposit_cents"]) for asset in selected],
    )
    days = standard["days"]
    if days > _MAX_PREVIEW_DAYS:
        raise ValidationError(
            f"a preview covers at most {_MAX_PREVIEW_DAYS} billable days, got {days}",
            code="bad_window",
        )
    first_block = starts_at.astimezone(timezone.utc)

    by_category: dict[str, list[dict[str, Any]]] = {}
    for contract in contracts:
        by_category.setdefault(str(contract["category_code"]), []).append(contract)

    lines: list[dict[str, Any]] = []
    contract_rental = 0
    for asset in selected:
        standard_daily = int(asset["daily_rate_cents"])
        category_code = category_by_id[int(asset["id"])]
        candidates = by_category.get(category_code, [])
        applied: dict[int, dict[str, Any]] = {}
        contract_days = 0
        contract_cents = 0
        index = 0
        for day in range(days):
            block_start = first_block + timedelta(days=day)
            while index < len(candidates) and candidates[index]["_ends"] <= block_start:
                index += 1
            covering = candidates[index] if index < len(candidates) else None
            if covering is None or not covering["_starts"] <= block_start:
                continue
            daily = _contract_daily_rate(covering, standard_daily)
            contract_days += 1
            contract_cents += daily
            entry = applied.setdefault(
                int(covering["audit_id"]),
                {
                    "audit_id": int(covering["audit_id"]),
                    "reference": covering["reference"],
                    "kind": covering["kind"],
                    "percent": covering["percent"],
                    "contract_daily_rate_cents": daily,
                    "starts_at": covering["starts_at"],
                    "ends_at": covering["ends_at"],
                    "days": 0,
                },
            )
            entry["days"] += 1
        standard_days = days - contract_days
        preview_cents = contract_cents + standard_days * standard_daily
        contract_rental += preview_cents
        lines.append(
            {
                "asset_code": asset["code"],
                "category_code": category_code,
                "standard_daily_rate_cents": standard_daily,
                "contract_days": contract_days,
                "standard_days": standard_days,
                "fully_covered": contract_days == days,
                "contracts": list(applied.values()),
                "standard_cents": days * standard_daily,
                "contract_cents": preview_cents,
                "saving_cents": days * standard_daily - preview_cents,
            }
        )

    standard_rental = ledger.require_storable_cents(
        standard["rental_cents"], field="standard_rental_cents"
    )
    contract_rental = ledger.require_storable_cents(contract_rental, field="contract_rental_cents")
    deposit = standard["deposit_cents"]
    return {
        "customer_code": checked_customer,
        "customer_blocked": bool(customer["blocked"]),
        "starts_at": starts_text,
        "ends_at": ends_text,
        "days": days,
        "lines": lines,
        "fully_covered": all(line["fully_covered"] for line in lines),
        "standard_rental_cents": standard_rental,
        "contract_rental_cents": contract_rental,
        "saving_cents": standard_rental - contract_rental,
        "deposit_cents": deposit,
        "standard_upfront_cents": standard_rental + deposit,
        "contract_upfront_cents": contract_rental + deposit,
    }
