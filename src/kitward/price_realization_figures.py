"""Price realization figures: exact presentation and entry shaping.

The scoring layer behind :mod:`kitward.price_realization`:
half-away-from-zero percentages on exact fractions, realization
bands, even and largest-remainder allocation of rental money
across lines, per-rental entries ranked worst first, and code
rollups whose figures sum back to the fleet to the cent.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.trend_support import percent as percent
from kitward.trend_support import proportional_allocate as _allocate
from kitward.trend_support import rounded as rounded

BANDS = ("premium", "full", "strong", "discounted", "deep_discount", "no_list")


def band(list_cents: int, realized: int) -> str:
    if list_cents <= 0:
        return "no_list"
    ratio = Fraction(realized * 100, list_cents)
    if ratio > 100:
        return "premium"
    if ratio >= 98:
        return "full"
    if ratio >= 90:
        return "strong"
    return "discounted" if ratio >= 75 else "deep_discount"


def split(total: int, count: int) -> list[int]:
    """Even shares; the sign-carrying remainder goes to the first."""
    share = abs(total) // count
    shares = [share] * count
    shares[0] += abs(total) - share * count
    return shares if total >= 0 else [-value for value in shares]


def allocate(total: int, weights: list[int]) -> list[int]:
    """Largest-remainder allocation of ``total`` by ``weights``."""
    return _allocate(total, weights, zero_remainder="first", negative="floor")


def figures(rows: list[dict[str, Any]]) -> dict[str, Any]:
    list_cents = sum(int(row["list_cents"]) for row in rows)
    quoted = sum(int(row["quoted_cents"]) for row in rows)
    gross = sum(int(row["gross_rental_cents"]) for row in rows)
    credits = sum(int(row["rental_credits_cents"]) for row in rows)
    realized = gross - credits
    line_days = sum(int(row["line_days"]) for row in rows)
    bands = {name: 0 for name in BANDS}
    for row in rows:
        bands[str(row["band"])] += 1
    return {
        "rentals": len({int(row["rental_id"]) for row in rows}),
        "lines": len(rows),
        "line_days": line_days,
        "list_cents": list_cents,
        "quoted_cents": quoted,
        "gross_rental_cents": gross,
        "rental_credits_cents": credits,
        "realized_cents": realized,
        "leakage_cents": list_cents - realized,
        "realization_percent": percent(realized, list_cents),
        "leakage_percent": percent(list_cents - realized, list_cents),
        "quote_discount_cents": list_cents - quoted,
        "quote_discount_percent": percent(list_cents - quoted, list_cents),
        "quote_realization_percent": percent(realized, quoted),
        "credit_rate_percent": percent(credits, gross),
        "list_per_line_day_cents": (
            None if line_days == 0 else rounded(Fraction(list_cents, line_days))
        ),
        "realized_per_line_day_cents": (
            None if line_days == 0 else rounded(Fraction(realized, line_days))
        ),
        "band": band(list_cents, realized),
        "band_counts": bands,
    }


def rental_entries(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["rental_id"]), []).append(row)
    entries: list[dict[str, Any]] = []
    for rental_id, group in grouped.items():
        entry_figures = figures(group)
        first = group[0]
        entries.append(
            {
                "rental_id": rental_id,
                "customer_code": first["customer_code"],
                "checked_out_at": first["checked_out_at"],
                "status": first["status"],
                "provisional": first["provisional"],
                "billable_days": first["billable_days"],
                "asset_codes": [row["asset_code"] for row in group],
                "other_charges_cents": sum(int(row["other_charges_cents"]) for row in group),
                **entry_figures,
            }
        )

    def sort_key(entry: dict[str, Any]) -> tuple[int, Fraction, int, int]:
        list_cents = int(entry["list_cents"])
        ratio = (
            Fraction(int(entry["realized_cents"]), list_cents) if list_cents > 0 else Fraction(0)
        )
        return (
            1 if list_cents <= 0 else 0,
            ratio,
            -int(entry["leakage_cents"]),
            int(entry["rental_id"]),
        )

    entries.sort(key=sort_key)
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    return entries


def rollup(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        code = row[field]
        if code is not None:
            grouped.setdefault(str(code), []).append(row)
    entries = [{"code": code, **figures(group)} for code, group in grouped.items()]
    entries.sort(key=lambda entry: (-int(entry["leakage_cents"]), str(entry["code"])))
    return entries
