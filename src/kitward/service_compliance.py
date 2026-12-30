"""Service compliance: are preventive plans being kept on schedule?

Every active plan is judged at ``as_of`` against its own clock: the
time interval from ``last_done_at`` and, when set, the meter interval
from ``last_meter``. A plan is due the instant either interval has
fully elapsed, boundary included, mirroring
:func:`kitward.service_plans.due_plans`. States, worst first:
``overdue`` (due past ``grace_days``, or due by meter which has no
grace, and uncovered), ``due_within_grace`` (due by time only, inside
grace, uncovered), ``due_covered`` (due, but a scheduled or
in-progress order of the plan's kind covers the asset), ``compliant``
(neither interval elapsed) and ``not_applicable`` (retired or lost
asset; listed, but excluded from every rate).

``compliance_percent`` counts compliant plus due-covered plans over
active plans on working assets, while ``on_schedule_percent`` counts
only plans not yet due, so the figures cannot be confused. Inactive
plans are counted, never judged. Working assets with no active plan
are a coverage gap beside the rates, not folded into them, because
some assets legitimately need no plan. History is judged from done
orders of the plan's kind starting at or before ``as_of``: the gap
between successive service starts is on time within interval plus
grace; with no completed-at instant in the register, the planned
start is the service instant and the first service is unjudged. The
asset meter interval is checked beside the plans exactly as
:func:`kitward.maintenance.maintenance_due` judges it. Depot and
category are current register values, open orders are the current
register, and assets entering service after ``as_of`` are excluded
and counted. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward import markers
from kitward.asset_report_support import checked_int as _checked_int
from kitward.asset_report_support import require_registered as _require_registered
from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.errors import NotFoundError, ValidationError
from kitward.service_compliance_judging import DAY_SECONDS as _DAY_SECONDS
from kitward.service_compliance_judging import STATE_RANK as _STATE_RANK
from kitward.service_compliance_judging import plan_entry as _plan_entry
from kitward.service_compliance_rollup import rollup as _rollup
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code

Instant = datetime | str

_MAX_LIMIT = 1000
_MAX_GRACE_DAYS = 365

__all__ = [
    "Instant",
    "asset_service_compliance",
    "compliance_rows",
    "service_compliance_report",
]


_evaluation_instant = markers.evaluation_instant


def _filter(store: Store, table: str, code: str | None, *, field: str) -> str | None:
    return None if code is None else _require_registered(store, table, code, field=field)


def service_compliance_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    grace_days: int = 0,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Compliance of every active service plan at ``as_of``, worst first.

    Unknown depot/category filters are refused; ``limit`` caps the
    plan list only, totals and rollups cover the selected fleet.
    """
    moment = _evaluation_instant(as_of)
    grace = _checked_int(grace_days, field="grace_days", minimum=0, maximum=_MAX_GRACE_DAYS)
    capped = (
        None if limit is None else _checked_int(limit, field="limit", minimum=1, maximum=_MAX_LIMIT)
    )
    depot = _filter(store, "depots", depot_code, field="depot_code")
    category = _filter(store, "categories", category_code, field="category_code")
    assets = _scoped_assets(
        store,
        "a.id, a.code, a.name, a.status, a.meter_hours, "
        "a.service_interval_hours, a.last_service_meter, "
        "a.created_at, d.code AS depot_code, c.code AS category_code",
        depot,
        category,
    )
    in_service: list[dict[str, Any]] = []
    excluded = 0
    for asset in assets:
        if parse_instant(str(asset["created_at"]), field="created_at") > moment:
            excluded += 1
        else:
            in_service.append(asset)
    asset_by_id = {int(asset["id"]): asset for asset in in_service}

    plans = store.fetch_all("SELECT * FROM service_plans ORDER BY id")
    orders = store.fetch_all(
        "SELECT id, asset_id, kind, starts_at, ends_at, status "
        "FROM maintenance_orders ORDER BY starts_at, id"
    )
    open_by_key: dict[tuple[int, str], dict[str, Any]] = {}
    done_by_key: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for order in orders:
        key = (int(order["asset_id"]), str(order["kind"]))
        if order["status"] in ("scheduled", "in_progress"):
            open_by_key.setdefault(key, order)
        elif order["status"] == "done" and parse_instant(str(order["starts_at"])) <= moment:
            done_by_key.setdefault(key, []).append(order)

    entries: list[dict[str, Any]] = []
    inactive = 0
    grace_seconds = grace * _DAY_SECONDS
    for plan in plans:
        plan_asset = asset_by_id.get(int(plan["asset_id"]))
        if plan_asset is None:
            continue
        if not plan["active"]:
            inactive += 1
            continue
        key = (int(plan["asset_id"]), str(plan["name"]))
        entry = _plan_entry(
            plan, plan_asset, moment, grace_seconds, open_by_key.get(key), done_by_key.get(key, [])
        )
        entries.append(entry)
    entries.sort(
        key=lambda entry: (
            _STATE_RANK[str(entry["state"])],
            -int(entry["overdue_seconds"]),
            -int(entry["meter_overdue_hours"]),
            str(entry["asset_code"]),
            int(entry["plan_id"]),
        )
    )

    rolled = _rollup(
        store,
        entries,
        in_service,
        excluded=excluded,
        inactive=inactive,
        depot=depot,
        category=category,
    )
    return {
        "as_of": format_instant(moment),
        "grace_days": grace,
        "depot_code": depot,
        "category_code": category,
        "plans": entries if capped is None else entries[:capped],
        "plans_truncated": capped is not None and len(entries) > capped,
        "action_required": rolled["action_required"],
        "assets": rolled["assets"],
        "by_depot": rolled["by_depot"],
        "by_category": rolled["by_category"],
        "by_state": rolled["by_state"],
        "totals": rolled["totals"],
    }


def asset_service_compliance(
    store: Store,
    asset_code: str,
    *,
    as_of: Instant | None = None,
    grace_days: int = 0,
) -> dict[str, Any]:
    """One asset's compliance card; unknown code ``asset_not_found``,
    not yet in service ``bad_time``, never a compliant reading."""
    moment = _evaluation_instant(as_of)
    grace = _checked_int(grace_days, field="grace_days", minimum=0, maximum=_MAX_GRACE_DAYS)
    code = require_code(asset_code, field="asset_code")
    row = store.fetch_one("SELECT code, created_at FROM assets WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    if parse_instant(str(row["created_at"]), field="created_at") > moment:
        raise ValidationError(
            f"asset {code!r} enters service after {format_instant(moment)}", code="bad_time"
        )
    report = service_compliance_report(store, as_of=moment, grace_days=grace)
    card = next(entry for entry in report["assets"] if entry["asset_code"] == code)
    return {
        **card,
        "as_of": report["as_of"],
        "grace_days": grace,
        "plans": [entry for entry in report["plans"] if entry["asset_code"] == code],
    }


def compliance_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten to one scalar row per plan; foreign mappings refused."""
    plans = report.get("plans") if isinstance(report, Mapping) else None
    if not isinstance(plans, list) or any(
        not isinstance(entry, Mapping)
        or "plan_id" not in entry
        or "state" not in entry
        or "history" not in entry
        for entry in plans
    ):
        raise ValidationError("report is not a service compliance report", code="bad_report")
    return [
        {
            "plan_id": entry["plan_id"],
            "asset_code": entry["asset_code"],
            "depot_code": entry["depot_code"],
            "category_code": entry["category_code"],
            "plan_name": entry["plan_name"],
            "state": entry["state"],
            "due_at": entry["due_at"],
            "overdue_days": entry["overdue_days"],
            "meter_overdue_hours": entry["meter_overdue_hours"],
            "covered": entry["covered"],
            "historical_on_time_percent": entry["history"]["on_time_percent"],
            "historical_late_count": entry["history"]["late_count"],
        }
        for entry in plans
    ]
