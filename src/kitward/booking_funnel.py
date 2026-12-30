"""Booking funnel: created, confirmed, checked out and returned.

Read-only cohort report: reservations created in the half-open
window ``[starts_at, ends_at)``, whatever happened later, so every
conversion rate has an honest denominator and re-running later can
only move bookings further down the funnel. Stages are nested:
``confirmed`` means confirmed/fulfilled status, a confirmation
audit row, an exit audit saying it was confirmed, or a rental;
``checked_out`` means a rental row exists; ``returned`` means it
has a return instant. Current outcome beside the stages is
mutually exclusive, a rental row wins over contradictory status,
and contradictions are counted, never silently repaired.

Money is exact snapshotted cents, so value retention reads beside
count conversion. Billed and linked settlement are totalled;
unlinked payments cannot be attributed to one booking and are
excluded rather than guessed, and deposit custody is never
settlement. Percentages/means are half-up 2dp, ``None`` over zero.
Depot/category use the first line by depot then asset code, so
groupings reconcile; no lines is ``unattributed``.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.booking_funnel_cohort import STAGES as _STAGES
from kitward.booking_funnel_cohort import Instant, cohort
from kitward.booking_funnel_cohort import moment as _moment
from kitward.errors import ValidationError
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import grouped_entries as _grouped_entries
from kitward.trend_support import known_code as _known_code
from kitward.trend_support import percent as _percent
from kitward.trend_support import ratio as _ratio
from kitward.validation import require_code

_OUTCOMES = ("returned", "out", "cancelled", "expired", "confirmed_pending", "draft_pending")


def _sum(entries: list[dict[str, Any]], key: str) -> int:
    return sum(int(entry[key]) for entry in entries)


def _count(entries: list[dict[str, Any]], key: str, value: Any = True) -> int:
    return sum(1 for entry in entries if entry[key] == value)


def _stats(values: list[int]) -> dict[str, Any]:
    if not values:
        keys = ["min_seconds", "max_seconds", "mean_seconds", "median_seconds", "p90_seconds"]
        return dict.fromkeys(keys, None) | {"count": 0, "total_seconds": 0}
    ordered, count, total = sorted(values), len(values), sum(values)
    middle = count // 2
    median = (
        float(ordered[middle])
        if count % 2
        else float(Fraction(ordered[middle - 1] + ordered[middle], 2))
    )
    rank = -(-9 * count // 10)  # nearest-rank ceil(0.9 * count)
    return dict(
        count=count,
        total_seconds=total,
        min_seconds=ordered[0],
        max_seconds=ordered[-1],
        mean_seconds=_ratio(total, count),
        median_seconds=median,
        p90_seconds=ordered[rank - 1],
    )


def _stage_rows(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    created_count = len(entries)
    created_quoted = sum(entry["quoted_cents"] for entry in entries)
    rows: list[dict[str, Any]] = []
    previous_count = created_count
    for index, stage in enumerate(_STAGES):
        members = [entry for entry in entries if entry["reached"][stage]]
        quoted = sum(entry["quoted_cents"] for entry in members)
        drop = 0 if index == 0 else previous_count - len(members)
        rows.append(
            dict(
                stage=stage,
                count=len(members),
                conversion_from_previous_percent=(
                    None if index == 0 else _percent(len(members), previous_count)
                ),
                conversion_from_created_percent=_percent(len(members), created_count),
                drop_off_count=drop,
                drop_off_percent=None if index == 0 else _percent(drop, previous_count),
                quoted_cents=quoted,
                quoted_share_of_created_percent=_percent(quoted, created_quoted),
            )
        )
        previous_count = len(members)
    return rows


def _summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {stage: sum(1 for entry in entries if entry["reached"][stage]) for stage in _STAGES}
    return dict(
        created_count=counts["created"],
        confirmed_count=counts["confirmed"],
        checked_out_count=counts["checked_out"],
        returned_count=counts["returned"],
        confirmation_rate_percent=_percent(counts["confirmed"], counts["created"]),
        checkout_rate_percent=_percent(counts["checked_out"], counts["confirmed"]),
        return_rate_percent=_percent(counts["returned"], counts["checked_out"]),
        overall_conversion_percent=_percent(counts["returned"], counts["created"]),
        quoted_cents=_sum(entries, "quoted_cents"),
        returned_quoted_cents=sum(e["quoted_cents"] for e in entries if e["reached"]["returned"]),
    )


_PUBLIC_KEYS = [
    "reservation_id",
    "customer_code",
    "status",
    "outcome",
    "exit_from",
    "furthest_stage",
    "asset_codes",
    "depot_code",
    "category_code",
    "quoted_cents",
    "deposit_cents",
    "billed_cents",
    "settled_cents",
]


def _public(entry: dict[str, Any]) -> dict[str, Any]:
    result = {key: entry[key] for key in _PUBLIC_KEYS}
    for key in ("created_at", "starts_at", "confirmed_at", "checked_out_at", "returned_at"):
        result[key] = format_instant(entry[key]) if entry[key] else None
    return result


def funnel_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read-only funnel for reservations created in window.

    Depot/category filters use the first line; ``limit`` caps the
    ``bookings`` list only, never stages or groupings. Unknown
    filter codes are typed not-found, never an empty report.
    """
    start, end = _ordered_window(starts_at, ends_at, _moment)
    checked_limit = _checked_limit(limit)
    customer = _known_code(store, "customers", customer_code, field="customer")
    depot = _known_code(store, "depots", depot_code, field="depot")
    category = _known_code(store, "categories", category_code, field="category")

    entries = cohort(store, start, end)
    for key, wanted in (
        ("customer_code", customer),
        ("depot_code", depot),
        ("category_code", category),
    ):
        if wanted is not None:
            entries = [entry for entry in entries if entry[key] == wanted]
    stages = _stage_rows(entries)
    outcomes = {}
    for outcome in _OUTCOMES:
        members = [entry for entry in entries if entry["outcome"] == outcome]
        outcomes[outcome] = dict(
            count=len(members),
            share_percent=_percent(len(members), len(entries)),
            quoted_cents=_sum(members, "quoted_cents"),
        )
    billed, settled = _sum(entries, "billed_cents"), _sum(entries, "settled_cents")
    exits = {
        f"{outcome}_from_{origin}_count": sum(
            1 for e in entries if e["outcome"] == outcome and e["exit_from"] == origin
        )
        for outcome in ("cancelled", "expired")
        for origin in ("draft", "confirmed")
    }
    totals = _summary(entries)
    totals.update(
        asset_line_count=sum(len(entry["asset_codes"]) for entry in entries),
        unattributed_count=_count(entries, "depot_code", None),
        deposit_cents=_sum(entries, "deposit_cents"),
        billed_cents=billed,
        settled_cents=settled,
        outstanding_linked_cents=billed - settled,
        deposit_held_cents=_sum(entries, "deposit_held_cents"),
        deposit_refunded_cents=_sum(entries, "deposit_refunded_cents"),
        missing_confirmation_audit_count=_count(entries, "missing_confirmation_audit"),
        status_rental_mismatch_count=_count(entries, "status_rental_mismatch"),
        rental_status_mismatch_count=_count(entries, "rental_status_mismatch"),
        **exits,
    )
    timing_keys = [
        "seconds_to_confirm",
        "seconds_confirm_to_checkout",
        "seconds_to_checkout",
        "checkout_offset_seconds",
        "hire_seconds",
    ]
    timing = {key: _stats([e[key] for e in entries if e[key] is not None]) for key in timing_keys}

    by_customer = []
    customers: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        customers.setdefault(entry["customer_code"], []).append(entry)
    for code, members in customers.items():
        row = dict(customer_code=code, customer_name=members[0]["customer_name"])
        by_customer.append({**row, "blocked": members[0]["blocked"], **_summary(members)})
    by_customer.sort(key=lambda r: (-r["created_count"], r["customer_code"]))

    month_groups: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        month_groups.setdefault(entry["created_at"].strftime("%Y-%m"), []).append(entry)
    by_month = [{"month": label, **_summary(month_groups[label])} for label in sorted(month_groups)]

    selected = entries[:checked_limit] if checked_limit else entries
    return dict(
        starts_at=format_instant(start),
        ends_at=format_instant(end),
        filters=dict(customer_code=customer, depot_code=depot, category_code=category),
        stages=stages,
        outcomes=outcomes,
        totals=totals,
        timing=timing,
        by_customer=by_customer,
        customer_count=len(by_customer),
        by_depot=_grouped_entries(entries, "depot_code", _summary),
        by_category=_grouped_entries(entries, "category_code", _summary),
        by_created_month=by_month,
        bookings=[_public(entry) for entry in selected],
        booking_count=len(selected),
        truncated=len(selected) < len(entries),
    )


def customer_funnel(
    store: Store, customer_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One customer's funnel row; unknown is refused, quiet is zero."""
    code = require_code(customer_code, field="customer_code")
    report = funnel_report(store, starts_at, ends_at, customer_code=code)
    if report["by_customer"]:
        row = report["by_customer"][0]
    else:
        known = store.fetch_one("SELECT name, blocked FROM customers WHERE code = ?", (code,))
        assert known is not None  # funnel_report already refused unknown codes
        row = {
            "customer_code": code,
            "customer_name": str(known["name"]),
            "blocked": bool(known["blocked"]),
            **_summary([]),
        }
    return {"starts_at": report["starts_at"], "ends_at": report["ends_at"], **row}


def funnel_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten the stage table for CSV/table rendering."""
    stages = report.get("stages") if isinstance(report, Mapping) else None
    if not isinstance(stages, list) or not all(
        isinstance(row, Mapping) and "stage" in row and "count" in row for row in stages
    ):
        raise ValidationError("not a booking funnel report", code="bad_report")
    keys = [
        "stage",
        "count",
        "conversion_from_previous_percent",
        "conversion_from_created_percent",
        "drop_off_count",
        "drop_off_percent",
        "quoted_cents",
        "quoted_share_of_created_percent",
    ]
    return [{key: row[key] for key in keys} for row in stages]


booking_funnel_report = funnel_report
__all__ = ["Instant", "booking_funnel_report", "customer_funnel", "funnel_report", "funnel_rows"]
