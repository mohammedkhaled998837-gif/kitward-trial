"""Authorized pickup persons: who may collect a customer's equipment.

A shop that hands kit to whoever asks loses kit. Each customer may
register the people allowed to collect for them, with the identity
document the counter checked (kind, expiry date, optional reference).
Once a customer has any registered pickup person, checkout refuses
anyone else -- and refuses a registered person whose document has
expired -- instead of silently handing the equipment over. A customer
with nobody registered keeps the old behaviour, but the checkout
result says so explicitly (``no_pickup_registered``) rather than
pretending a check happened.

Records are audit markers on the customer (like customer groups), so
there is no pickup table; the latest marker for a name wins, which is
how a renewed document supersedes the old one and how removal works.
Expiry is a calendar date judged in the user's timezone -- the
explicit ``timezone`` argument, else the configured shop timezone,
else UTC -- and a document is valid through its expiry date. An
unreadable marker is a read error, never an empty register: a
register that cannot be read must not look like nobody is registered.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.customers import get_customer
from kitward.errors import EnvironmentError_, NotFoundError, StateError, ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import UTC, aware_instant, parse_date
from kitward.validation import (
    optional_text,
    refuse_nameless_name,
    require_actor,
    require_choice,
    require_text,
)

ID_KINDS = ("national_id", "passport", "driving_licence", "other")
ADDED_ACTION = "customer.pickup_add"
REMOVED_ACTION = "customer.pickup_remove"

__all__ = [
    "ADDED_ACTION",
    "ID_KINDS",
    "REMOVED_ACTION",
    "add_pickup_person",
    "check_pickup",
    "list_pickup_persons",
    "remove_pickup_person",
    "require_pickup_for_checkout",
]


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _read_failed(what: str) -> EnvironmentError_:
    return EnvironmentError_(
        f"authorized pickup register could not be read ({what}); "
        "this is a read error, not an empty register",
        code="pickup_read_failed",
    )


def _zone(store: Store, timezone: str | None) -> tuple[tzinfo, str]:
    if timezone is not None:
        name = require_text(timezone, field="timezone")
    else:
        try:
            row = store.fetch_one("SELECT timezone FROM shop_settings WHERE id = 1")
        except sqlite3.Error as exc:
            raise _read_failed("shop settings") from exc
        name = str(row["timezone"]).strip() if row is not None else "UTC"
    if name == "UTC":
        return UTC, "UTC"
    try:
        return ZoneInfo(name), name
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValidationError(
            f"timezone {name!r} is not a known IANA timezone, for example Africa/Cairo",
            code="bad_timezone",
        ) from exc


def _moment(at: datetime | str | None) -> datetime:
    if at is None:
        return utc_now()
    return aware_instant(at, field="at", fractional="keep")


def _persons(store: Store, customer_id: int) -> dict[str, dict[str, Any]]:
    """Active pickup persons by normalized name, replaying the markers."""
    try:
        rows = store.fetch_all(
            "SELECT action, detail FROM audit_log WHERE entity = 'customer' "
            "AND entity_id = ? AND action IN (?, ?) ORDER BY id",
            (customer_id, ADDED_ACTION, REMOVED_ACTION),
        )
    except sqlite3.Error as exc:
        raise _read_failed("audit log") from exc
    persons: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            detail = json.loads(str(row["detail"]))
            name = detail["name"]
            if not isinstance(name, str) or not name.strip():
                raise ValueError("name")
            if row["action"] == REMOVED_ACTION:
                persons.pop(_key(name), None)
                continue
            kind = detail["id_kind"]
            expires = parse_date(str(detail["id_expires_on"]), field="id_expires_on")
            reference = detail.get("id_reference", "")
            if kind not in ID_KINDS or not isinstance(reference, str):
                raise ValueError("id document")
        except (ValueError, KeyError, TypeError) as exc:
            raise _read_failed("unreadable pickup record") from exc
        persons[_key(name)] = {
            "name": name,
            "id_kind": kind,
            "id_expires_on": expires.isoformat(),
            "id_reference": reference,
        }
    return persons


def _with_status(
    persons: dict[str, dict[str, Any]], checked_on: date, zone_name: str
) -> list[dict[str, Any]]:
    return [
        {
            **person,
            "expired": checked_on > date.fromisoformat(str(person["id_expires_on"])),
            "checked_on": checked_on.isoformat(),
            "timezone": zone_name,
        }
        for person in sorted(persons.values(), key=lambda p: _key(str(p["name"])))
    ]


def add_pickup_person(
    store: Store,
    actor: str,
    customer_code: str,
    name: str,
    id_kind: str,
    id_expires_on: date | str,
    id_reference: str = "",
) -> dict[str, Any]:
    """Register (or renew) one authorized pickup person for a customer."""
    actor = require_actor(actor)
    refuse_nameless_name(name, field="pickup name")
    cleaned_name = require_text(name, field="pickup name")
    kind = require_choice(id_kind, ID_KINDS, field="id_kind")
    expires = (
        id_expires_on
        if isinstance(id_expires_on, date) and not isinstance(id_expires_on, datetime)
        else parse_date(str(id_expires_on), field="id_expires_on")
    )
    reference = optional_text(id_reference, field="id_reference")
    with store.transaction():
        customer = get_customer(store, customer_code)
        _persons(store, int(customer["id"]))  # an unreadable register refuses writes too
        detail = json.dumps(
            {
                "name": cleaned_name,
                "id_kind": kind,
                "id_expires_on": expires.isoformat(),
                "id_reference": reference,
            },
            sort_keys=True,
        )
        store.audit(actor, ADDED_ACTION, "customer", int(customer["id"]), detail)
        persons = _persons(store, int(customer["id"]))
    zone, zone_name = _zone(store, None)
    checked_on = utc_now().astimezone(zone).date()
    for person in _with_status(persons, checked_on, zone_name):
        if _key(str(person["name"])) == _key(cleaned_name):
            return {"customer_code": str(customer["code"]), **person}
    raise _read_failed("registered person missing after write")  # pragma: no cover


def remove_pickup_person(store: Store, actor: str, customer_code: str, name: str) -> dict[str, Any]:
    """Remove one authorized pickup person; unknown names are an error."""
    actor = require_actor(actor)
    cleaned_name = require_text(name, field="pickup name")
    with store.transaction():
        customer = get_customer(store, customer_code)
        persons = _persons(store, int(customer["id"]))
        existing = persons.get(_key(cleaned_name))
        if existing is None:
            raise NotFoundError(
                f"customer {customer['code']!r} has no authorized pickup "
                f"person named {cleaned_name!r}",
                code="pickup_not_found",
            )
        detail = json.dumps({"name": existing["name"]}, sort_keys=True)
        store.audit(actor, REMOVED_ACTION, "customer", int(customer["id"]), detail)
    return {"customer_code": str(customer["code"]), "name": existing["name"], "removed": True}


def list_pickup_persons(
    store: Store,
    customer_code: str,
    *,
    at: datetime | str | None = None,
    timezone: str | None = None,
) -> list[dict[str, Any]]:
    """Active pickup persons, expiry judged on the user's calendar day.

    An unknown customer is an error, not an empty list.
    """
    customer = get_customer(store, customer_code)
    zone, zone_name = _zone(store, timezone)
    checked_on = _moment(at).astimezone(zone).date()
    persons = _persons(store, int(customer["id"]))
    return [
        {"customer_code": str(customer["code"]), **person}
        for person in _with_status(persons, checked_on, zone_name)
    ]


def check_pickup(
    store: Store,
    customer_code: str,
    name: str,
    *,
    at: datetime | str | None = None,
    timezone: str | None = None,
) -> dict[str, Any]:
    """Whether ``name`` may collect for this customer at this moment."""
    cleaned_name = require_text(name, field="pickup name")
    customer = get_customer(store, customer_code)
    zone, zone_name = _zone(store, timezone)
    checked_on = _moment(at).astimezone(zone).date()
    persons = _persons(store, int(customer["id"]))
    result: dict[str, Any] = {
        "customer_code": str(customer["code"]),
        "pickup_name": cleaned_name,
        "authorized": False,
        "reason": "not_authorized",
        "checked_on": checked_on.isoformat(),
        "timezone": zone_name,
    }
    if not persons:
        result["reason"] = "no_pickup_registered"
        return result
    person = persons.get(_key(cleaned_name))
    if person is None:
        return result
    result.update(
        pickup_name=person["name"],
        id_kind=person["id_kind"],
        id_expires_on=person["id_expires_on"],
    )
    if checked_on > date.fromisoformat(str(person["id_expires_on"])):
        result["reason"] = "id_expired"
        return result
    result.update(authorized=True, reason="ok")
    return result


def require_pickup_for_checkout(
    store: Store,
    customer_code: str,
    pickup_name: str | None,
    *,
    at: datetime,
    timezone: str | None = None,
) -> dict[str, Any]:
    """The checkout gate: registered customers hand kit only to their list.

    With nobody registered the checkout proceeds as before, flagged
    ``no_pickup_registered`` so the gap is visible, not silent.
    """
    customer = get_customer(store, customer_code)
    zone, zone_name = _zone(store, timezone)
    checked_on = _moment(at).astimezone(zone).date()
    persons = _persons(store, int(customer["id"]))
    if not persons:
        return {
            "customer_code": str(customer["code"]),
            "pickup_name": pickup_name,
            "authorized": False,
            "reason": "no_pickup_registered",
            "checked_on": checked_on.isoformat(),
            "timezone": zone_name,
        }
    if pickup_name is None or not str(pickup_name).strip():
        names = ", ".join(sorted(str(p["name"]) for p in persons.values()))
        raise StateError(
            f"customer {customer['code']!r} has authorized pickup persons "
            f"({names}); checkout needs --pickup NAME naming who is collecting",
            code="pickup_required",
        )
    result = check_pickup(store, customer_code, pickup_name, at=at, timezone=timezone)
    if result["reason"] == "id_expired":
        raise StateError(
            f"pickup person {result['pickup_name']!r} has an expired "
            f"{result['id_kind']} (expired {result['id_expires_on']}, "
            f"checked {result['checked_on']} {zone_name}); renew the "
            "identity document before handing over equipment",
            code="pickup_id_expired",
        )
    if not result["authorized"]:
        raise StateError(
            f"{pickup_name!r} is not an authorized pickup person for "
            f"customer {customer['code']!r}; refusing checkout",
            code="pickup_not_authorized",
        )
    return result
