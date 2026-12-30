"""Purchase-register loading for fuel tracking.

Split from kitward.fuel_tracking at the loading seam: reading the
purchase markers back out of the audit log, counting the ones whose
detail cannot be read, and keeping only those bought in the window.
Recording purchases and the consumption report stay in the parent
module.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import markers
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

_PURCHASE_ACTION = "fuel.purchase"


def _purchase_rows(
    store: Store, start: datetime, end: datetime, asset_id: int | None
) -> tuple[list[dict[str, Any]], int]:
    """Readable purchases bought in the window, and the unreadable count.

    A marker whose detail cannot be read, or whose figures are not
    the shapes :func:`record_purchase` writes, is counted and left
    out of every total: guessing at money is worse than naming the
    gap. Only direct database writes can produce one.
    """
    rows = store.fetch_all(
        "SELECT audit_log.id AS id, audit_log.actor AS actor, "
        "audit_log.detail AS detail, assets.id AS asset_id, "
        "assets.code AS asset_code FROM audit_log "
        "JOIN assets ON assets.id = audit_log.entity_id "
        "WHERE audit_log.action = ? AND audit_log.entity = 'asset' "
        "AND (? IS NULL OR assets.id = ?) ORDER BY audit_log.id",
        (_PURCHASE_ACTION, asset_id, asset_id),
    )
    purchases: list[dict[str, Any]] = []
    unreadable = 0
    for row in rows:
        detail = markers.parse_detail(row)
        if detail is None or not _readable(detail):
            unreadable += 1
            continue
        bought_at = parse_instant(str(detail["bought_at"]))
        if not start <= bought_at < end:
            continue
        purchases.append(
            {
                "id": int(row["id"]),
                "asset_id": int(row["asset_id"]),
                "asset_code": row["asset_code"],
                "millilitres": int(detail["millilitres"]),
                "total_cost_cents": int(detail["total_cost_cents"]),
                "bought_at": format_instant(bought_at),
                "supplier": str(detail.get("supplier", "")),
                "note": str(detail.get("note", "")),
                "recorded_by": row["actor"],
            }
        )
    purchases.sort(key=lambda purchase: (purchase["bought_at"], purchase["id"]))
    return purchases, unreadable


def _readable(detail: dict[str, Any]) -> bool:
    volume = detail.get("millilitres")
    cost = detail.get("total_cost_cents")
    bought_at = detail.get("bought_at")
    if isinstance(volume, bool) or not isinstance(volume, int) or volume <= 0:
        return False
    if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
        return False
    if not isinstance(bought_at, str):
        return False
    try:
        parse_instant(bought_at)
    except ValidationError:
        return False
    return True
