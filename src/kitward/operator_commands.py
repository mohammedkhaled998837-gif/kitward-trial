"""Operator command classification: which CLI commands only read.

Commands that never mutate operational state, by action. Anything not
listed here is treated as a write, so a command added later fails
closed for viewers (and for unknown actors) until it is classified.
Export and backup are deliberately writes: they extract the whole
database to a file, which is more than viewing a list or a report.
:mod:`kitward.operators` owns enforcement; this module owns the
classification tables it enforces against. The ``report`` actions
live in :mod:`kitward.operator_report_commands`, which grows with
every new report while the rest of the table barely changes.
"""

from __future__ import annotations

from kitward.operator_report_commands import REPORT_READ_ACTIONS

_READ_ACTIONS: dict[str, frozenset[str]] = {
    "depot": frozenset({"list", "show"}),
    "category": frozenset({"list"}),
    "asset": frozenset(
        {
            "list",
            "show",
            "rate-history",
            "rate-at",
            "timeline",
            "timeline-rows",
            "month-calendar",
            "month-grid",
            "replacement",
            "condition",
            "location-history",
            "location-history-rows",
            "location-at",
        }
    ),
    # pickup-list is deliberately not a read: it shows id_reference, the
    # identity document reference, so viewers fail closed on it and use
    # pickup-check, which never exposes the reference.
    "customer": frozenset({"list", "show", "balance", "trade-show", "trade-list", "pickup-check"}),
    "kit": frozenset(
        {
            "list",
            "show",
            "status",
            "status-all",
            "packing-list",
            "price-preview",
            "price-rows",
            "compare-bundles",
        }
    ),
    "reservation": frozenset({"series-preview", "quote", "show", "list"}),
    "rental": frozenset(
        {"show", "list", "handover", "extend-quote", "scan", "partial-returns", "fuel-list"}
    ),
    "stocktake": frozenset({"show", "fleet"}),
    "consumable": frozenset({"list", "show", "sales"}),
    "turnaround": frozenset({"list"}),
    "discount-code": frozenset({"validate", "preview", "usage"}),
    "meter": frozenset({"list"}),
    "retention": frozenset({"report"}),
    "rate-card": frozenset({"validate", "preview"}),
    "disposal": frozenset({"status"}),
    "insurance": frozenset({"list", "expiring", "coverage"}),
    "handover": frozenset({"show"}),
    "cash-drawer": frozenset({"reconcile"}),
    "document": frozenset({"list", "expiring", "missing"}),
    "accessory": frozenset({"list", "status"}),
    "lost-property": frozenset({"list", "show"}),
    "customer-group": frozenset({"show", "list", "members", "balances", "exposure"}),
    "warranty-claim": frozenset({"list", "summary"}),
    "seasonal": frozenset({"validate", "preview", "on"}),
    "credit-control": frozenset({"report"}),
    "fuel": frozenset({"purchases", "report"}),
    "survey": frozenset({"list", "summary", "followups"}),
    "depot-hours": frozenset({"validate", "check", "next", "day", "status", "delivery-warnings"}),
    "quote-followup": frozenset({"list", "due", "summary"}),
    "photo": frozenset({"list", "missing"}),
    "customer-tier": frozenset({"validate", "report", "rows", "show"}),
    "insurance-claim": frozenset({"list", "summary"}),
    "payment-reminder": frozenset({"schedule", "list", "summary"}),
    "contract-rate": frozenset({"list", "expiring", "preview"}),
    "label": frozenset({"asset", "sheet"}),
    "payment-plan": frozenset({"status"}),
    "deposit-plan": frozenset({"show"}),
    "maintenance": frozenset({"list", "due", "propose", "propose-rows", "check"}),
    "spare-part": frozenset({"list", "issues"}),
    "inspection": frozenset({"list"}),
    "transfer": frozenset({"list"}),
    "waitlist": frozenset({"list"}),
    "notification": frozenset({"list", "digest", "digest-text"}),
    "claim": frozenset({"show", "list", "summary"}),
    "delivery": frozenset({"list", "manifest", "route", "route-sheet"}),
    "report": REPORT_READ_ACTIONS,
    "invoice": frozenset({"show", "text", "csv"}),
    "vendor": frozenset({"list", "show"}),
    "purchase-order": frozenset({"show", "list", "summary"}),
    "cross-hire": frozenset({"show", "list"}),
    "service-plan": frozenset({"list", "show", "due"}),
    "operator": frozenset({"list", "show"}),
    "audit": frozenset({"list"}),
}

# Whole commands with no sub-action that only read.
_READ_COMMANDS = frozenset({"health", "metrics", "doctor", "availability"})

# Commands only an admin may run in strict mode. Restore replaces the
# database outright; operator management decides who may act at all.
_ADMIN_COMMANDS = frozenset({"restore"})


def _is_read(command: str, action: str | None) -> bool:
    if command in _READ_COMMANDS:
        return True
    return action is not None and action in _READ_ACTIONS.get(command, frozenset())
