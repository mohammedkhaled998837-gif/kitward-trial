"""Promotion and expiry mechanics for the waitlist sweep.

Split from :mod:`kitward.waitlist` at the sweep seam: this module
judges whether an asset is free for a queued window and writes the
draft offer or expiry, with its notification and audit row. Joining,
leaving and listing the queue lives there.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from kitward import pricing
from kitward.errors import NotFoundError
from kitward.notifications import notify
from kitward.selection import (
    BLOCKING_MAINTENANCE_STATUSES,
    BLOCKING_RESERVATION_STATUSES,
    BLOCKING_TRANSFER_STATUSES,
)
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant

_ENTRY_SELECT = (
    "SELECT w.id, c.code AS customer_code, a.code AS asset_code, "
    "w.starts_at, w.ends_at, w.status, w.note, w.created_at "
    "FROM waitlist_entries AS w "
    "JOIN customers AS c ON c.id = w.customer_id "
    "JOIN assets AS a ON a.id = w.asset_id "
)


def _entry_dict(store: Store, entry_id: int) -> dict[str, Any]:
    row = store.fetch_one(_ENTRY_SELECT + "WHERE w.id = ?", (entry_id,))
    if row is None:
        raise NotFoundError(f"waitlist entry {entry_id} does not exist")
    return row


def _asset_free(store: Store, asset_id: int, starts_text: str, ends_text: str) -> bool:
    """Whether the asset can be offered for the whole window right now.

    Free means the asset's status is ``available`` and nothing overlaps
    the half-open window: no confirmed or fulfilled reservation, no
    scheduled or in-progress maintenance order and no planned or
    in-transit transfer. Draft reservations, including drafts created
    earlier in the same sweep, do not block an offer.
    """
    row = store.fetch_one(
        "SELECT 1 AS free FROM assets AS a WHERE a.id = ? AND a.status = 'available' "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM reservation_lines AS rl "
        "  JOIN reservations AS r ON r.id = rl.reservation_id "
        "  WHERE rl.asset_id = a.id AND r.status IN (?, ?) "
        "  AND r.starts_at < ? AND ? < r.ends_at"
        ") AND NOT EXISTS ("
        "  SELECT 1 FROM maintenance_orders AS m "
        "  WHERE m.asset_id = a.id AND m.status IN (?, ?) "
        "  AND m.starts_at < ? AND ? < m.ends_at"
        ") AND NOT EXISTS ("
        "  SELECT 1 FROM transfers AS t "
        "  WHERE t.asset_id = a.id AND t.status IN (?, ?) "
        "  AND t.starts_at < ? AND ? < t.ends_at"
        ")",
        (
            asset_id,
            *BLOCKING_RESERVATION_STATUSES,
            ends_text,
            starts_text,
            *BLOCKING_MAINTENANCE_STATUSES,
            ends_text,
            starts_text,
            *BLOCKING_TRANSFER_STATUSES,
            ends_text,
            starts_text,
        ),
    )
    return row is not None


def _promote_entry(
    store: Store, conn: sqlite3.Connection, actor: str, entry: dict[str, Any]
) -> dict[str, Any]:
    """Create the draft offer for one entry and notify its customer.

    Rates and deposit are read from the asset at promotion time and
    snapshotted onto the draft's single line, so the quote the customer
    is notified about is the quote confirmation will honour even if the
    asset is repriced afterwards.
    """
    asset = store.fetch_one(
        "SELECT id, code, daily_rate_cents, deposit_cents, hourly_rate_cents, "
        "half_day_rate_cents, minimum_hours FROM assets WHERE id = ?",
        (entry["asset_id"],),
    )
    if asset is None:  # pragma: no cover - foreign keys keep the asset present
        raise NotFoundError(f"asset {entry['asset_id']} does not exist")
    starts_at = parse_instant(str(entry["starts_at"]), field="starts_at")
    ends_at = parse_instant(str(entry["ends_at"]), field="ends_at")
    band = pricing.bands_from_row(asset)
    quoted = pricing.quote_window(
        starts_at,
        ends_at,
        [int(asset["daily_rate_cents"])],
        [int(asset["deposit_cents"])],
        bands=[band],
    )
    note = f"Promoted from waitlist entry {entry['id']}"
    if entry["note"]:
        note = f"{note}: {entry['note']}"
    cursor = conn.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, deposit_cents, note, created_at) "
        "VALUES (?, ?, ?, 'draft', ?, ?, ?, ?)",
        (
            entry["customer_id"],
            entry["starts_at"],
            entry["ends_at"],
            quoted["rental_cents"],
            quoted["deposit_cents"],
            note,
            format_instant(utc_now()),
        ),
    )
    reservation_id = int(cursor.lastrowid or 0)
    conn.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, "
        "daily_rate_cents, deposit_cents, hourly_rate_cents, "
        "half_day_rate_cents, minimum_hours) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            reservation_id,
            asset["id"],
            asset["daily_rate_cents"],
            asset["deposit_cents"],
            band.hourly_rate_cents if band else None,
            band.half_day_rate_cents if band else None,
            band.minimum_hours if band else None,
        ),
    )
    conn.execute(
        "UPDATE waitlist_entries SET status = 'promoted' WHERE id = ?",
        (entry["id"],),
    )
    notify(
        conn,
        int(entry["customer_id"]),
        "waitlist_promoted",
        f"Asset {asset['code']} is available from {entry['starts_at']} to "
        f"{entry['ends_at']}. Draft reservation {reservation_id} is ready "
        "to confirm.",
    )
    store.audit(
        actor,
        "waitlist.promoted",
        "waitlist_entry",
        int(entry["id"]),
        f"customer {entry['customer_code']}, asset {asset['code']}, "
        f"draft reservation {reservation_id}, "
        f"{entry['starts_at']} to {entry['ends_at']}",
    )
    promoted = _entry_dict(store, int(entry["id"]))
    promoted["reservation_id"] = reservation_id
    return promoted


def _expire_entry(
    store: Store,
    conn: sqlite3.Connection,
    actor: str,
    entry: dict[str, Any],
    *,
    retired: bool = False,
) -> None:
    """Expire one entry and notify its customer.

    Two ways to expire: the window ended while waiting, or the asset
    was retired while waiting and can therefore never be offered.
    The notification kind and message say which, so a customer is not
    told their window passed when it has not.
    """
    conn.execute(
        "UPDATE waitlist_entries SET status = 'expired' WHERE id = ?",
        (entry["id"],),
    )
    if retired:
        kind = "waitlist_unavailable"
        message = (
            f"Your waitlist entry for asset {entry['asset_code']} from "
            f"{entry['starts_at']} to {entry['ends_at']} was cancelled "
            "because the asset has been retired."
        )
        detail = "asset retired while waiting"
    else:
        kind = "waitlist_expired"
        message = (
            f"Your waitlist entry for asset {entry['asset_code']} from "
            f"{entry['starts_at']} to {entry['ends_at']} expired before the "
            "asset became available."
        )
        detail = f"window {entry['starts_at']} to {entry['ends_at']} ended while waiting"
    notify(conn, int(entry["customer_id"]), kind, message)
    store.audit(
        actor,
        "waitlist.expired",
        "waitlist_entry",
        int(entry["id"]),
        f"customer {entry['customer_code']}, asset {entry['asset_code']}, {detail}",
    )
