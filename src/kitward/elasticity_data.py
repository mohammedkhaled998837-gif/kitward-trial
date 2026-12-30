"""Data loading for rate-change impact analysis.

Split from kitward.price_elasticity at the loading seam: assets in
scope and their parsed rate-change markers.
"""

from __future__ import annotations

from typing import Any

from kitward import price_history
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.validation import require_code

Row = dict[str, Any]


def _assets(store: Store, asset_code: str | None, category_code: str | None) -> list[Row]:
    """Assets in scope, code order, with depot and category codes."""
    clauses: list[str] = []
    params: list[Any] = []
    if asset_code is not None:
        clauses.append("a.code = ?")
        params.append(require_code(asset_code, field="asset_code"))
    if category_code is not None:
        code = require_code(category_code, field="category_code")
        if store.fetch_one("SELECT id FROM categories WHERE code = ?", (code,)) is None:
            raise NotFoundError(f"no category with code {code!r}", code="category_not_found")
        clauses.append("c.code = ?")
        params.append(code)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.fetch_all(
        "SELECT a.id, a.code, a.status, a.daily_rate_cents, a.created_at, "  # noqa: S608
        "d.code AS depot_code, c.code AS category_code FROM assets a "
        "JOIN depots d ON d.id = a.depot_id JOIN categories c ON c.id = a.category_id "
        f"{where} ORDER BY a.code",
        tuple(params),
    )
    if asset_code is not None and not rows:
        raise NotFoundError(f"no asset with code {asset_code!r}", code="asset_not_found")
    return rows


def _changes_by_asset(store: Store, assets: list[Row]) -> dict[int, list[Row]]:
    """Parsed rate-change markers per asset id, in recording order."""
    grouped: dict[int, list[Row]] = {int(a["id"]): [] for a in assets}
    if not assets:
        return grouped
    placeholders = ", ".join("?" for _ in assets)
    rows = store.fetch_all(
        "SELECT id, entity_id, actor, detail, created_at FROM audit_log "  # noqa: S608
        "WHERE entity = 'asset' AND action = ? "
        f"AND entity_id IN ({placeholders}) ORDER BY id",
        (price_history.RATE_CHANGE_ACTION, *[int(a["id"]) for a in assets]),
    )
    codes = {int(a["id"]): str(a["code"]) for a in assets}
    for row in rows:
        grouped[int(row["entity_id"])].append(
            price_history._parse_marker(row, codes[int(row["entity_id"])])
        )
    return grouped


def _history_sound(asset: Row, changes: list[Row]) -> bool:
    """True when the marker chain parses and matches the register."""
    matches = not changes or int(asset["daily_rate_cents"]) == int(
        changes[-1]["new_daily_rate_cents"]
    )
    return matches and not price_history._chain_break(changes)
