"""Property laws for the audit trail, against a first-principles model.

The audit log is the attribution record every mutation writes inside its
own transaction. These laws pin what may enter it, what a refusal or a
rollback leaves behind, how real mutations are attributed, and how the
CLI listing projects it -- exactly, row for row.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import random
import re
from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import audit_count, raises_code, run_cli_json
from kitward import customers, registry
from kitward.cli import main as cli_main
from kitward.errors import KitwardError, ValidationError
from kitward.store import Store

STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def rows(store: Store) -> list[dict[str, Any]]:
    return store.fetch_all("SELECT * FROM audit_log ORDER BY id")


def projection(store: Store) -> list[tuple[Any, ...]]:
    return [
        (row["id"], row["actor"], row["action"], row["entity"], row["entity_id"], row["detail"])
        for row in rows(store)
    ]


def assert_stamps(store: Store) -> None:
    stamps = [row["created_at"] for row in rows(store)]
    for stamp in stamps:
        assert STAMP.match(stamp), stamp
        datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    # Second-precision UTC stamps never run backwards in id order.
    assert stamps == sorted(stamps)


def test_seeded_walk_agrees_with_model(store: Store) -> None:
    rng = random.Random(20261226)
    actors = ["ada", "  oli  ", "VIC", "operator-7", "x" * 120]
    actions = ["thing.create", "thing.update", "thing.retire", "x"]
    entities = ["thing", "asset", "customer", "depot"]
    details = ["", "  padded detail  ", "=formula-like", "ünïcode ✓", "line\nbreak", "d" * 900]
    # Each fault: (actor, action, entity, entity_id, detail, expected code).
    faults: list[tuple[Any, Any, Any, Any, Any, str]] = [
        ("", "thing.create", "thing", 1, "", "blank"),
        ("   ", "thing.create", "thing", 1, "", "blank"),
        (None, "thing.create", "thing", 1, "", "blank"),
        ("a" * 121, "thing.create", "thing", 1, "", "too_long"),
        ("ada", "", "thing", 1, "", "blank"),
        ("ada", "a" * 201, "thing", 1, "", "too_long"),
        ("ada", "thing.create", " ", 1, "", "blank"),
        ("ada", "thing.create", "e" * 201, 1, "", "too_long"),
        ("ada", "thing.create", "thing", True, "", "bad_int"),
        ("ada", "thing.create", "thing", 1.5, "", "bad_int"),
        ("ada", "thing.create", "thing", "7", "", "bad_int"),
        ("ada", "thing.create", "thing", 2**63, "", "bad_int"),
        ("ada", "thing.create", "thing", -(2**63) - 1, "", "bad_int"),
        ("ada", "thing.create", "thing", 10**5000, "", "bad_int"),
        ("ada", "thing.create", "thing", 1, None, "bad_text"),
        ("ada", "thing.create", "thing", 1, 7, "bad_text"),
        ("ada", "thing.create", "thing", 1, ["detail"], "bad_text"),
    ]
    model: list[tuple[Any, ...]] = []
    counts = {"valid": 0, "fault": 0, "rollback": 0}
    fault_kinds: set[int] = set()
    for _ in range(240):
        kind = rng.choices(["valid", "fault", "rollback"], weights=[6, 3, 1])[0]
        counts[kind] += 1
        if kind == "fault":
            index = rng.randrange(len(faults))
            fault_kinds.add(index)
            actor, action, entity, entity_id, detail, code = faults[index]
            with raises_code(ValidationError, code), store.transaction():
                store.audit(actor, action, entity, entity_id, detail)
        else:
            actor = rng.choice(actors)
            action = rng.choice(actions)
            entity = rng.choice(entities)
            entity_id = rng.choice([None, 0, -1, 1, 42, 2**63 - 1, -(2**63)])
            detail = rng.choice(details)
            if kind == "rollback":
                with pytest.raises(RuntimeError), store.transaction():
                    store.audit(actor, action, entity, entity_id, detail)
                    raise RuntimeError("abort the mutation")
            else:
                with store.transaction():
                    store.audit(actor, action, entity, entity_id, detail)
                # Actor/action/entity are stripped; detail is stored exact.
                model.append(
                    (
                        len(model) + 1,
                        actor.strip(),
                        action.strip(),
                        entity.strip(),
                        entity_id,
                        detail,
                    )
                )
        # After every operation the trail is exactly the model: refused
        # and rolled-back audits leave no row and consume no id.
        assert projection(store) == model
        assert audit_count(store) == len(model)
    assert counts["valid"] > 100 and counts["rollback"] > 5
    assert fault_kinds == set(range(len(faults)))
    assert_stamps(store)


def test_audit_is_atomic_with_its_transaction(store: Store) -> None:
    # Outside a write transaction an audit would detach from its
    # mutation, so it is refused and writes nothing.
    with raises_code(ValidationError, "audit_outside_transaction"):
        store.audit("ada", "thing.create", "thing", 1)
    assert rows(store) == []

    # Mutation and audit commit together.
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(code, name, address, active, created_at) "
            "VALUES ('NORTH', 'North', '', 1, '2026-01-01T00:00:00Z')"
        )
        store.audit("ada", "depot.create", "depot", 1, "NORTH")
    assert audit_count(store) == 1

    # A failure after the audit rolls the audit back with the mutation.
    with pytest.raises(RuntimeError), store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(code, name, address, active, created_at) "
            "VALUES ('SOUTH', 'South', '', 1, '2026-01-01T00:00:00Z')"
        )
        store.audit("ada", "depot.create", "depot", 2, "SOUTH")
        raise RuntimeError("mutation failed")
    assert store.fetch_all("SELECT code FROM depots ORDER BY id") == [{"code": "NORTH"}]
    assert audit_count(store) == 1

    # A caught inner failure rolls back only the inner audit (savepoint);
    # the outer audit still commits.
    with store.transaction():
        store.audit("ada", "outer.step", "thing", 1)
        with pytest.raises(RuntimeError), store.transaction():
            store.audit("ada", "inner.step", "thing", 2)
            raise RuntimeError("inner failed")
        store.audit("ada", "outer.done", "thing", 3)
    assert [row["action"] for row in rows(store)] == [
        "depot.create",
        "outer.step",
        "outer.done",
    ]

    # A caught refusal inside a transaction does not poison it: the
    # valid audit beside it commits, the refused one never lands.
    with store.transaction():
        with raises_code(ValidationError, "blank"):
            store.audit("  ", "thing.create", "thing", 1)
        store.audit("ada", "thing.create", "thing", 1)
    assert projection(store)[-1][2] == "thing.create"

    # Once committed, the trail is closed again.
    with raises_code(ValidationError, "audit_outside_transaction"):
        store.audit("ada", "thing.create", "thing", 1)
    assert_stamps(store)


def test_validation_precedence_and_boundaries(store: Store) -> None:
    # Stacked faults pin the order: transaction, entity_id, detail,
    # actor, action, entity.
    with raises_code(ValidationError, "audit_outside_transaction"):
        store.audit("", "", "", "bad", None)  # type: ignore[arg-type]
    stacked: list[tuple[tuple[Any, ...], str]] = [
        (("", "", "", "bad", None), "bad_int"),
        (("", "", "", 1, None), "bad_text"),
        (("", "", "", 1, ""), "blank"),  # actor before action/entity
        (("ada", "", "", 1, ""), "blank"),  # action before entity
        (("ada", "a" * 201, "", 1, ""), "too_long"),
        (("ada", "thing.create", "", 1, ""), "blank"),
        (("a" * 121, "a" * 201, "e" * 201, 1, ""), "too_long"),
    ]
    for args, code in stacked:
        with raises_code(ValidationError, code), store.transaction():
            store.audit(*args)
    assert rows(store) == []

    # Absurd ids refuse typed with a short message, never rendered.
    with raises_code(ValidationError, "bad_int") as caught, store.transaction():
        store.audit("ada", "thing.create", "thing", 10**5000)
    assert len(caught.value.message) < 100

    # Exact boundaries are admitted, stripped; one past refuses.
    with store.transaction():
        store.audit(" " + "a" * 120 + " ", "b" * 200, "c" * 200, None, "  exact  ")
    row = rows(store)[0]
    assert (row["actor"], row["action"], row["entity"]) == ("a" * 120, "b" * 200, "c" * 200)
    assert row["entity_id"] is None and row["detail"] == "  exact  "
    for args in [
        ("a" * 121, "thing.create", "thing", 1, ""),
        ("ada", "b" * 201, "thing", 1, ""),
        ("ada", "thing.create", "c" * 201, 1, ""),
    ]:
        with raises_code(ValidationError, "too_long"), store.transaction():
            store.audit(*args)
    assert audit_count(store) == 1

    # Detail has no length cap and is never cleaned: a long hostile
    # detail round-trips byte for byte.
    detail = "  =SUM(A1:A9)\r\n\x00" + "d" * 5000
    with store.transaction():
        store.audit("ada", "thing.note", "thing", 9, detail)
    assert rows(store)[-1]["detail"] == detail


def test_real_mutations_are_attributed_exactly_once(store: Store) -> None:
    registry.add_depot(store, "  ada  ", "NORTH", "North")
    registry.add_category(store, "ada", "POWER", "Power")
    customers.add_customer(store, "oli", "CUST-1", "Customer")
    registry.add_asset(store, "ada", "GEN-1", "Generator", "POWER", "NORTH", 1000, 500, 9000)
    assert projection(store) == [
        (1, "ada", "depot.create", "depot", 1, "NORTH"),
        (2, "ada", "category.create", "category", 1, "POWER"),
        (3, "oli", "customer.create", "customer", 1, "CUST-1"),
        (4, "ada", "asset.create", "asset", 1, "GEN-1 at NORTH"),
    ]

    # Refused mutations and pure reads add nothing to the trail.
    before = projection(store)
    with pytest.raises(KitwardError):
        registry.add_depot(store, "ada", "NORTH", "Duplicate")
    with pytest.raises(KitwardError):
        registry.add_asset(store, "ada", "GEN-2", "Gen", "MISSING", "NORTH", 1, 1, 1)
    registry.list_depots(store)
    registry.list_categories(store)
    customers.list_customers(store)
    assert projection(store) == before

    # A mutation rolled back by an outer transaction takes its audit
    # row with it; the register row goes too.
    with pytest.raises(RuntimeError), store.transaction():
        registry.add_depot(store, "ada", "SOUTH", "South")
        raise RuntimeError("abort")
    assert projection(store) == before
    assert [row["code"] for row in registry.list_depots(store)] == ["NORTH"]
    assert_stamps(store)


def test_cli_listing_is_an_exact_projection(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    with store.transaction():
        for index in range(130):
            entity = "asset" if index % 3 else "depot"
            store.audit(f"actor-{index % 5}", f"thing.step{index}", entity, index % 7, f"d{index}")
    model = rows(store)
    db = str(store.path)

    def listed(*args: str) -> list[dict[str, Any]]:
        code, document = run_cli_json(db, capsys, "audit", "list", *args)
        assert code == 0, document
        return document

    # Default limit is the newest 100, presented oldest first.
    assert listed() == model[-100:]
    assert listed("--limit", "1") == model[-1:]
    assert listed("--limit", "130") == model
    assert listed("--limit", "10000") == model
    # Filters compose exactly; unknown values answer empty, not error.
    assert listed("--entity", "asset", "--limit", "10000") == [
        row for row in model if row["entity"] == "asset"
    ]
    assert listed("--id", "3", "--limit", "10000") == [
        row for row in model if row["entity_id"] == 3
    ]
    assert listed("--entity", "depot", "--id", "0", "--limit", "10000") == [
        row for row in model if row["entity"] == "depot" and row["entity_id"] == 0
    ]
    assert listed("--entity", "missing") == []
    assert listed("--id", "-5") == []
    # A limit caps the filtered set's newest rows, still oldest first.
    assets = [row for row in model if row["entity"] == "asset"]
    assert listed("--entity", "asset", "--limit", "4") == assets[-4:]

    # Listing is a pure read: the trail is untouched by every call above.
    assert rows(store) == model

    # A non-positive limit is a typed refusal, exit 2.
    for limit in ("0", "-1"):
        code, document = run_cli_json(db, capsys, "audit", "list", "--limit", limit)
        assert code == 2
        assert document["error"] == "bad_limit"
    assert rows(store) == model

    # The SQLite int64 boundaries themselves are admitted.
    assert listed("--id", str(2**63 - 1)) == []
    assert listed("--id", str(-(2**63))) == []
    assert listed("--limit", str(2**63 - 1)) == model

    # One past the boundary, and absurd digit counts, refuse typed at
    # parse time (exit 2) instead of overflowing the SQLite binding;
    # the absurd value is never rendered back.
    absurd = "9" * 5000
    for flag, value in [
        ("--id", str(2**63)),
        ("--id", str(-(2**63) - 1)),
        ("--id", "9" * 25),
        ("--id", absurd),
        ("--id", "-" + absurd),
        ("--limit", str(2**63)),
        ("--limit", "-" + "9" * 25),
        ("--limit", absurd),
    ]:
        with pytest.raises(SystemExit) as raised:
            cli_main(["--db", db, "--json", "audit", "list", flag, value])
        captured = capsys.readouterr()
        assert raised.value.code == 2
        assert captured.out == ""
        assert "out of range" in captured.err
        assert value not in captured.err
        assert len(captured.err) < 500
    assert rows(store) == model


def test_ids_and_stamps_are_monotonic(store: Store) -> None:
    # Interleaved commits, refusals and rollbacks: committed ids are
    # consecutive from 1 and stamps never go backwards.
    for index in range(60):
        if index % 5 == 4:
            with pytest.raises(RuntimeError), store.transaction():
                store.audit("ada", "thing.abort", "thing", index)
                raise RuntimeError("abort")
        elif index % 5 == 3:
            with raises_code(ValidationError, "bad_int"), store.transaction():
                store.audit("ada", "thing.bad", "thing", "nope")  # type: ignore[arg-type]
        else:
            with store.transaction():
                store.audit("ada", f"thing.step{index}", "thing", index)
    committed = rows(store)
    assert [row["id"] for row in committed] == list(range(1, len(committed) + 1))
    assert [row["entity_id"] for row in committed] == [
        index for index in range(60) if index % 5 not in (3, 4)
    ]
    assert_stamps(store)
    # Every stamp is a real recent UTC instant, not a placeholder.
    latest = datetime.strptime(committed[-1]["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    assert abs((datetime.now(timezone.utc) - latest).total_seconds()) < 3600
