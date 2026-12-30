"""Customer rate cards: negotiated daily rates without a rate-card table.

The card lives with the caller, not in the database: every call takes a
mapping with two optional scopes, for example::

    {
        "customers": {"CUST-1": {"percent": 10}},
        "categories": {"POWER": {"daily_rate_cents": 8000}},
    }

A rule carries exactly one of ``percent`` (1-90, taken off the asset's
standard daily rate) or ``daily_rate_cents`` (a fixed daily rate that
replaces the standard one outright, higher or lower). For each asset
the most specific rule wins: a rule naming the customer beats a rule
naming the asset's category, which beats the standard rate. The losing
rule is not combined with the winner — a customer percent and a
category fixed rate never stack, so the price a line carries always
traces to exactly one rule, named in the line's ``applied_scope``.

Percent rules round per asset per day: the card daily rate is the
standard rate minus ``percent_of(standard, percent)``, rounded half
away from zero, and the line total is that daily rate times the
billable days. Rounding once per day rather than once per line keeps
the card rate a real daily rate the customer could be quoted, and it
agrees with how a reservation snapshots a daily rate per line.

:func:`price_preview` prices a window at card rates beside the
standard price and writes nothing. It is a price check only: it does
not assess availability (that is :mod:`kitward.quotes`), a blocked
customer can be previewed and is flagged ``customer_blocked``, and an
asset in maintenance is priced, exactly as a quote prices it. Retired
or lost assets are refused, as everywhere else. Deposits are never
adjusted by a card; a deposit is held, not earned.

Limits of the no-table design, stated plainly:

- The card is whatever the caller passes on each call. Editing it
  changes prices from then on; nothing here records which card priced
  a past preview, and folding a card rate into a reservation is the
  caller's job — bookings snapshot the standard rate unless the
  caller acts on the preview.
- Rules naming customers or categories that do not exist, or that
  simply do not apply to this preview, are ignored rather than
  refused: a card is a standing price list for many customers, so
  most of it is legitimately unused on any one call. The cost is
  that a mistyped category code prices at standard instead of
  erroring; :func:`validate_rate_card` normalises the card so the
  caller can eyeball exactly what will be applied.
- There is no validity window, usage cap or approval step. A card
  rule applies whenever the caller presents it, which makes the
  caller — and whoever can edit their card file — the authority on
  who gets negotiated rates.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from kitward import ledger, pricing, selection
from kitward.asset_report_support import category_codes as _category_codes
from kitward.rate_cards_definitions import validate_rate_card
from kitward.rate_cards_definitions import validated as _validated
from kitward.store import Store
from kitward.trend_support import checked_asset_codes as _checked_asset_codes
from kitward.validation import require_code

__all__ = ["price_preview", "validate_rate_card"]

_MAX_SELECTION = 1000


def price_preview(
    store: Store,
    customer_code: str,
    asset_codes: Sequence[str],
    starts_at: datetime,
    ends_at: datetime,
    rate_card: Mapping[str, Any],
) -> dict[str, Any]:
    """Price a window at card rates beside the standard price.

    The customer and every named asset must exist, naming one asset
    twice is refused, and retired or lost assets cannot be previewed
    — the same selection rules as drafting a reservation, minus kits.
    Billable days follow the standard two-hour grace, so the standard
    side agrees cent-for-cent with a plain quote of the same window.

    Each line names the asset and its category, the standard and card
    daily rates, which scope supplied the card rate (``customer``,
    ``category`` or ``standard`` when no rule applied) with the rule's
    kind and percent, and the exact line totals with
    ``saving_cents`` (standard minus card, negative when a fixed
    override prices above standard). Totals carry both rental prices,
    the saving, the unadjusted deposit, and both upfront sums.
    Nothing is written: no reservation, no audit row.
    """
    card = _validated(rate_card)
    checked_customer = require_code(customer_code, field="customer_code")
    starts_text, ends_text = selection.checked_window(starts_at, ends_at)
    wanted = _checked_asset_codes(asset_codes)

    customer = selection.customer_row(store, checked_customer)
    selected = selection.expand_selection(store, wanted, [])
    category_by_id = _category_codes(store, selected)
    customer_rule = card.customers.get(checked_customer)

    standard = pricing.quote_window(
        starts_at,
        ends_at,
        [int(asset["daily_rate_cents"]) for asset in selected],
        [int(asset["deposit_cents"]) for asset in selected],
    )
    days = standard["days"]

    lines: list[dict[str, Any]] = []
    card_daily_rates: list[int] = []
    for asset in selected:
        standard_daily = int(asset["daily_rate_cents"])
        category_code = category_by_id[int(asset["id"])]
        rule = customer_rule if customer_rule is not None else card.categories.get(category_code)
        card_daily = rule.card_daily_rate_cents(standard_daily) if rule else standard_daily
        card_daily_rates.append(card_daily)
        lines.append(
            {
                "asset_code": asset["code"],
                "category_code": category_code,
                "standard_daily_rate_cents": standard_daily,
                "card_daily_rate_cents": card_daily,
                "applied_scope": rule.scope if rule else "standard",
                "kind": rule.kind if rule else None,
                "percent": rule.percent if rule else None,
                "standard_cents": days * standard_daily,
                "card_cents": days * card_daily,
                "saving_cents": days * (standard_daily - card_daily),
            }
        )

    card_quote = pricing.quote_window(
        starts_at,
        ends_at,
        card_daily_rates,
        [int(asset["deposit_cents"]) for asset in selected],
    )
    standard_rental = ledger.require_storable_cents(
        standard["rental_cents"], field="standard_rental_cents"
    )
    card_rental = ledger.require_storable_cents(
        card_quote["rental_cents"], field="card_rental_cents"
    )
    deposit = standard["deposit_cents"]
    return {
        "customer_code": checked_customer,
        "customer_blocked": bool(customer["blocked"]),
        "starts_at": starts_text,
        "ends_at": ends_text,
        "days": days,
        "lines": lines,
        "standard_rental_cents": standard_rental,
        "card_rental_cents": card_rental,
        "saving_cents": standard_rental - card_rental,
        "deposit_cents": deposit,
        "standard_upfront_cents": standard_rental + deposit,
        "card_upfront_cents": card_rental + deposit,
    }
