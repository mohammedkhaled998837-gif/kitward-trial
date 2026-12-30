from __future__ import annotations

from typing import Any

import pytest

from kitward import customers, registry
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

ACTOR = "tester"


def audit_rows(store: Store) -> list[dict[str, Any]]:
    return store.fetch_all("SELECT * FROM audit_log ORDER BY id")


def seed_depot_and_category(store: Store) -> None:
    registry.add_depot(store, ACTOR, "NORTH", "North Depot", "1 Yard Way")
    registry.add_category(store, ACTOR, "POWER", "Power tools")


def make_asset(store: Store, code: str, **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "name": f"Asset {code}",
        "category_code": "POWER",
        "depot_code": "NORTH",
        "daily_rate_cents": 4500,
        "deposit_cents": 20000,
        "replacement_cents": 150000,
    }
    fields.update(overrides)
    return registry.add_asset(store, ACTOR, code, **fields)


def drive_to_status(store: Store, code: str, status: str) -> None:
    if status != "available":
        registry.set_asset_status(store, ACTOR, code, status)


# --------------------------------------------------------------------------
# Depots
# --------------------------------------------------------------------------


def test_add_and_get_depot_trims_and_defaults(store: Store) -> None:
    created = registry.add_depot(store, ACTOR, " NORTH ", "  North Depot  ")
    assert created["code"] == "NORTH"
    assert created["name"] == "North Depot"
    assert created["address"] == ""
    assert created["active"] == 1
    assert created["created_at"].endswith("Z")
    assert registry.get_depot(store, " NORTH ") == created


def test_add_depot_stores_address(store: Store) -> None:
    created = registry.add_depot(store, ACTOR, "SOUTH", "South", " 9 Dock Road ")
    assert created["address"] == "9 Dock Road"


def test_duplicate_depot_code_conflicts(store: Store) -> None:
    registry.add_depot(store, ACTOR, "NORTH", "North")
    with pytest.raises(ConflictError) as raised:
        registry.add_depot(store, ACTOR, "NORTH", "North Again")
    assert raised.value.code == "duplicate_code"
    assert raised.value.exit_status == 1
    assert [row["name"] for row in registry.list_depots(store)] == ["North"]


@pytest.mark.parametrize("bad_code", ["", "  ", "has space", "-leading", "x" * 65])
def test_depot_rejects_bad_codes(store: Store, bad_code: str) -> None:
    with pytest.raises(ValidationError) as raised:
        registry.add_depot(store, ACTOR, bad_code, "North")
    assert raised.value.code in {"blank", "bad_code", "too_long"}
    assert raised.value.exit_status == 2
    assert registry.list_depots(store, include_inactive=True) == []


def test_depot_rejects_blank_name_and_blank_actor(store: Store) -> None:
    with pytest.raises(ValidationError) as blank_name:
        registry.add_depot(store, ACTOR, "NORTH", "   ")
    assert blank_name.value.code == "blank"
    with pytest.raises(ValidationError) as blank_actor:
        registry.add_depot(store, "  ", "NORTH", "North")
    assert blank_actor.value.code == "blank"
    assert registry.list_depots(store, include_inactive=True) == []
    assert audit_rows(store) == []


def test_get_missing_depot(store: Store) -> None:
    with pytest.raises(NotFoundError) as raised:
        registry.get_depot(store, "NOWHERE")
    assert raised.value.code == "depot_not_found"
    assert raised.value.exit_status == 1


def test_list_depots_orders_by_code_and_hides_inactive(store: Store) -> None:
    registry.add_depot(store, ACTOR, "WEST", "West")
    registry.add_depot(store, ACTOR, "EAST", "East")
    registry.add_depot(store, ACTOR, "CENTRAL", "Central")
    registry.set_depot_active(store, ACTOR, "EAST", False)
    assert [row["code"] for row in registry.list_depots(store)] == ["CENTRAL", "WEST"]
    assert [row["code"] for row in registry.list_depots(store, include_inactive=True)] == [
        "CENTRAL",
        "EAST",
        "WEST",
    ]


def test_set_depot_active_round_trip_and_audit(store: Store) -> None:
    registry.add_depot(store, ACTOR, "NORTH", "North")
    deactivated = registry.set_depot_active(store, "manager", "NORTH", False)
    assert deactivated["active"] == 0
    reactivated = registry.set_depot_active(store, "manager", "NORTH", True)
    assert reactivated["active"] == 1
    actions = [(row["actor"], row["action"], row["entity"]) for row in audit_rows(store)]
    assert actions == [
        (ACTOR, "depot.create", "depot"),
        ("manager", "depot.deactivate", "depot"),
        ("manager", "depot.activate", "depot"),
    ]


def test_set_depot_active_same_state_is_noop_without_audit(store: Store) -> None:
    registry.add_depot(store, ACTOR, "NORTH", "North")
    before = audit_rows(store)
    result = registry.set_depot_active(store, ACTOR, "NORTH", True)
    assert result["active"] == 1
    assert audit_rows(store) == before


def test_set_depot_active_missing_and_non_bool(store: Store) -> None:
    with pytest.raises(NotFoundError) as missing:
        registry.set_depot_active(store, ACTOR, "NOWHERE", False)
    assert missing.value.code == "depot_not_found"
    registry.add_depot(store, ACTOR, "NORTH", "North")
    with pytest.raises(ValidationError) as bad_bool:
        registry.set_depot_active(store, ACTOR, "NORTH", 0)  # type: ignore[arg-type]
    assert bad_bool.value.code == "bad_bool"
    assert registry.get_depot(store, "NORTH")["active"] == 1


# --------------------------------------------------------------------------
# Categories
# --------------------------------------------------------------------------


def test_category_create_get_list_and_duplicate(store: Store) -> None:
    created = registry.add_category(store, ACTOR, "POWER", " Power tools ")
    assert created["code"] == "POWER"
    assert created["name"] == "Power tools"
    registry.add_category(store, ACTOR, "ACCESS", "Access equipment")
    assert [row["code"] for row in registry.list_categories(store)] == ["ACCESS", "POWER"]
    assert registry.get_category(store, "POWER") == created
    with pytest.raises(ConflictError) as raised:
        registry.add_category(store, ACTOR, "POWER", "Again")
    assert raised.value.code == "duplicate_code"


def test_category_missing_and_blank_name(store: Store) -> None:
    with pytest.raises(NotFoundError) as missing:
        registry.get_category(store, "POWER")
    assert missing.value.code == "category_not_found"
    with pytest.raises(ValidationError) as blank:
        registry.add_category(store, ACTOR, "POWER", "")
    assert blank.value.code == "blank"


# --------------------------------------------------------------------------
# Customers
# --------------------------------------------------------------------------


def test_customer_defaults_and_credit_limit(store: Store) -> None:
    plain = customers.add_customer(store, ACTOR, "ACME", "Acme Builders")
    assert plain["contact"] == ""
    assert plain["credit_limit_cents"] == 0
    assert plain["blocked"] == 0
    trusted = customers.add_customer(
        store, ACTOR, "BETA", "Beta Hire", "ops@beta.example", credit_limit_cents=500_000
    )
    assert trusted["contact"] == "ops@beta.example"
    assert trusted["credit_limit_cents"] == 500_000
    assert customers.get_customer(store, "BETA") == trusted


def test_customer_rejects_negative_or_non_integer_credit(store: Store) -> None:
    for bad in (-1, True, 12.5):
        with pytest.raises(ValidationError) as raised:
            customers.add_customer(
                store,
                ACTOR,
                "ACME",
                "Acme",
                credit_limit_cents=bad,  # type: ignore[arg-type]
            )
        assert raised.value.code == "bad_money"
    assert customers.list_customers(store) == []


def test_customer_duplicate_and_missing(store: Store) -> None:
    customers.add_customer(store, ACTOR, "ACME", "Acme")
    with pytest.raises(ConflictError) as duplicate:
        customers.add_customer(store, ACTOR, "ACME", "Acme Two")
    assert duplicate.value.code == "duplicate_code"
    with pytest.raises(NotFoundError) as missing:
        customers.get_customer(store, "GHOST")
    assert missing.value.code == "customer_not_found"


def test_customer_blocking_filters_list_and_audits(store: Store) -> None:
    customers.add_customer(store, ACTOR, "ACME", "Acme")
    customers.add_customer(store, ACTOR, "BETA", "Beta")
    blocked = customers.set_customer_blocked(store, "credit-team", "ACME", True)
    assert blocked["blocked"] == 1
    assert [row["code"] for row in customers.list_customers(store)] == ["ACME", "BETA"]
    assert [row["code"] for row in customers.list_customers(store, include_blocked=False)] == [
        "BETA"
    ]
    unblocked = customers.set_customer_blocked(store, "credit-team", "ACME", False)
    assert unblocked["blocked"] == 0
    actions = [row["action"] for row in audit_rows(store)]
    assert actions == [
        "customer.create",
        "customer.create",
        "customer.block",
        "customer.unblock",
    ]


def test_customer_block_same_state_is_noop(store: Store) -> None:
    customers.add_customer(store, ACTOR, "ACME", "Acme")
    before = audit_rows(store)
    assert customers.set_customer_blocked(store, ACTOR, "ACME", False)["blocked"] == 0
    assert audit_rows(store) == before
    with pytest.raises(NotFoundError) as missing:
        customers.set_customer_blocked(store, ACTOR, "GHOST", True)
    assert missing.value.code == "customer_not_found"


# --------------------------------------------------------------------------
# Assets: creation and lookup
# --------------------------------------------------------------------------


def test_asset_creation_defaults_and_joined_codes(store: Store) -> None:
    seed_depot_and_category(store)
    created = make_asset(store, "DRILL-1", serial=" SN-001 ", meter_hours=120)
    assert created["status"] == "available"
    assert created["meter_hours"] == 120
    assert created["last_service_meter"] == 120
    assert created["service_interval_hours"] is None
    assert created["serial"] == "SN-001"
    assert created["category_code"] == "POWER"
    assert created["depot_code"] == "NORTH"
    assert created["daily_rate_cents"] == 4500
    assert created["deposit_cents"] == 20000
    assert created["replacement_cents"] == 150000
    assert registry.get_asset(store, "DRILL-1") == created


def test_asset_creation_with_service_interval(store: Store) -> None:
    seed_depot_and_category(store)
    created = make_asset(store, "GEN-1", meter_hours=40, service_interval_hours=250)
    assert created["service_interval_hours"] == 250
    assert created["last_service_meter"] == 40


def test_asset_requires_existing_category_and_depot(store: Store) -> None:
    registry.add_depot(store, ACTOR, "NORTH", "North")
    with pytest.raises(NotFoundError) as no_category:
        make_asset(store, "DRILL-1")
    assert no_category.value.code == "category_not_found"
    registry.add_category(store, ACTOR, "POWER", "Power")
    with pytest.raises(NotFoundError) as no_depot:
        make_asset(store, "DRILL-1", depot_code="NOWHERE")
    assert no_depot.value.code == "depot_not_found"
    assert registry.list_assets(store) == []


def test_asset_duplicate_code_conflicts(store: Store) -> None:
    seed_depot_and_category(store)
    make_asset(store, "DRILL-1")
    with pytest.raises(ConflictError) as raised:
        make_asset(store, "DRILL-1", name="Second drill")
    assert raised.value.code == "duplicate_code"
    assert registry.get_asset(store, "DRILL-1")["name"] == "Asset DRILL-1"


@pytest.mark.parametrize("field", ["daily_rate_cents", "deposit_cents", "replacement_cents"])
def test_asset_rejects_negative_money(store: Store, field: str) -> None:
    seed_depot_and_category(store)
    with pytest.raises(ValidationError) as raised:
        make_asset(store, "DRILL-1", **{field: -100})
    assert raised.value.code == "bad_money"
    assert registry.list_assets(store) == []


def test_asset_zero_money_is_allowed(store: Store) -> None:
    seed_depot_and_category(store)
    created = make_asset(store, "FREE-1", daily_rate_cents=0, deposit_cents=0, replacement_cents=0)
    assert created["daily_rate_cents"] == 0


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"meter_hours": -1}, "bad_int"),
        ({"meter_hours": True}, "bad_int"),
        ({"service_interval_hours": 0}, "bad_int"),
        ({"service_interval_hours": -50}, "bad_int"),
        ({"name": "  "}, "blank"),
    ],
)
def test_asset_rejects_bad_numbers_and_names(
    store: Store, overrides: dict[str, Any], code: str
) -> None:
    seed_depot_and_category(store)
    with pytest.raises(ValidationError) as raised:
        make_asset(store, "DRILL-1", **overrides)
    assert raised.value.code == code
    assert registry.list_assets(store) == []


def test_get_missing_asset(store: Store) -> None:
    with pytest.raises(NotFoundError) as raised:
        registry.get_asset(store, "GHOST-1")
    assert raised.value.code == "asset_not_found"


def test_list_assets_filters(store: Store) -> None:
    seed_depot_and_category(store)
    registry.add_depot(store, ACTOR, "SOUTH", "South")
    registry.add_category(store, ACTOR, "ACCESS", "Access")
    make_asset(store, "DRILL-1")
    make_asset(store, "DRILL-2")
    make_asset(store, "LADDER-1", category_code="ACCESS", depot_code="SOUTH")
    registry.set_asset_status(store, ACTOR, "DRILL-2", "maintenance")

    assert [row["code"] for row in registry.list_assets(store)] == [
        "DRILL-1",
        "DRILL-2",
        "LADDER-1",
    ]
    assert [row["code"] for row in registry.list_assets(store, depot_code="SOUTH")] == ["LADDER-1"]
    assert [row["code"] for row in registry.list_assets(store, category_code="POWER")] == [
        "DRILL-1",
        "DRILL-2",
    ]
    assert [row["code"] for row in registry.list_assets(store, status="maintenance")] == ["DRILL-2"]
    combined = registry.list_assets(
        store, depot_code="NORTH", category_code="POWER", status="available"
    )
    assert [row["code"] for row in combined] == ["DRILL-1"]
    assert registry.list_assets(store, depot_code="SOUTH", status="lost") == []


def test_list_assets_unknown_filter_is_an_error(store: Store) -> None:
    seed_depot_and_category(store)
    with pytest.raises(NotFoundError) as depot:
        registry.list_assets(store, depot_code="NOWHERE")
    assert depot.value.code == "depot_not_found"
    with pytest.raises(NotFoundError) as category:
        registry.list_assets(store, category_code="NOPE")
    assert category.value.code == "category_not_found"
    with pytest.raises(ValidationError) as status:
        registry.list_assets(store, status="rented")
    assert status.value.code == "bad_choice"


# --------------------------------------------------------------------------
# Assets: status lifecycle and meter
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "target"),
    [
        ("available", "maintenance"),
        ("available", "retired"),
        ("available", "lost"),
        ("maintenance", "available"),
        ("maintenance", "retired"),
        ("lost", "available"),
    ],
)
def test_asset_allowed_transitions(store: Store, start: str, target: str) -> None:
    seed_depot_and_category(store)
    make_asset(store, "DRILL-1")
    drive_to_status(store, "DRILL-1", start)
    updated = registry.set_asset_status(store, ACTOR, "DRILL-1", target)
    assert updated["status"] == target
    assert registry.get_asset(store, "DRILL-1")["status"] == target
    last = audit_rows(store)[-1]
    assert last["action"] == "asset.status"
    assert last["detail"] == f"DRILL-1: {start} -> {target}"


@pytest.mark.parametrize(
    ("start", "target"),
    [
        ("available", "available"),
        ("maintenance", "maintenance"),
        ("maintenance", "lost"),
        ("retired", "available"),
        ("retired", "maintenance"),
        ("retired", "lost"),
        ("retired", "retired"),
        ("lost", "maintenance"),
        ("lost", "retired"),
        ("lost", "lost"),
    ],
)
def test_asset_forbidden_transitions(store: Store, start: str, target: str) -> None:
    seed_depot_and_category(store)
    make_asset(store, "DRILL-1")
    drive_to_status(store, "DRILL-1", start)
    audit_before = audit_rows(store)
    with pytest.raises(StateError) as raised:
        registry.set_asset_status(store, ACTOR, "DRILL-1", target)
    assert raised.value.code == "bad_transition"
    assert raised.value.exit_status == 1
    assert registry.get_asset(store, "DRILL-1")["status"] == start
    assert audit_rows(store) == audit_before


def test_asset_status_rejects_unknown_status_and_missing_asset(store: Store) -> None:
    seed_depot_and_category(store)
    make_asset(store, "DRILL-1")
    with pytest.raises(ValidationError) as bad_status:
        registry.set_asset_status(store, ACTOR, "DRILL-1", "rented")
    assert bad_status.value.code == "bad_choice"
    with pytest.raises(NotFoundError) as missing:
        registry.set_asset_status(store, ACTOR, "GHOST-1", "lost")
    assert missing.value.code == "asset_not_found"


def test_meter_advances_and_equal_reading_is_accepted(store: Store) -> None:
    seed_depot_and_category(store)
    make_asset(store, "GEN-1", meter_hours=100)
    assert registry.update_asset_meter(store, ACTOR, "GEN-1", 100)["meter_hours"] == 100
    updated = registry.update_asset_meter(store, "yard", "GEN-1", 175)
    assert updated["meter_hours"] == 175
    assert updated["last_service_meter"] == 100
    last = audit_rows(store)[-1]
    assert (last["actor"], last["action"], last["detail"]) == (
        "yard",
        "asset.meter",
        "GEN-1: 100 -> 175 hours",
    )


def test_meter_refuses_to_go_backwards(store: Store) -> None:
    seed_depot_and_category(store)
    make_asset(store, "GEN-1", meter_hours=100)
    with pytest.raises(ValidationError) as raised:
        registry.update_asset_meter(store, ACTOR, "GEN-1", 99)
    assert raised.value.code == "meter_backwards"
    assert raised.value.exit_status == 2
    assert registry.get_asset(store, "GEN-1")["meter_hours"] == 100


def test_meter_rejects_negative_and_missing_asset(store: Store) -> None:
    seed_depot_and_category(store)
    make_asset(store, "GEN-1")
    with pytest.raises(ValidationError) as negative:
        registry.update_asset_meter(store, ACTOR, "GEN-1", -5)
    assert negative.value.code == "bad_int"
    with pytest.raises(NotFoundError) as missing:
        registry.update_asset_meter(store, ACTOR, "GHOST-1", 10)
    assert missing.value.code == "asset_not_found"


# --------------------------------------------------------------------------
# Kits
# --------------------------------------------------------------------------


def test_create_and_get_kit(store: Store) -> None:
    seed_depot_and_category(store)
    make_asset(store, "DRILL-1")
    make_asset(store, "BIT-SET")
    make_asset(store, "CASE-1")
    created = registry.create_kit(
        store, ACTOR, "DRILL-KIT", "Drill kit", ["DRILL-1", "CASE-1", "BIT-SET"]
    )
    assert created["code"] == "DRILL-KIT"
    assert created["name"] == "Drill kit"
    assert created["asset_codes"] == ["BIT-SET", "CASE-1", "DRILL-1"]
    assert registry.get_kit(store, "DRILL-KIT") == created
    last = audit_rows(store)[-1]
    assert last["action"] == "kit.create"
    assert last["detail"] == "DRILL-KIT: BIT-SET, CASE-1, DRILL-1"


def test_single_asset_kit_and_list_kits(store: Store) -> None:
    seed_depot_and_category(store)
    make_asset(store, "DRILL-1")
    make_asset(store, "SAW-1")
    registry.create_kit(store, ACTOR, "SAW-KIT", "Saw kit", ["SAW-1"])
    registry.create_kit(store, ACTOR, "DRILL-KIT", "Drill kit", ["DRILL-1", "SAW-1"])
    kits = registry.list_kits(store)
    assert [kit["code"] for kit in kits] == ["DRILL-KIT", "SAW-KIT"]
    assert kits[0]["asset_codes"] == ["DRILL-1", "SAW-1"]
    assert kits[1]["asset_codes"] == ["SAW-1"]


def test_kit_rejects_empty_duplicate_and_malformed_items(store: Store) -> None:
    seed_depot_and_category(store)
    make_asset(store, "DRILL-1")
    with pytest.raises(ValidationError) as empty:
        registry.create_kit(store, ACTOR, "KIT-1", "Kit", [])
    assert empty.value.code == "empty_kit"
    with pytest.raises(ValidationError) as duplicate:
        registry.create_kit(store, ACTOR, "KIT-1", "Kit", ["DRILL-1", " DRILL-1 "])
    assert duplicate.value.code == "duplicate_asset"
    with pytest.raises(ValidationError) as malformed:
        registry.create_kit(store, ACTOR, "KIT-1", "Kit", "DRILL-1")  # type: ignore[arg-type]
    assert malformed.value.code == "bad_kit_items"
    with pytest.raises(ValidationError) as bad_code:
        registry.create_kit(store, ACTOR, "KIT-1", "Kit", ["bad code"])
    assert bad_code.value.code == "bad_code"
    assert registry.list_kits(store) == []


def test_kit_with_missing_asset_rolls_back(store: Store) -> None:
    seed_depot_and_category(store)
    make_asset(store, "DRILL-1")
    audit_before = audit_rows(store)
    with pytest.raises(NotFoundError) as raised:
        registry.create_kit(store, ACTOR, "KIT-1", "Kit", ["DRILL-1", "GHOST-1"])
    assert raised.value.code == "asset_not_found"
    assert registry.list_kits(store) == []
    assert store.fetch_all("SELECT * FROM kit_items") == []
    assert audit_rows(store) == audit_before


def test_kit_duplicate_code_and_missing_kit(store: Store) -> None:
    seed_depot_and_category(store)
    make_asset(store, "DRILL-1")
    registry.create_kit(store, ACTOR, "KIT-1", "Kit", ["DRILL-1"])
    with pytest.raises(ConflictError) as duplicate:
        registry.create_kit(store, ACTOR, "KIT-1", "Kit again", ["DRILL-1"])
    assert duplicate.value.code == "duplicate_code"
    with pytest.raises(NotFoundError) as missing:
        registry.get_kit(store, "KIT-9")
    assert missing.value.code == "kit_not_found"


# --------------------------------------------------------------------------
# Audit trail across the registry
# --------------------------------------------------------------------------


def test_every_mutation_writes_one_audit_row(store: Store) -> None:
    seed_depot_and_category(store)
    customers.add_customer(store, ACTOR, "ACME", "Acme")
    make_asset(store, "DRILL-1")
    registry.create_kit(store, ACTOR, "KIT-1", "Kit", ["DRILL-1"])
    registry.set_asset_status(store, ACTOR, "DRILL-1", "maintenance")
    rows = audit_rows(store)
    assert [(row["action"], row["entity"]) for row in rows] == [
        ("depot.create", "depot"),
        ("category.create", "category"),
        ("customer.create", "customer"),
        ("asset.create", "asset"),
        ("kit.create", "kit"),
        ("asset.status", "asset"),
    ]
    assert all(row["actor"] == ACTOR for row in rows)
    assert all(row["entity_id"] is not None for row in rows)
    asset_id = registry.get_asset(store, "DRILL-1")["id"]
    assert rows[3]["entity_id"] == asset_id
    assert rows[5]["entity_id"] == asset_id


def test_failed_mutation_writes_no_audit_row(store: Store) -> None:
    registry.add_depot(store, ACTOR, "NORTH", "North")
    before = audit_rows(store)
    with pytest.raises(ConflictError):
        registry.add_depot(store, ACTOR, "NORTH", "North again")
    with pytest.raises(ValidationError):
        customers.add_customer(store, ACTOR, "ACME", "Acme", credit_limit_cents=-1)
    assert audit_rows(store) == before
