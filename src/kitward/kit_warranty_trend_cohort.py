"""Kit warranty trend cohort: claim aggregation per kit and month.

Claims come from the claims register itself, so readable and
unreadable markers are judged exactly as everywhere else; only
the opened instant decides window membership, and current kit
membership decides attribution. Beside the kit-attributed cells,
``distinct`` counts each claim on a kitted asset once and
``unkitted`` the claims on assets in no kit, so the two
reconcile exactly to every claim opened in the window.
"""

from __future__ import annotations

from typing import Any

from kitward import warranty_claims
from kitward.asset_warranty_trend import _SUM_KEYS, _add_claim, _blank_month
from kitward.scoped_trend_support import aggregate_setup, finish_beside_counts, finish_seen_counts
from kitward.store import Store

PREFIXES = ("distinct", "unkitted")


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    kits_of_asset: dict[int, list[int]],
) -> dict[str, Any]:
    """Per-kit monthly claims, plus distinct/unkitted reconciliation."""
    blank, monthly, _scope_rentals_by_month, _window_rentals = aggregate_setup(segments)
    documents_seen: dict[tuple[int, str], set[int]] = {}
    assets_seen: dict[tuple[int, str], set[int]] = {}
    beside = {
        prefix: {month: _blank_month(segment) for month, segment in blank.items()}
        for prefix in PREFIXES
    }
    beside_documents: dict[tuple[str, str], set[int]] = {}
    beside_assets: dict[tuple[str, str], set[int]] = {}
    window = dict.fromkeys(_SUM_KEYS, 0)
    claims, unreadable = warranty_claims._claims(store)
    for claim in claims:
        opened_at = str(claim["opened_at"])
        if not start_text <= opened_at < end_text:
            continue
        _add_claim(window, claim)
        asset_id = int(claim["asset_id"])
        month = opened_at[:7]
        kit_ids = kits_of_asset.get(asset_id, [])
        prefix = "distinct" if kit_ids else "unkitted"
        _add_claim(beside[prefix][month], claim)
        beside_documents.setdefault((prefix, month), set()).add(
            int(claim["warranty_document"]["id"])
        )
        beside_assets.setdefault((prefix, month), set()).add(asset_id)
        for kit_id in kit_ids:
            cell = monthly.setdefault((kit_id, month), _blank_month(blank[month]))
            _add_claim(cell, claim)
            documents_seen.setdefault((kit_id, month), set()).add(
                int(claim["warranty_document"]["id"])
            )
            assets_seen.setdefault((kit_id, month), set()).add(asset_id)
    finish_seen_counts(
        monthly, {"document_count": documents_seen, "claimed_asset_count": assets_seen}
    )
    finish_beside_counts(
        beside,
        {
            "document_count": {
                prefix: {month: beside_documents.get((prefix, month), set()) for month in blank}
                for prefix in PREFIXES
            },
            "claimed_asset_count": {
                prefix: {month: beside_assets.get((prefix, month), set()) for month in blank}
                for prefix in PREFIXES
            },
        },
    )
    claimed_assets: dict[int, set[int]] = {}
    for (kit_id, _month), seen in assets_seen.items():
        claimed_assets.setdefault(kit_id, set()).update(seen)
    return dict(
        monthly=monthly,
        beside=beside,
        claimed_assets={kit_id: len(seen) for kit_id, seen in claimed_assets.items()},
        window=window,
        unreadable_records=unreadable,
    )
