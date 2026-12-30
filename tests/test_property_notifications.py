"""Property notifications: exact inbox, digest, render and mark-read models."""

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import CREATED, audit_count, raises_code, run_cli, run_cli_json, seed_fleet, stamp
from kitward import notification_digest as digest_mod
from kitward import notifications as inbox
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

# fmt: off
UTC = timezone.utc
BASE = datetime(2026, 2, 2, 9, 0, tzinfo=UTC)
CUST = {1: ("CUST-1", "Alpha Builders"), 2: ("CUST-2", "Beta Sites"),
        3: ("CUST-BAD", "Blocked Co"), 4: ("CUST-3", "Ünïcode\nCo"), 5: ("CUST-4", "")}
STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

def ts(hours: float = 0) -> str:
    return stamp(BASE + timedelta(hours=hours))
def row(rid: int, cust: int, kind: str, message: str, created: str,
        read: str | None = None) -> dict[str, Any]:
    return {"id": rid, "customer_id": cust, "kind": kind, "message": message,
            "created_at": created, "read_at": read}
def seed_world(store: Store, rows: list[dict[str, Any]]) -> None:
    seed_fleet(store)
    with store.transaction() as conn:
        for cid in (4, 5):
            code, name = CUST[cid]
            conn.execute("INSERT INTO customers(id, code, name, blocked, created_at) "
                         "VALUES (?, ?, ?, 0, ?)", (cid, code, name, CREATED))
        for item in rows:
            conn.execute("INSERT INTO notifications(id, customer_id, kind, message, "
                         "created_at, read_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (item["id"], item["customer_id"], item["kind"], item["message"],
                          item["created_at"], item["read_at"]))
def ordered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: (r["created_at"], r["id"]))
def public(item: dict[str, Any], *, name: bool = False) -> dict[str, Any]:
    code, cust_name = CUST[item["customer_id"]]
    out = {"id": item["id"], "customer_code": code}
    if name:
        out["customer_name"] = cust_name
    out.update(kind=item["kind"], message=item["message"],
               created_at=item["created_at"], read_at=item["read_at"])
    return out
def expected_list(rows: list[dict[str, Any]], code: str,
                  unread: bool = False) -> list[dict[str, Any]]:
    mine = [r for r in rows if CUST[r["customer_id"]][0] == code
            and (not unread or r["read_at"] is None)]
    return [public(r) for r in ordered(mine)]
def expected_digest(rows: list[dict[str, Any]], customer: str | None = None,
                    kind: str | None = None) -> dict[str, Any]:
    picked = ordered([r for r in rows if r["read_at"] is None
                      and (customer is None or CUST[r["customer_id"]][0] == customer)
                      and (kind is None or r["kind"] == kind)])
    by_customer = []
    for code in sorted({CUST[r["customer_id"]][0] for r in picked}):
        mine = [r for r in picked if CUST[r["customer_id"]][0] == code]
        kinds = [{"kind": k, "count": len([r for r in mine if r["kind"] == k]),
                  "ids": [r["id"] for r in mine if r["kind"] == k]}
                 for k in sorted({r["kind"] for r in mine})]
        by_customer.append({"customer_code": code, "customer_name": CUST[mine[0]["customer_id"]][1],
                            "count": len(mine), "ids": [r["id"] for r in mine],
                            "oldest_at": mine[0]["created_at"], "newest_at": mine[-1]["created_at"],
                            "kinds": kinds,
                            "notifications": [public(r, name=True) for r in mine]})
    by_kind = []
    for name in sorted({r["kind"] for r in picked}):
        mine = [r for r in picked if r["kind"] == name]
        by_kind.append({"kind": name, "count": len(mine), "ids": [r["id"] for r in mine],
                        "customer_codes": sorted({CUST[r["customer_id"]][0] for r in mine}),
                        "oldest_at": mine[0]["created_at"], "newest_at": mine[-1]["created_at"]})
    return {"customer_code": customer, "kind": kind, "total_unread": len(picked),
            "customer_count": len(by_customer), "kind_count": len(by_kind),
            "ids": [r["id"] for r in picked],
            "oldest_at": picked[0]["created_at"] if picked else None,
            "newest_at": picked[-1]["created_at"] if picked else None,
            "by_customer": by_customer, "by_kind": by_kind}
def expected_render(digest: dict[str, Any]) -> str:
    total = digest["total_unread"]
    if total == 0:
        return "Unread notifications: 0\nNo unread notifications.\n"
    customers, kinds = digest["by_customer"], digest["by_kind"]
    lines = [f"Unread notifications: {total} across {len(customers)} "
             f"customer{'s' if len(customers) != 1 else ''} "
             f"({len(kinds)} kind{'s' if len(kinds) != 1 else ''})",
             f"Oldest: {digest['oldest_at']}  Newest: {digest['newest_at']}"]
    for group in customers:
        lines += ["", f"{group['customer_code']} ({group['customer_name']}): "
                      f"{group['count']} unread"]
        for entry in group["kinds"]:
            lines.append(f"  {entry['kind']}: {entry['count']}")
            for item in group["notifications"]:
                if item["kind"] != entry["kind"]:
                    continue
                parts = item["message"].splitlines() or [""]
                lines.append(f"    #{item['id']} {item['created_at']} {parts[0]}")
                lines += [f"      {part}" for part in parts[1:]]
    lines += ["", "By kind:"]
    lines += [f"  {e['kind']}: {e['count']} ({', '.join(e['customer_codes'])})" for e in kinds]
    return "\n".join(lines) + "\n"
def audit_rows(store: Store) -> list[dict[str, Any]]:
    return store.fetch_all("SELECT actor, action, entity, entity_id, detail FROM audit_log "
                           "WHERE entity = 'notification' ORDER BY id")

def test_seeded_world_exact_models(store: Store) -> None:
    rng = random.Random(20260202)  # noqa: S311 - seeded test data
    kinds = ["waitlist_promoted", "waitlist_expired", "waitlist_unavailable",
             "invoice_ready", "a b", ""]
    messages = ["GEN-1 is ready.", "Line one\nLine two\n\nLine four", "=2+2 formula",
                "Ünïcode ✓ message", "", "trailing space ", "ends with newline\n", "\n"]
    rows = []
    for rid in range(1, 71):
        created = ts(rng.choice([0, 0, 1, 2, 2, 5, 9, 26, 50]))
        read = ts(rng.choice([60, 61, 90])) if rng.random() < 0.4 else None
        rows.append(row(rid, rng.choice([1, 1, 2, 2, 3, 4]), rng.choice(kinds),
                        rng.choice(messages), created, read))
    shuffled = rows[:]
    rng.shuffle(shuffled)
    seed_world(store, shuffled)
    assert sum(r["read_at"] is None for r in rows) >= 20
    assert sum(r["read_at"] is not None for r in rows) >= 10
    assert len({r["kind"] for r in rows if r["read_at"] is None}) >= 4
    stamps = [r["created_at"] for r in rows]
    assert len(stamps) - len(set(stamps)) >= 20  # ordering ties are everywhere
    before = audit_count(store)
    for code in ("CUST-1", "CUST-2", "CUST-BAD", "CUST-3", "CUST-4"):
        for unread in (False, True):
            assert inbox.list_notifications(store, code, unread_only=unread) == \
                expected_list(rows, code, unread)
        assert inbox.list_notifications(store, f"  {code}  ") == expected_list(rows, code)
    for customer in (None, "CUST-1", "CUST-2", "CUST-BAD", "CUST-3", "CUST-4"):
        # The empty kind is stored and grouped, but cannot be filtered on:
        # a blank kind filter refuses typed instead of matching it.
        for kind in (None, *[k for k in kinds if k], "never_written", "WAITLIST_PROMOTED"):
            digest = digest_mod.unread_digest(store, customer_code=customer, kind=kind)
            assert digest == expected_digest(rows, customer, kind)
            assert digest_mod.render_digest_text(digest) == expected_render(digest)
    padded = digest_mod.unread_digest(store, customer_code=" CUST-1 ",
                                      kind=" waitlist_promoted ")
    assert padded == expected_digest(rows, "CUST-1", "waitlist_promoted")
    assert audit_count(store) == before  # every read above wrote nothing

def test_seeded_walk_mark_read_exact(store: Store) -> None:
    rng = random.Random(777)  # noqa: S311 - seeded test data
    rows = [row(rid, rng.choice([1, 2, 3, 4]), rng.choice(
        ["waitlist_promoted", "waitlist_expired", "invoice_ready"]),
        f"message {rid}", ts(rng.choice([0, 1, 1, 3, 8])),
        ts(40) if rid % 5 == 0 else None) for rid in range(1, 31)]
    seed_world(store, rows)
    model = {r["id"]: dict(r) for r in rows}
    audits: list[dict[str, Any]] = []
    counts = {"single": 0, "batch": 0, "unknown": 0, "duplicate": 0, "reread": 0}
    for _ in range(70):
        ids = list(model)
        move = rng.choice(["single", "batch", "batch", "unknown", "duplicate", "reread"])
        counts[move] += 1
        if move == "single":
            rid = rng.choice(ids)
            was = model[rid]["read_at"]
            result = inbox.mark_notification_read(store, "  tester  ", rid)
            if was is None:
                assert STAMP_RE.match(result["read_at"])
                model[rid]["read_at"] = result["read_at"]
                audits.append({"actor": "tester", "action": "notification.read",
                               "entity": "notification", "entity_id": rid,
                               "detail": f"read at {result['read_at']}"})
            assert result == public(model[rid])
        elif move == "reread":
            read_ids = [r for r in ids if model[r]["read_at"] is not None]
            rid = rng.choice(read_ids)
            assert inbox.mark_notification_read(store, "tester", rid) == public(model[rid])
        elif move == "unknown":
            picked = [*rng.sample(ids, 3), 9999, 8888]
            rng.shuffle(picked)
            with raises_code(NotFoundError, "not_found") as caught:
                digest_mod.mark_digest_read(store, "tester", picked)
            assert "9999" in caught.value.message and "8888" in caught.value.message
        elif move == "duplicate":
            rid = rng.choice(ids)
            with raises_code(ValidationError, "duplicate_notification"):
                digest_mod.mark_digest_read(store, "tester", [rid, rng.choice(ids), rid])
        else:
            picked = rng.sample(ids, rng.randint(1, 8))
            marked = [r for r in picked if model[r]["read_at"] is None]
            already = [r for r in picked if model[r]["read_at"] is not None]
            result = digest_mod.mark_digest_read(store, "tester", tuple(picked))
            if marked:
                assert STAMP_RE.match(result["read_at"])
                for rid in marked:
                    model[rid]["read_at"] = result["read_at"]
                    audits.append({"actor": "tester", "action": "notification.read",
                                   "entity": "notification", "entity_id": rid,
                                   "detail": f"read at {result['read_at']} via digest"})
            assert result == {"requested_ids": picked, "marked_read_ids": marked,
                              "already_read_ids": already, "marked_count": len(marked),
                              "already_read_count": len(already),
                              "read_at": result["read_at"] if marked else None}
        current = list(model.values())
        assert digest_mod.unread_digest(store) == expected_digest(current)
        assert inbox.list_notifications(store, "CUST-1") == expected_list(current, "CUST-1")
        assert audit_rows(store) == audits
    assert all(value >= 3 for value in counts.values())

def test_validation_precedence_and_boundaries(store: Store) -> None:
    rows = [row(1, 1, "waitlist_promoted", "hi", ts()), row(2, 2, "invoice_ready", "yo", ts(1))]
    seed_world(store, rows)
    before = (digest_mod.unread_digest(store), audit_count(store))
    for code, bad in (("blank", "  "), ("blank", 123), ("blank", None),
                      ("bad_code", "bad code!"), ("too_long", "x" * 65)):
        with raises_code(ValidationError, code):
            inbox.list_notifications(store, bad)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "not_found"):
        inbox.list_notifications(store, "cust-1")  # codes are case-sensitive
    # unread_only is a real bool or a typed refusal, never truthiness:
    # code shape is judged first, the flag before customer existence.
    for bad_flag in ("yes", 1, 0, None, 1.0, [], b"true"):
        with raises_code(ValidationError, "bad_bool") as caught:
            inbox.list_notifications(store, "CUST-1", unread_only=bad_flag)  # type: ignore[arg-type]
        assert len(caught.value.message) < 300
    with raises_code(ValidationError, "blank"):
        inbox.list_notifications(store, "  ", unread_only="yes")  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_bool"):
        inbox.list_notifications(store, "NOPE-1", unread_only="yes")  # type: ignore[arg-type]
    assert inbox.list_notifications(store, "CUST-1", unread_only=True) == \
        expected_list(rows, "CUST-1", True)
    assert inbox.list_notifications(store, "CUST-1", unread_only=False) == \
        expected_list(rows, "CUST-1")
    # Digest filter precedence: customer shape, then kind shape, then existence.
    for kwargs, error, code in (
            ({"customer_code": "bad code!", "kind": "  "}, ValidationError, "bad_code"),
            ({"customer_code": "NOPE-1", "kind": "  "}, ValidationError, "blank"),
            ({"customer_code": "NOPE-1", "kind": "x" * 65}, ValidationError, "too_long"),
            ({"customer_code": "NOPE-1"}, NotFoundError, "not_found"),
            ({"kind": 123}, ValidationError, "blank"),
            ({"kind": ""}, ValidationError, "blank"),
            ({"kind": "x" * 65}, ValidationError, "too_long")):
        with raises_code(error, code):
            digest_mod.unread_digest(store, **kwargs)  # type: ignore[arg-type]
    assert digest_mod.unread_digest(store, kind="x" * 64)["total_unread"] == 0
    assert digest_mod.unread_digest(store, kind="WAITLIST_PROMOTED")["total_unread"] == 0
    # Single mark: actor judged before the id, absurd ids never rendered.
    for actor, rid, code in (("  ", 0, "blank"), ("x" * 121, 1, "too_long"),
                             ("tester", True, "bad_int"), ("tester", 1.0, "bad_int"),
                             ("tester", "1", "bad_int"), ("tester", None, "bad_int"),
                             ("tester", 0, "bad_int"), ("tester", -3, "bad_int"),
                             ("tester", 2**63, "bad_int"), ("tester", 10**5000, "bad_int")):
        with raises_code(ValidationError, code) as caught:
            inbox.mark_notification_read(store, actor, rid)  # type: ignore[arg-type]
        assert len(caught.value.message) < 300
    with raises_code(NotFoundError, "not_found"):
        inbox.mark_notification_read(store, "tester", 2**63 - 1)
    # Batch mark: actor, then shape, then cap, then elements, then duplicates.
    for actor, ids, code in (("  ", [], "blank"), ("tester", None, "bad_ids"),
                             ("tester", "12", "bad_ids"), ("tester", b"12", "bad_ids"),
                             ("tester", 12, "bad_ids"), ("tester", {1, 2}, "bad_ids"),
                             ("tester", (i for i in [1]), "bad_ids"),
                             ("tester", [], "bad_ids"), ("tester", [0] * 1001, "too_many_ids"),
                             ("tester", [0, 0], "bad_int"), ("tester", [True], "bad_int"),
                             ("tester", [1.5], "bad_int"), ("tester", ["1"], "bad_int"),
                             ("tester", [10**5000], "bad_int")):
        with raises_code(ValidationError, code) as caught:
            digest_mod.mark_digest_read(store, actor, ids)  # type: ignore[arg-type]
        assert len(caught.value.message) < 300
    with raises_code(ValidationError, "duplicate_notification") as caught:
        digest_mod.mark_digest_read(store, "tester", [2, 1, 2, 1])
    assert caught.value.message.endswith("more than once: 2, 1")
    with raises_code(NotFoundError, "not_found"):
        digest_mod.mark_digest_read(store, "tester", list(range(1000, 2000)))
    # Foreign render mappings refuse typed, naming what is missing.
    for foreign in ({}, {"total_unread": 0}, {"by_customer": [], "by_kind": []}):
        with raises_code(ValidationError, "bad_digest"):
            digest_mod.render_digest_text(foreign)
    empty = {"total_unread": 0, "by_customer": [], "by_kind": []}
    assert digest_mod.render_digest_text(empty) == \
        "Unread notifications: 0\nNo unread notifications.\n"
    assert (digest_mod.unread_digest(store), audit_count(store)) == before

def test_ordering_current_register_and_notify(store: Store) -> None:
    rows = [row(9, 1, "waitlist_expired", "tie b", ts(2)),
            row(4, 1, "waitlist_expired", "tie a", ts(2)),
            row(7, 2, "waitlist_expired", "early", ts(1)),
            row(3, 3, "invoice_ready", "blocked", ts(3))]
    seed_world(store, rows)
    assert [r["id"] for r in inbox.list_notifications(store, "CUST-1")] == [4, 9]
    digest = digest_mod.unread_digest(store)
    assert digest["ids"] == [7, 4, 9, 3]
    assert [g["customer_code"] for g in digest["by_customer"]] == ["CUST-1", "CUST-2", "CUST-BAD"]
    assert digest["by_kind"][1]["customer_codes"] == ["CUST-1", "CUST-2"]
    # The register is live: renames reorder groups and relabel at once.
    with store.transaction() as conn:
        conn.execute("UPDATE customers SET code = 'AAA-1', name = 'Renamed' WHERE id = 1")
        conn.execute("UPDATE notifications SET kind = 'aaa_kind' WHERE id = 3")
    CUST[1] = ("AAA-1", "Renamed")
    try:
        moved = digest_mod.unread_digest(store)
        assert [g["customer_code"] for g in moved["by_customer"]] == ["AAA-1", "CUST-2", "CUST-BAD"]
        assert moved == expected_digest(
            [dict(r, kind="aaa_kind") if r["id"] == 3 else r for r in rows])
        with raises_code(NotFoundError, "not_found"):
            inbox.list_notifications(store, "CUST-1")
    finally:
        CUST[1] = ("CUST-1", "Alpha Builders")
        with store.transaction() as conn:
            conn.execute("UPDATE customers SET code = 'CUST-1', "
                         "name = 'Alpha Builders' WHERE id = 1")
            conn.execute("UPDATE notifications SET kind = 'invoice_ready' WHERE id = 3")
    # An empty inbox is a real empty answer for a known customer.
    assert inbox.list_notifications(store, "CUST-4") == []
    empty = digest_mod.unread_digest(store, customer_code="CUST-4")
    assert empty == expected_digest(rows, "CUST-4")
    assert digest_mod.render_digest_text(empty).endswith("No unread notifications.\n")
    # notify writes verbatim inside the caller's transaction, unaudited itself.
    before = audit_count(store)
    with store.transaction() as conn:
        new_id = inbox.notify(conn, 2, " padded kind ", " padded message ")
    assert new_id == 10
    mine = inbox.list_notifications(store, "CUST-2")
    assert mine[-1]["kind"] == " padded kind " and mine[-1]["message"] == " padded message "
    assert mine[-1]["read_at"] is None and STAMP_RE.match(mine[-1]["created_at"])
    assert audit_count(store) == before
    with pytest.raises(RuntimeError), store.transaction() as conn:
        inbox.notify(conn, 2, "rolled_back", "gone")
        raise RuntimeError("caller aborts")
    assert digest_mod.unread_digest(store, kind="rolled_back")["total_unread"] == 0

def test_read_state_edges_exact(store: Store) -> None:
    rows = [row(1, 1, "waitlist_promoted", "unread", ts()),
            row(2, 1, "waitlist_promoted", "empty read stamp", ts(1), ""),
            row(3, 1, "waitlist_promoted", "garbage read stamp", ts(2), "not-a-time"),
            row(4, 2, "a b", "spaced kind", ts(3))]
    seed_world(store, rows)
    assert [r["id"] for r in inbox.list_notifications(store, "CUST-1", unread_only=True)] == [1]
    assert digest_mod.unread_digest(store) == expected_digest(rows)
    assert digest_mod.unread_digest(store, kind="a b")["ids"] == [4]
    # Any non-null read stamp is history: kept verbatim, never re-audited.
    for rid, stamp_text in ((2, ""), (3, "not-a-time")):
        result = inbox.mark_notification_read(store, "tester", rid)
        assert result["read_at"] == stamp_text
    batch = digest_mod.mark_digest_read(store, "tester", [3, 2])
    assert batch == {"requested_ids": [3, 2], "marked_read_ids": [],
                     "already_read_ids": [3, 2], "marked_count": 0,
                     "already_read_count": 2, "read_at": None}
    assert audit_rows(store) == []
    # Clearing the last unread flips the digest to its exact empty shape.
    digest_mod.mark_digest_read(store, "tester", [1, 4])
    cleared = digest_mod.unread_digest(store)
    assert cleared == expected_digest([dict(r, read_at=r["read_at"] or ts(99)) for r in rows])
    assert cleared["oldest_at"] is None and cleared["newest_at"] is None
    assert digest_mod.render_digest_text(cleared) == \
        "Unread notifications: 0\nNo unread notifications.\n"

def test_cli_notification_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    opened = Store.open(db)
    rows = [row(1, 1, "waitlist_promoted", "GEN-1 ready\nConfirm soon", ts()),
            row(2, 2, "waitlist_expired", "window gone", ts(1)),
            row(3, 1, "waitlist_expired", "already seen", ts(2), ts(3))]
    seed_world(opened, rows)
    opened.close()
    code, listed = run_cli_json(db, capsys, "notification", "list", "--customer", "CUST-1")
    assert code == 0 and listed == expected_list(rows, "CUST-1")
    code, unread = run_cli_json(db, capsys, "notification", "list", "--customer", "CUST-1",
                                "--unread")
    assert code == 0 and unread == expected_list(rows, "CUST-1", True)
    code, digest = run_cli_json(db, capsys, "notification", "digest")
    assert code == 1 and digest == expected_digest(rows)  # unread waiting is negative
    assert run_cli(db, "notification", "digest-text") == 1
    text = capsys.readouterr().out
    assert expected_render(expected_digest(rows)).splitlines()[0] in text
    code, filtered = run_cli_json(db, capsys, "notification", "digest", "--customer", "CUST-2",
                                  "--kind", "waitlist_expired")
    assert code == 1 and filtered == expected_digest(rows, "CUST-2", "waitlist_expired")
    code, read = run_cli_json(db, capsys, "notification", "read", "1")
    assert code == 0 and read["id"] == 1 and STAMP_RE.match(read["read_at"])
    code, batch = run_cli_json(db, capsys, "notification", "mark-read", "2", "3")
    assert code == 0 and batch["marked_read_ids"] == [2] and batch["already_read_ids"] == [3]
    code, cleared = run_cli_json(db, capsys, "notification", "digest")
    assert code == 0 and cleared["total_unread"] == 0
    assert run_cli(db, "notification", "digest-text") == 0
    capsys.readouterr()
    code, error = run_cli_json(db, capsys, "notification", "list", "--customer", "NOPE-1")
    assert code == 1 and error["error"] == "not_found"
    code, error = run_cli_json(db, capsys, "notification", "read", "9999")
    assert code == 1 and error["error"] == "not_found"
    code, error = run_cli_json(db, capsys, "notification", "mark-read", "1", "1")
    assert code == 2 and error["error"] == "duplicate_notification"
    code, error = run_cli_json(db, capsys, "notification", "digest", "--kind", "x" * 65)
    assert code == 2 and error["error"] == "too_long"
# fmt: on
