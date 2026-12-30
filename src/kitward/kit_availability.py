"""Kit completeness at an instant, with substitute suggestions.

A kit is only as hireable as its least available component. This module
answers, read-only, whether every component of a kit could go out at one
instant, which components are missing and why, and which same-category
assets could stand in for each missing component.

Availability at an instant means all of: the asset register status is
``available``; no rental holding it is still out (an overdue rental
holds its assets past the reservation window, so this is checked
separately); and no confirmed/fulfilled reservation, scheduled or
in-progress maintenance order, or planned/in-transit transfer covers
the instant. Windows are half-open, so a booking ending exactly at the
instant does not block it and one starting exactly at it does. Draft
reservations hold nothing, matching confirmation semantics.

Substitutes are same-category, register-available, unblocked at the
instant, and not already components of the kit. Each physical asset is
suggested at most once across the whole kit: missing components are
served in code order and a suggested asset is withdrawn from later
components. Ranking prefers the missing component's own depot, then the
smallest absolute daily-rate difference, then asset code, so the first
suggestion is the least disruptive swap. Rate and deposit differences
are signed exact cents (substitute minus component). At most three
substitutes are listed per missing component.

An empty kit (only possible through direct table writes, since
creation refuses one) reports ``complete: False`` with no components
rather than vacuously complete. Nothing here writes.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from kitward import selection
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import parse_instant
from kitward.validation import require_code

_FRACTIONAL = re.compile(r"\.\d+")
_MAX_SUBSTITUTES = 3


def _checked_at(at: datetime | str | None) -> str:
    if at is None:
        return selection.checked_instant(datetime.now(timezone.utc), field="at")
    if isinstance(at, str):
        if _FRACTIONAL.search(at):
            raise ValidationError("at must be a whole second", code="bad_time")
        return selection.checked_instant(parse_instant(at, field="at"), field="at")
    return selection.checked_instant(at, field="at")


def first_blocker_record(
    blocking: dict[int, dict[str, Any]], rows: list[dict[str, Any]], kind: str
) -> None:
    """Keep the first blocker seen per asset, in priority order."""
    for row in rows:
        asset_id = int(row["asset_id"])
        if asset_id not in blocking:
            blocking[asset_id] = {
                "kind": kind,
                "id": row["id"],
                "status": row["status"],
                "starts_at": row["starts_at"],
                "ends_at": row["ends_at"],
            }


def blocker_query_rows(
    store: Store,
    ids: str,
    *,
    rental: tuple[str, str] | None,
    start_op: str,
    start_bound: str,
    end_bound: str,
) -> list[tuple[str, list[dict[str, Any]]]]:
    """Blocker rows per kind in priority order, one query each.

    ``rental`` is the (operator, bound) a still-out rental's checkout
    must satisfy, or ``None`` to skip rentals; the other kinds hold
    when ``starts_at <start_op> start_bound`` and ``end_bound`` is
    before their end. Operators are internal constants, never input.
    """
    queries: list[tuple[str, list[dict[str, Any]]]] = []
    if rental is not None:
        queries.append(
            (
                "rental_out",
                store.fetch_all(
                    "SELECT rl.asset_id AS asset_id, r.id AS id, r.status AS status, "  # noqa: S608
                    "r.checked_out_at AS starts_at, r.due_at AS ends_at "
                    "FROM rentals AS r "
                    "JOIN reservation_lines AS rl ON rl.reservation_id = r.reservation_id "
                    "WHERE rl.asset_id IN (SELECT value FROM json_each(?)) "
                    f"AND r.status = 'out' AND r.checked_out_at {rental[0]} ? "
                    "ORDER BY rl.asset_id, r.checked_out_at, r.id",
                    (ids, rental[1]),
                ),
            )
        )
    queries.append(
        (
            "booking",
            store.fetch_all(
                "SELECT rl.asset_id AS asset_id, r.id AS id, r.status AS status, "  # noqa: S608
                "r.starts_at AS starts_at, r.ends_at AS ends_at "
                "FROM reservation_lines AS rl "
                "JOIN reservations AS r ON r.id = rl.reservation_id "
                "WHERE rl.asset_id IN (SELECT value FROM json_each(?)) "
                f"AND r.status IN (?, ?) AND r.starts_at {start_op} ? AND ? < r.ends_at "
                "ORDER BY rl.asset_id, r.starts_at, r.id",
                (ids, *selection.BLOCKING_RESERVATION_STATUSES, start_bound, end_bound),
            ),
        )
    )
    for kind, table, statuses in (
        ("maintenance", "maintenance_orders", selection.BLOCKING_MAINTENANCE_STATUSES),
        ("transfer", "transfers", selection.BLOCKING_TRANSFER_STATUSES),
    ):
        queries.append(
            (
                kind,
                store.fetch_all(
                    "SELECT asset_id, id, status, starts_at, ends_at "  # noqa: S608
                    f"FROM {table} "
                    "WHERE asset_id IN (SELECT value FROM json_each(?)) "
                    f"AND status IN (?, ?) AND starts_at {start_op} ? AND ? < ends_at "
                    "ORDER BY asset_id, starts_at, id",
                    (ids, *statuses, start_bound, end_bound),
                ),
            )
        )
    return queries


def first_blockers(
    store: Store,
    asset_ids: list[int],
    *,
    rental: tuple[str, str],
    start_op: str,
    start_bound: str,
    end_bound: str,
) -> dict[int, dict[str, Any]]:
    """First blocker per asset, in priority order, set-based."""
    if not asset_ids:
        return {}
    blocking: dict[int, dict[str, Any]] = {}
    for kind, rows in blocker_query_rows(
        store,
        json.dumps(asset_ids),
        rental=rental,
        start_op=start_op,
        start_bound=start_bound,
        end_bound=end_bound,
    ):
        first_blocker_record(blocking, rows, kind)
    return blocking


def _blockers(store: Store, asset_ids: list[int], at_text: str) -> dict[int, dict[str, Any]]:
    """First blocker per asset at the instant, in priority order."""
    return first_blockers(
        store,
        asset_ids,
        rental=("<=", at_text),
        start_op="<=",
        start_bound=at_text,
        end_bound=at_text,
    )


def _component(row: dict[str, Any], blocker: dict[str, Any] | None) -> dict[str, Any]:
    if row["status"] != "available":
        blocker = {
            "kind": "status",
            "id": None,
            "status": row["status"],
            "starts_at": None,
            "ends_at": None,
        }
    return {
        "asset_code": row["code"],
        "name": row["name"],
        "category_code": row["category_code"],
        "depot_code": row["depot_code"],
        "status": row["status"],
        "daily_rate_cents": row["daily_rate_cents"],
        "deposit_cents": row["deposit_cents"],
        "available": blocker is None,
        "blocker": blocker,
    }


def _substitutes(
    store: Store, missing: list[dict[str, Any]], component_ids: set[int], at_text: str
) -> dict[str, list[dict[str, Any]]]:
    if not missing:
        return {}
    category_codes = json.dumps(sorted({str(item["category_code"]) for item in missing}))
    candidates = store.fetch_all(
        "SELECT a.id, a.code, a.name, a.daily_rate_cents, a.deposit_cents, "
        "c.code AS category_code, d.code AS depot_code "
        "FROM assets AS a "
        "JOIN categories AS c ON c.id = a.category_id "
        "JOIN depots AS d ON d.id = a.depot_id "
        "WHERE c.code IN (SELECT value FROM json_each(?)) AND a.status = 'available' "
        "ORDER BY a.code",
        (category_codes,),
    )
    candidates = [row for row in candidates if int(row["id"]) not in component_ids]
    blocked = _blockers(store, [int(row["id"]) for row in candidates], at_text)
    free = [row for row in candidates if int(row["id"]) not in blocked]

    suggested: dict[str, list[dict[str, Any]]] = {}
    used: set[int] = set()
    for item in missing:
        pool = [
            row
            for row in free
            if row["category_code"] == item["category_code"] and int(row["id"]) not in used
        ]
        pool.sort(
            key=lambda row: (
                row["depot_code"] != item["depot_code"],
                abs(int(row["daily_rate_cents"]) - int(item["daily_rate_cents"])),
                str(row["code"]),
            )
        )
        chosen = pool[:_MAX_SUBSTITUTES]
        used.update(int(row["id"]) for row in chosen)
        suggested[str(item["asset_code"])] = [
            {
                "asset_code": row["code"],
                "name": row["name"],
                "depot_code": row["depot_code"],
                "same_depot": row["depot_code"] == item["depot_code"],
                "daily_rate_cents": row["daily_rate_cents"],
                "deposit_cents": row["deposit_cents"],
                "daily_rate_delta_cents": int(row["daily_rate_cents"])
                - int(item["daily_rate_cents"]),
                "deposit_delta_cents": int(row["deposit_cents"]) - int(item["deposit_cents"]),
            }
            for row in chosen
        ]
    return suggested


def kit_status(store: Store, kit_code: str, at: datetime | str | None = None) -> dict[str, Any]:
    """Completeness of one kit at an instant (default: now). Read-only.

    Returns the kit, the judged instant, whether it is ``complete``
    (at least one component and every component available), component
    rows in code order with their blocker when unavailable, the
    ``missing`` component codes, exact component rate/deposit totals,
    and per-missing-component substitute suggestions. Unknown kits are
    ``kit_not_found``; a naive or fractional instant is ``bad_time``.
    """
    cleaned = require_code(kit_code, field="kit code")
    at_text = _checked_at(at)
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
    blockers = _blockers(store, [int(row["id"]) for row in rows], at_text)
    components = [_component(row, blockers.get(int(row["id"]))) for row in rows]
    missing = [item for item in components if not item["available"]]
    substitutes = _substitutes(store, missing, {int(row["id"]) for row in rows}, at_text)
    for item in missing:
        item["substitutes"] = substitutes.get(str(item["asset_code"]), [])
    return {
        "kit_code": kit["code"],
        "kit_name": kit["name"],
        "at": at_text,
        "complete": bool(components) and not missing,
        "component_count": len(components),
        "available_count": len(components) - len(missing),
        "missing_count": len(missing),
        "missing": [item["asset_code"] for item in missing],
        "components": components,
        "daily_rate_cents": sum(int(item["daily_rate_cents"]) for item in components),
        "deposit_cents": sum(int(item["deposit_cents"]) for item in components),
        "substitutable": bool(missing) and all(item["substitutes"] for item in missing),
    }


def all_kit_statuses(store: Store, at: datetime | str | None = None) -> dict[str, Any]:
    """Completeness of every kit at one instant, kits in code order."""
    at_text = _checked_at(at)
    codes = [str(row["code"]) for row in store.fetch_all("SELECT code FROM kits ORDER BY code")]
    kits = [kit_status(store, code, at_text) for code in codes]
    return {
        "at": at_text,
        "kit_count": len(kits),
        "complete_count": sum(1 for kit in kits if kit["complete"]),
        "incomplete": [kit["kit_code"] for kit in kits if not kit["complete"]],
        "kits": kits,
    }
