"""Kit bundle pricing preview: bundle price against component sum.

A kit is booked as one unit but priced, today, as the plain sum of its
components. This module previews a proposed bundle price for one kit
over one hire window -- either a whole percent off the summed daily
rates or a fixed bundle daily rate -- and sets it against hiring the
same components at their register rates, cent for cent, without
writing anything. Folding an agreed bundle price into an actual
reservation stays the caller's step, exactly as with rate cards,
seasonal calendars and contract rates: the preview proves the
arithmetic, it does not promise the price.

Both sides are priced through :func:`kitward.pricing.quote_window`
over the same half-open window, so billable days, the two-hour grace
and any opt-in pricing rule (weekend uplift, long-rental and customer
discounts) apply identically to the bundle and to the components; the
only difference between the two totals is the bundle daily rate. A
percent bundle rate is the summed daily rate minus that percent of
it, rounded half away from zero once per day, so the daily rate shown
is the rate every billable day is charged at. A fixed bundle rate may
price above the component sum; the saving is then negative and is
reported as such, never clamped to zero. The deposit is the plain sum
of the component deposits on both sides: a bundle discount never
touches custody money.

Per-component lines allocate each side's rental total across the
components in proportion to their daily rates by largest remainder,
ties broken by asset code, so the lines sum back to both totals
exactly and each line's saving is the difference of its two
allocations. Components with a zero daily rate allocate nothing while
any component carries a rate; if every rate is zero (or a fixed bundle
rate prices a kit of free components) the total is shared equally by
the same largest-remainder rule. Allocation is presentation of the
two totals, not a per-asset price: booking still snapshots register
rates per line.

Completeness is judged over the whole window, not one instant: a
component is missing when its register status is not ``available``,
when a rental holding it is still out and checked out before the
window ends (an overdue rental holds its assets past its due instant,
so no return is assumed), or when a confirmed/fulfilled reservation,
scheduled/in-progress maintenance order or planned/in-transit transfer
overlaps the window. Overlap is half-open, so a booking ending exactly
when the window starts does not block it, and drafts hold nothing.
The first blocker is reported in the priority order status, rental
out, booking, maintenance, transfer. Unlike quoting, a retired or
lost component does not refuse the preview: it is priced at its
register rate and named missing, because the question being answered
is what the bundle would cost and whether it could actually go out.
An empty kit (only possible through direct table writes) previews at
zero component totals and is never complete. Nothing here writes.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from kitward import pricing, selection
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_pricing_blockers import blockers as _blockers
from kitward.kit_pricing_support import allocate as _allocate
from kitward.kit_pricing_support import bundle_daily_rate as _bundle_daily_rate
from kitward.kit_pricing_support import percent_2dp as _percent_2dp
from kitward.kit_pricing_support import side as _side
from kitward.store import Store
from kitward.validation import require_code

__all__ = [
    "MAX_COMPARE_KITS",
    "compare_kit_bundles",
    "kit_price_preview",
    "kit_price_rows",
]

# One comparison previews at most this many kits; comparing more is a
# catalogue report, not a bundle decision.
MAX_COMPARE_KITS = 100


def kit_price_preview(
    store: Store,
    kit_code: str,
    starts_at: datetime,
    ends_at: datetime,
    *,
    bundle_percent: int | None = None,
    bundle_daily_rate_cents: int | None = None,
    pricing_rule: pricing.PricingRule | None = None,
) -> dict[str, Any]:
    """Preview one kit's bundle price against its components. Read-only.

    Propose exactly one of ``bundle_percent`` (1-90 off the summed
    daily rates) or ``bundle_daily_rate_cents`` (a fixed bundle daily
    rate, which may exceed the component sum). The result carries the
    kit, the canonical window, billable ``days``, the proposed
    ``bundle`` pricing, a ``components`` side and a ``bundle_side``
    (each with daily rate, breakdown, rental, deposit and upfront
    exact cents), ``saving_cents`` and ``saving_percent`` (negative
    when the bundle prices above the components, ``None`` percent when
    the components rent for nothing), completeness over the window
    (``complete``, counts, ``missing`` codes) and one line per
    component with its blocker and its allocated share of both
    rentals. Unknown kits are ``kit_not_found``; a malformed window or
    bundle price is a typed validation refusal. Nothing is written.
    """
    cleaned = require_code(kit_code, field="kit code")
    starts_text, ends_text = selection.checked_window(starts_at, ends_at)
    rule = pricing.checked_pricing_rule(pricing_rule)
    kit = store.fetch_one("SELECT id, code, name FROM kits WHERE code = ?", (cleaned,))
    if kit is None:
        raise NotFoundError(f"no kit with code {cleaned!r}", code="kit_not_found")
    rows = store.fetch_all(
        "SELECT a.id, a.code, a.name, a.status, a.daily_rate_cents, a.deposit_cents, "
        "c.code AS category_code, d.code AS depot_code "
        "FROM kit_items AS ki "
        "JOIN assets AS a ON a.id = ki.asset_id "
        "JOIN categories AS c ON c.id = a.category_id "
        "JOIN depots AS d ON d.id = a.depot_id "
        "WHERE ki.kit_id = ? ORDER BY a.code",
        (kit["id"],),
    )
    rates = [int(row["daily_rate_cents"]) for row in rows]
    deposits = [int(row["deposit_cents"]) for row in rows]
    component_daily = sum(rates)
    bundle_daily, bundle = _bundle_daily_rate(
        component_daily, bundle_percent, bundle_daily_rate_cents
    )
    component_quote = pricing.quote_window(starts_at, ends_at, rates, deposits, rule=rule)
    bundle_quote = pricing.quote_window(
        starts_at, ends_at, [bundle_daily], [sum(deposits)], rule=rule
    )
    blockers = _blockers(store, [int(row["id"]) for row in rows], starts_text, ends_text)
    component_shares = _allocate(component_quote["rental_cents"], rates)
    bundle_shares = _allocate(bundle_quote["rental_cents"], rates)
    lines: list[dict[str, Any]] = []
    for row, component_share, bundle_share in zip(
        rows, component_shares, bundle_shares, strict=True
    ):
        blocker = blockers.get(int(row["id"]))
        if row["status"] != "available":
            blocker = {
                "kind": "status",
                "id": None,
                "status": row["status"],
                "starts_at": None,
                "ends_at": None,
            }
        lines.append(
            {
                "asset_code": row["code"],
                "name": row["name"],
                "category_code": row["category_code"],
                "depot_code": row["depot_code"],
                "status": row["status"],
                "daily_rate_cents": row["daily_rate_cents"],
                "deposit_cents": row["deposit_cents"],
                "available": blocker is None,
                "blocker": blocker,
                "component_rental_cents": component_share,
                "bundle_rental_cents": bundle_share,
                "saving_cents": component_share - bundle_share,
            }
        )
    missing = [str(line["asset_code"]) for line in lines if not line["available"]]
    saving = component_quote["rental_cents"] - bundle_quote["rental_cents"]
    return {
        "kit_code": kit["code"],
        "kit_name": kit["name"],
        "starts_at": starts_text,
        "ends_at": ends_text,
        "days": component_quote["days"],
        "bundle": bundle,
        "components": _side(component_quote, component_daily),
        "bundle_side": _side(bundle_quote, bundle_daily),
        "saving_cents": saving,
        "saving_percent": _percent_2dp(saving, component_quote["rental_cents"]),
        "complete": bool(lines) and not missing,
        "component_count": len(lines),
        "available_count": len(lines) - len(missing),
        "missing_count": len(missing),
        "missing": missing,
        "lines": lines,
    }


def compare_kit_bundles(
    store: Store,
    kit_codes: Sequence[str],
    starts_at: datetime,
    ends_at: datetime,
    *,
    bundle_percent: int | None = None,
    bundle_daily_rate_cents: int | None = None,
    pricing_rule: pricing.PricingRule | None = None,
) -> dict[str, Any]:
    """Preview the same bundle proposal across several kits, best first.

    Kits rank by ``saving_cents`` descending, then bundle rental
    ascending, then kit code, so the largest exact saving leads and
    ties are stable. Naming one kit twice is refused rather than
    ranked twice, a bare string is refused rather than iterated, and
    every kit must exist. Totals sum both rentals and the saving
    across the compared kits; ``complete_count`` counts kits that
    could go out whole over the window. Read-only.
    """
    if isinstance(kit_codes, str) or not isinstance(kit_codes, Sequence):
        raise ValidationError("kit_codes must be a list of codes, not one code", code="bad_code")
    if len(kit_codes) > MAX_COMPARE_KITS:
        raise ValidationError(
            f"a comparison holds at most {MAX_COMPARE_KITS} kits",
            code="too_many_kits",
        )
    cleaned = [require_code(code, field="kit code") for code in kit_codes]
    starts_text, ends_text = selection.checked_window(starts_at, ends_at)
    _bundle_daily_rate(0, bundle_percent, bundle_daily_rate_cents)
    if len(set(cleaned)) != len(cleaned):
        raise ValidationError("a kit is named more than once", code="duplicate_kit")
    previews = [
        kit_price_preview(
            store,
            code,
            starts_at,
            ends_at,
            bundle_percent=bundle_percent,
            bundle_daily_rate_cents=bundle_daily_rate_cents,
            pricing_rule=pricing_rule,
        )
        for code in cleaned
    ]
    previews.sort(
        key=lambda preview: (
            -preview["saving_cents"],
            preview["bundle_side"]["rental_cents"],
            preview["kit_code"],
        )
    )
    return {
        "starts_at": starts_text,
        "ends_at": ends_text,
        "kit_count": len(previews),
        "complete_count": sum(1 for preview in previews if preview["complete"]),
        "component_rental_cents": sum(p["components"]["rental_cents"] for p in previews),
        "bundle_rental_cents": sum(p["bundle_side"]["rental_cents"] for p in previews),
        "saving_cents": sum(p["saving_cents"] for p in previews),
        "previews": previews,
    }


def kit_price_rows(preview: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten one preview's component lines for CSV/table rendering.

    A mapping that is not a preview from :func:`kit_price_preview` is
    refused with ``bad_preview`` rather than rendered as nonsense.
    """
    lines = preview.get("lines") if isinstance(preview, dict) else None
    if not isinstance(lines, list) or "kit_code" not in preview or "saving_cents" not in preview:
        raise ValidationError("expected a kit price preview", code="bad_preview")
    rows: list[dict[str, Any]] = []
    for line in lines:
        if not isinstance(line, dict) or "asset_code" not in line:
            raise ValidationError("expected a kit price preview", code="bad_preview")
        blocker = line.get("blocker") or {}
        rows.append(
            {
                "kit_code": preview["kit_code"],
                "asset_code": line["asset_code"],
                "category_code": line["category_code"],
                "depot_code": line["depot_code"],
                "status": line["status"],
                "available": line["available"],
                "blocker_kind": blocker.get("kind"),
                "daily_rate_cents": line["daily_rate_cents"],
                "deposit_cents": line["deposit_cents"],
                "component_rental_cents": line["component_rental_cents"],
                "bundle_rental_cents": line["bundle_rental_cents"],
                "saving_cents": line["saving_cents"],
            }
        )
    return rows
