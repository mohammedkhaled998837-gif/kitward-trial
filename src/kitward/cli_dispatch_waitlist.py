"""Waitlist and notification command dispatch.

Split from kitward.cli_commands at the waitlist seam; re-exported
there so kitward.cli keeps one import surface. No business rules
live here.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from typing import Any

from kitward import notification_digest, waitlist
from kitward.cli_dispatch_report_support import Command, dispatch_commands
from kitward.store import Store

Now = Callable[[], datetime]
Result = tuple[Any, int]

_NOTIFICATIONS: dict[str, Command] = {
    "list": (waitlist.list_notifications, "@customer unread_only=unread"),
    "mark-read": (notification_digest.mark_digest_read, "* @ids"),
    "*": (waitlist.mark_notification_read, "* @id"),
}


def dispatch_waitlist(store: Store, actor: str, args: argparse.Namespace, *, now: Now) -> Result:
    action: str = getattr(args, "action", "")
    if args.command == "notification":
        if action in {"digest", "digest-text"}:
            digest = notification_digest.unread_digest(
                store, customer_code=args.customer, kind=args.kind
            )
            status = 1 if digest["total_unread"] else 0
            if action == "digest-text":
                return notification_digest.render_digest_text(digest), status
            return digest, status
        return dispatch_commands(store, actor, args, _NOTIFICATIONS)
    commands: dict[str, Command] = {
        "join": (
            waitlist.join_waitlist,
            "* @customer @asset @starts_at @ends_at note",
        ),
        "leave": (waitlist.leave_waitlist, "* @id"),
        "list": (waitlist.list_waitlist, "asset_code=asset status"),
        "*": (
            waitlist.promote_waitlist,
            lambda s, a: waitlist.promote_waitlist(s, actor, now=a.now or now()),
        ),
    }
    return dispatch_commands(store, actor, args, commands)
