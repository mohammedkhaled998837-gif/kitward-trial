"""Recorded discount-code usage, read back from the audit log.

Applying a code records the use as an audit row under
:data:`DISCOUNT_ACTION`; this module owns that marker convention —
counting uses against a code's cap and listing recorded uses. Rows
whose detail does not parse, only possible through direct database
writes, are surfaced with their raw ``detail`` and ``None`` amounts
rather than hidden or crashing the listing.
"""

from __future__ import annotations

import re
from typing import Any

from kitward.store import Store
from kitward.validation import require_code, require_int

# Applied discounts are audit rows under this action; see the
# discount_codes module docstring for the no-table design.
DISCOUNT_ACTION = "discount_code.applied"

_DETAIL = re.compile(
    r"^code (\S+) customer (\S+) quoted_cents (\d+) "
    r"discount_cents (\d+) total_cents (\d+)$"
)
_MAX_USAGE_LIMIT = 1000


def usage_count(store: Store, code: str) -> int:
    prefix = f"code {code} "
    row = store.fetch_one(
        "SELECT COUNT(*) AS uses FROM audit_log WHERE action = ? AND substr(detail, 1, ?) = ?",
        (DISCOUNT_ACTION, len(prefix), prefix),
    )
    assert row is not None  # aggregate always returns a row
    return int(row["uses"])


def list_usage(
    store: Store,
    code: str | None = None,
    customer_code: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Recorded uses, oldest first, optionally filtered by code/customer.

    Filters match the recorded text exactly (code text is
    case-insensitive); an unknown filter value simply lists nothing.
    Rows whose detail does not parse — only possible through direct
    database writes — are surfaced with their raw ``detail`` and
    ``None`` amounts rather than hidden or crashing the listing.
    """
    limit = require_int(limit, field="limit", minimum=1, maximum=_MAX_USAGE_LIMIT)
    clauses = ["action = ?"]
    params: list[Any] = [DISCOUNT_ACTION]
    if code is not None:
        prefix = f"code {require_code(code, field='discount code').upper()} "
        clauses.append("substr(detail, 1, ?) = ?")
        params.extend([len(prefix), prefix])
    if customer_code is not None:
        token = f" customer {require_code(customer_code, field='customer_code')} "
        clauses.append("instr(detail, ?) > 0")
        params.append(token)
    params.append(limit)
    # Clauses are fixed literals; every value travels as a bound parameter.
    sql = "SELECT id, actor, detail, created_at FROM audit_log"
    sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id LIMIT ?"
    rows = store.fetch_all(sql, tuple(params))
    usage: list[dict[str, Any]] = []
    for row in rows:
        match = _DETAIL.match(str(row["detail"]))
        usage.append(
            {
                "id": int(row["id"]),
                "actor": row["actor"],
                "code": match.group(1) if match else None,
                "customer_code": match.group(2) if match else None,
                "quoted_cents": int(match.group(3)) if match else None,
                "discount_cents": int(match.group(4)) if match else None,
                "total_cents": int(match.group(5)) if match else None,
                "detail": row["detail"],
                "created_at": row["created_at"],
            }
        )
    return usage
