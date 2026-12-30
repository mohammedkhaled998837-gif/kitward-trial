"""Depot stocktake: counted assets against the register.

A stocktake compares the asset codes physically seen at one depot with
the assets the register expects there. Expected means registered at
that depot with a live status: ``available`` or ``maintenance``.
Retired and lost assets are not expected anywhere, so seeing one is a
discrepancy to investigate, not a match.

Three kinds of discrepancy are kept apart because they mean different
things on the ground:

- *Missing*: expected at the depot but not seen.
- *Unexpected*: seen at the depot but not expected there, either
  because the register places it at another depot or because it is
  retired or lost. The entry says which, and where the register
  thinks it belongs.
- *Unknown*: a seen code with no asset behind it at all. That is a
  scanning or transcription error, so it is refused with a typed
  error instead of being reported as a discrepancy; fix the count
  and run it again. Duplicate codes in one count are refused the
  same way.

:func:`stocktake` only reports; it writes nothing.
:func:`record_stocktake` runs the same comparison and marks it
verified in the audit trail, with the matched, missing and
unexpected codes in the audit detail, so a later reader can see
exactly what was counted. Recording a count with discrepancies is
allowed and often the point: the audit row is the evidence, not a
claim that everything matched.

:func:`fleet_stocktake` counts several depots at once. Only the
depots named in the mapping are counted; registered depots absent
from it are listed as uncounted rather than silently treated as
empty. The same asset seen at two depots is refused, since one
physical asset cannot be in two places.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.registry import ASSET_STATUSES
from kitward.store import Store
from kitward.validation import require_actor, require_code

# Statuses expected on the shelf. Retired and lost assets stay on the
# register for history but are never expected at a depot.
EXPECTED_STATUSES = ("available", "maintenance")


def _checked_seen(seen_asset_codes: Sequence[str], *, where: str) -> list[str]:
    """Validate one depot's seen codes: real codes, each at most once."""
    if isinstance(seen_asset_codes, (str, bytes)) or not isinstance(seen_asset_codes, Sequence):
        raise ValidationError(f"{where} must be a list of asset codes", code="bad_codes")
    codes = [require_code(code, field="asset code") for code in seen_asset_codes]
    duplicates = sorted({code for code in codes if codes.count(code) > 1})
    if duplicates:
        raise ValidationError(
            f"{where} lists asset codes more than once: {', '.join(duplicates)}",
            code="duplicate_asset",
        )
    return codes


def _stored_text(value: object, field: str) -> str:
    """A stored text column, refusing corrupt non-text instead of guessing."""
    if not isinstance(value, str):
        raise ValidationError(f"stored {field} is corrupt", code="bad_stocktake")
    return value


def _depot_row(store: Store, depot_code: str) -> dict[str, Any]:
    cleaned = require_code(depot_code, field="depot code")
    row = store.fetch_one("SELECT id, code, name, active FROM depots WHERE code = ?", (cleaned,))
    if row is None:
        raise NotFoundError(f"no depot with code {cleaned!r}", code="depot_not_found")
    _stored_text(row["code"], "depot code")
    _stored_text(row["name"], "depot name")
    return row


def _asset_entry(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": _stored_text(row["code"], "asset code"),
        "name": _stored_text(row["name"], "asset name"),
        "status": _stored_text(row["status"], "asset status"),
        "depot_code": _stored_text(row["depot_code"], "depot code"),
    }


def _by_status(rows: list[dict[str, Any]], statuses: Sequence[str]) -> dict[str, int]:
    counts = {status: 0 for status in statuses}
    for row in rows:
        counts[_stored_text(row["status"], "asset status")] += 1
    return counts


def _compare(store: Store, depot: dict[str, Any], seen_codes: list[str]) -> dict[str, Any]:
    """The comparison itself, once depot and seen codes are validated."""
    expected_rows = store.fetch_all(
        "SELECT assets.code, assets.name, assets.status, depots.code AS depot_code "
        "FROM assets JOIN depots ON depots.id = assets.depot_id "
        "WHERE assets.depot_id = ? AND assets.status IN (?, ?) ORDER BY assets.code",
        (depot["id"], *EXPECTED_STATUSES),
    )
    seen_rows: list[dict[str, Any]] = []
    if seen_codes:
        # Seen codes travel as one bound JSON array expanded by
        # json_each, so the SQL text never depends on the count size.
        seen_rows = store.fetch_all(
            "SELECT assets.code, assets.name, assets.status, depots.code AS depot_code "
            "FROM assets JOIN depots ON depots.id = assets.depot_id "
            "WHERE assets.code IN (SELECT value FROM json_each(?)) ORDER BY assets.code",
            (json.dumps(seen_codes),),
        )
    unknown = sorted(
        set(seen_codes) - {_stored_text(row["code"], "asset code") for row in seen_rows}
    )
    if unknown:
        raise NotFoundError(
            f"no asset with code {', '.join(repr(code) for code in unknown)}",
            code="asset_not_found",
        )

    expected_codes = {_stored_text(row["code"], "asset code") for row in expected_rows}
    seen_code_set = set(seen_codes)
    matched = [_asset_entry(row) for row in expected_rows if row["code"] in seen_code_set]
    missing = [_asset_entry(row) for row in expected_rows if row["code"] not in seen_code_set]
    unexpected = []
    for row in seen_rows:
        if row["code"] in expected_codes:
            continue
        entry = _asset_entry(row)
        if row["status"] in ("retired", "lost"):
            entry["reason"] = _stored_text(row["status"], "asset status")
        else:
            entry["reason"] = "other_depot"
        unexpected.append(entry)

    return {
        "depot_code": _stored_text(depot["code"], "depot code"),
        "depot_name": _stored_text(depot["name"], "depot name"),
        "depot_active": bool(depot["active"]),
        "expected": [_asset_entry(row) for row in expected_rows],
        "seen": [_asset_entry(row) for row in seen_rows],
        "matched": matched,
        "missing": missing,
        "unexpected": unexpected,
        "expected_count": len(expected_rows),
        "seen_count": len(seen_rows),
        "matched_count": len(matched),
        "missing_count": len(missing),
        "unexpected_count": len(unexpected),
        "expected_by_status": _by_status(expected_rows, EXPECTED_STATUSES),
        "seen_by_status": _by_status(seen_rows, ASSET_STATUSES),
        "missing_by_status": _by_status(missing, EXPECTED_STATUSES),
        "clean": not missing and not unexpected,
    }


def stocktake(store: Store, depot_code: str, seen_asset_codes: Sequence[str]) -> dict[str, Any]:
    """Compare seen asset codes with what a depot should hold. Read-only.

    Expected assets are those registered at the depot as ``available``
    or ``maintenance``. Unknown or duplicated seen codes and an
    unknown depot are typed errors; everything else is reported, with
    ``clean`` true only when nothing is missing or unexpected.
    """
    depot = _depot_row(store, depot_code)
    seen = _checked_seen(seen_asset_codes, where="seen_asset_codes")
    return _compare(store, depot, seen)


def record_stocktake(
    store: Store, actor: str, depot_code: str, seen_asset_codes: Sequence[str]
) -> dict[str, Any]:
    """Run a stocktake and mark it verified in the audit trail.

    The audit detail carries the counts and the matched, missing and
    unexpected codes, so the record stands on its own. A count with
    discrepancies records exactly the same way; only invalid input
    (unknown depot, unknown or duplicated codes, blank actor) is
    refused, and a refusal writes no audit row.
    """
    actor = require_actor(actor)
    depot = _depot_row(store, depot_code)
    seen = _checked_seen(seen_asset_codes, where="seen_asset_codes")
    with store.transaction():
        result = _compare(store, depot, seen)
        matched = ", ".join(entry["code"] for entry in result["matched"]) or "none"
        missing = ", ".join(entry["code"] for entry in result["missing"]) or "none"
        unexpected = ", ".join(entry["code"] for entry in result["unexpected"]) or "none"
        store.audit(
            actor,
            "stocktake.record",
            "depot",
            int(depot["id"]),
            f"expected {result['expected_count']}, seen {result['seen_count']}, "
            f"matched {result['matched_count']} ({matched}), "
            f"missing {result['missing_count']} ({missing}), "
            f"unexpected {result['unexpected_count']} ({unexpected})",
        )
    result["recorded"] = True
    return result


def fleet_stocktake(store: Store, seen_by_depot: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """Stocktake several depots from a depot-code to seen-codes mapping.

    Depots are reported in code order with fleet totals. Registered
    depots absent from the mapping are named in ``uncounted_depots``
    and excluded from the totals; ``complete`` is true only when
    every registered depot was counted, and ``clean`` only when no
    counted depot has a discrepancy. One asset seen at two depots,
    an unknown depot, and the single-depot refusals all apply.
    Read-only, like :func:`stocktake`.
    """
    if not isinstance(seen_by_depot, Mapping):
        raise ValidationError(
            "seen_by_depot must map depot codes to seen asset codes", code="bad_codes"
        )
    cleaned: dict[str, list[str]] = {}
    for depot_code, seen in seen_by_depot.items():
        code = require_code(depot_code, field="depot code")
        if code in cleaned:
            raise ValidationError(
                f"seen_by_depot lists depot {code!r} more than once",
                code="duplicate_depot",
            )
        cleaned[code] = _checked_seen(seen, where=f"seen codes for depot {code}")

    seen_at: dict[str, str] = {}
    for depot_code in sorted(cleaned):
        for asset_code in cleaned[depot_code]:
            if asset_code in seen_at:
                raise ValidationError(
                    f"asset {asset_code!r} was seen at both {seen_at[asset_code]} and {depot_code}",
                    code="duplicate_asset",
                )
            seen_at[asset_code] = depot_code

    depots = [stocktake(store, code, cleaned[code]) for code in sorted(cleaned)]
    registered = {
        _stored_text(row["code"], "depot code")
        for row in store.fetch_all("SELECT code FROM depots ORDER BY code")
    }
    uncounted = sorted(registered - set(cleaned))
    totals = {
        "depots_counted": len(depots),
        "expected_count": sum(depot["expected_count"] for depot in depots),
        "seen_count": sum(depot["seen_count"] for depot in depots),
        "matched_count": sum(depot["matched_count"] for depot in depots),
        "missing_count": sum(depot["missing_count"] for depot in depots),
        "unexpected_count": sum(depot["unexpected_count"] for depot in depots),
        "clean_depots": sum(1 for depot in depots if depot["clean"]),
        "discrepancy_depots": sum(1 for depot in depots if not depot["clean"]),
    }
    return {
        "depots": depots,
        "uncounted_depots": uncounted,
        "totals": totals,
        "complete": not uncounted,
        "clean": totals["discrepancy_depots"] == 0,
    }
