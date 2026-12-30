"""Vendors: lifecycle, email validation and deactivation effects on orders.

Split from test_procurement.py; the seeded fixture and order helpers stay
there and are imported so the seeding is defined exactly once.
"""

from __future__ import annotations

import pytest

from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.procurement import get_purchase_order, place_purchase_order
from kitward.receiving import receive_purchase_order
from kitward.store import Store
from kitward.vendors import create_vendor, deactivate_vendor, get_vendor, list_vendors
from test_procurement import ORDERED_AT, draft_order, placed_order, receipt, seeded

__all__ = ["seeded"]


def test_vendor_lifecycle(seeded: Store, actor: str) -> None:
    vendor = get_vendor(seeded, "ACME")
    assert vendor["active"] == 1
    assert vendor["lead_time_days"] == 14
    assert [v["code"] for v in list_vendors(seeded)] == ["ACME"]

    with pytest.raises(ConflictError) as duplicate:
        create_vendor(seeded, actor, "ACME", "Acme Again")
    assert duplicate.value.code == "duplicate_code"
    with pytest.raises(ValidationError) as email:
        create_vendor(seeded, actor, "BETA", "Beta", contact_email="not-an-email")
    assert email.value.code == "bad_email"
    with pytest.raises(ValidationError):
        create_vendor(seeded, actor, "BETA", "Beta", lead_time_days=-1)
    with pytest.raises(NotFoundError) as missing:
        get_vendor(seeded, "NOPE")
    assert missing.value.code == "vendor_not_found"

    deactivated = deactivate_vendor(seeded, actor, "ACME")
    assert deactivated["active"] == 0
    assert list_vendors(seeded) == []
    assert [v["code"] for v in list_vendors(seeded, include_inactive=True)] == ["ACME"]
    # Deactivating again is a no-op, not an error or a second audit row.
    assert deactivate_vendor(seeded, actor, "ACME")["active"] == 0
    audits = seeded.fetch_all("SELECT action FROM audit_log WHERE entity = 'vendor' ORDER BY id")
    assert [row["action"] for row in audits] == ["vendor.create", "vendor.deactivate"]


def test_placed_order_receivable_after_vendor_deactivated(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    deactivate_vendor(seeded, actor, "ACME")
    line_id = int(order["lines"][1]["id"])
    received = receive_purchase_order(
        seeded, actor, int(order["id"]), [receipt(line_id, ["DRILL-10", "DRILL-11"])], "MAIN"
    )
    assert received["status"] == "partially_received"
    assert received["received_cents"] == 80_100


def test_draft_cannot_be_placed_after_vendor_deactivation(seeded: Store, actor: str) -> None:
    order = draft_order(seeded, actor)
    deactivate_vendor(seeded, actor, "ACME")
    with pytest.raises(StateError) as caught:
        place_purchase_order(seeded, actor, int(order["id"]), ordered_at=ORDERED_AT)
    assert caught.value.code == "vendor_inactive"
    assert get_purchase_order(seeded, int(order["id"]))["status"] == "draft"


def test_placed_order_still_receives_after_vendor_deactivation(seeded: Store, actor: str) -> None:
    order = placed_order(seeded, actor)
    deactivate_vendor(seeded, actor, "ACME")
    line_id = int(order["lines"][0]["id"])
    result = receive_purchase_order(
        seeded, actor, int(order["id"]), [receipt(line_id, ["G-1"])], "MAIN"
    )
    assert result["status"] == "partially_received"


def test_vendor_email_must_have_both_sides_of_one_at_sign(seeded: Store, actor: str) -> None:
    for index, email in enumerate(("@", "sales@", "@acme.example", "a@b@c", "a b@acme.example")):
        with pytest.raises(ValidationError) as caught:
            create_vendor(seeded, actor, f"BETA-{index}", "Beta", contact_email=email)
        assert caught.value.code == "bad_email"
    assert [vendor["code"] for vendor in list_vendors(seeded)] == ["ACME"]


def test_vendor_email_labels_must_not_be_empty(seeded: Store, actor: str) -> None:
    malformed = (
        ".sales@acme.example",
        "sales.@acme.example",
        "sales..ops@acme.example",
        "sales@.acme.example",
        "sales@acme..example",
        "sales@acme.example.",
        "sa\x7fles@acme.example",
    )
    for index, email in enumerate(malformed):
        with pytest.raises(ValidationError) as caught:
            create_vendor(seeded, actor, f"BETA-{index}", "Beta", contact_email=email)
        assert caught.value.code == "bad_email"
    # A single-label domain is still a usable internal address.
    vendor = create_vendor(seeded, actor, "LOCAL", "Local Supply", contact_email="ops@localhost")
    assert vendor["contact_email"] == "ops@localhost"


def test_vendor_contact_email_refuses_explicit_non_text(seeded: Store, actor: str) -> None:
    # contact_email has a real "" default, so explicit non-text is a
    # caller bug and must refuse typed, never silently store "".
    for index, email in enumerate((None, 7, ["ops@acme.example"])):
        with pytest.raises(ValidationError) as caught:
            create_vendor(
                seeded,
                actor,
                f"BETA-{index}",
                "Beta",
                contact_email=email,  # type: ignore[arg-type]
            )
        assert caught.value.code == "bad_text"
    assert [vendor["code"] for vendor in list_vendors(seeded)] == ["ACME"]
    # Omitting the address still registers with the empty default.
    vendor = create_vendor(seeded, actor, "LOCAL", "Local Supply")
    assert vendor["contact_email"] == ""
