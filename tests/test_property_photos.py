"""Property laws for the condition photo register and pair gaps.

Seeded walk against a model, pair accounting, corrupt markers,
precedence, timing/link boundaries, current register, CLI exits.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    audit_count,
    insert_reservation,
    raises_code,
    run_cli_json,
    seed_fleet,
)
from kitward import asset_photos as photos
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
OUT = datetime(2026, 2, 2, 9, 0, tzinfo=UTC)
BACK = datetime(2026, 2, 4, 9, 0, tzinfo=UTC)
OUT_S, BACK_S = "2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z"
ASSETS = {1: "GEN-1", 2: "GEN-2", 3: "DRILL-1", 4: "SAW-1"}
FIELDS = ("asset_code", "kind", "reference", "taken_at", "rental_id", "readable")
ERRORS = dict.fromkeys(["rental_not_found", "asset_not_found"], NotFoundError)
ERRORS.update(rental_not_returned=StateError, duplicate_photo=ConflictError)


def raises(code):
    return raises_code(ERRORS.get(code, ValidationError), code)


def rent(store, customer_id, asset_ids, status="returned", returned_at=BACK_S):
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, 10_000) for asset_id in asset_ids],
        starts_at=OUT_S,
        ends_at=BACK_S,
        quoted_cents=20_000,
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (reservation_id, OUT_S, BACK_S, returned_at, status, OUT_S),
    )
    return int(cursor.lastrowid or 0)


def reg(store, asset, reference, kind, at=OUT, **kwargs):
    return photos.register_photo(store, "sam", asset, reference, kind, at, **kwargs)


def projection(rows):
    return [tuple(p[field] for field in FIELDS) for p in rows]


def marker(store, asset_id, detail):
    store.audit(
        "sam",
        photos.REGISTERED_ACTION,
        "asset",
        asset_id,
        detail if isinstance(detail, str) else json.dumps(detail),
    )


def assert_pairs(store, rentals, model):
    assert projection(photos.list_photos(store)) == model
    report = photos.missing_pairs(store)
    counts = {}
    for code, kind, _ref, _at, rid, _ok in model:
        if rid is not None and kind in ("checkout", "return"):
            counts[(rid, code, kind)] = counts.get((rid, code, kind), 0) + 1
    lines = []
    for rid, (asset_ids, status) in rentals.items():
        for asset_id in asset_ids:
            checkout = counts.get((rid, ASSETS[asset_id], "checkout"), 0)
            returned = counts.get((rid, ASSETS[asset_id], "return"), 0)
            missing = (["checkout"] if not checkout else []) + (
                ["return"] if status == "returned" and not returned else []
            )
            lines.append((rid, ASSETS[asset_id], checkout, returned, missing))
    keys = ("asset_code", "checkout_photos", "return_photos", "missing")
    actual = [
        (e["rental_id"], *(line[k] for k in keys)) for e in report["rentals"] for line in e["lines"]
    ]
    assert sorted(actual) == sorted(lines)
    for field, want in [
        ("lines_checked", len(lines)),
        ("complete_lines", sum(1 for line in lines if not line[4])),
        ("missing_checkout", sum(1 for x in lines if "checkout" in x[4])),
        ("missing_return", sum(1 for x in lines if "return" in x[4])),
    ]:
        assert report[field] == want
    assert report["complete_rentals"] + report["incomplete_rentals"] == len(rentals)
    assert report["unreadable_records"] == 0


def test_seeded_registration_walk(store: Store) -> None:
    seed_fleet(store)
    rentals = {
        rent(store, 1, [1, 3]): ([1, 3], "returned"),
        rent(store, 2, [2]): ([2], "returned"),
        rent(store, 1, [4], status="out", returned_at=None): ([4], "out"),
        rent(store, 2, [1, 2], status="out", returned_at=None): ([1, 2], "out"),
    }
    rng = random.Random(20260202)
    model, seen, outcomes = [], set(), {}
    base_audit = audit_count(store)
    for step in range(260):
        asset_id = rng.choice(sorted(ASSETS))
        kind = rng.choice(photos.PHOTO_KINDS)
        rental_id = rng.choice([None, *rentals, 999])
        reference = f"p/{rng.randrange(6)}.jpg"
        taken = BACK + timedelta(seconds=rng.choice([-3600, -1, 0, 1, 3600]))
        on_rental = rental_id in rentals and asset_id in rentals[rental_id][0]
        returned = rental_id in rentals and rentals[rental_id][1] == "returned"
        # Predict from the documented rules, in the module's order.
        if kind in ("checkout", "return") and rental_id is None:
            expected = "rental_required"
        elif rental_id == 999:
            expected = "rental_not_found"
        elif rental_id is not None and not on_rental:
            expected = "asset_not_on_rental"
        elif kind == "return" and not returned:
            expected = "rental_not_returned"
        elif (kind == "return" and taken < BACK) or (
            kind == "checkout" and returned and taken > BACK
        ):
            expected = "bad_time"
        elif (ASSETS[asset_id], kind, reference, rental_id) in seen:
            expected = "duplicate_photo"
        else:
            expected = None
        outcomes[expected or "ok"] = outcomes.get(expected or "ok", 0) + 1
        if expected is None:
            photo = reg(store, ASSETS[asset_id], reference, kind, taken, rental_id=rental_id)
            stamp = f"{taken:%Y-%m-%dT%H:%M:%SZ}"
            entry = (ASSETS[asset_id], kind, reference, stamp, rental_id, True)
            assert projection([photo]) == [entry]
            model.append(entry)
            seen.add((ASSETS[asset_id], kind, reference, rental_id))
        else:
            with raises(expected):
                reg(store, ASSETS[asset_id], reference, kind, taken, rental_id=rental_id)
        assert audit_count(store) == base_audit + len(model)
        if step % 20 == 19 or step == 259:
            assert_pairs(store, rentals, model)
    assert sorted(outcomes) == [
        "asset_not_on_rental",
        "bad_time",
        "duplicate_photo",
        "ok",
        "rental_not_found",
        "rental_not_returned",
        "rental_required",
    ]


def test_missing_pairs_whole_report(store: Store) -> None:
    seed_fleet(store)
    returned = rent(store, 1, [1, 3])
    bare = rent(store, 2, [2])
    out = rent(store, 1, [4], status="out", returned_at=None)
    line_less = rent(store, 2, [])
    reg(store, "GEN-1", "a.jpg", "checkout", rental_id=returned)
    reg(store, "GEN-1", "b.jpg", "return", BACK, rental_id=returned)
    reg(store, "GEN-1", "c.jpg", "return", BACK, rental_id=returned)
    reg(store, "DRILL-1", "d.jpg", "inspection", BACK, rental_id=returned)
    reg(store, "SAW-1", "e.jpg", "inspection", rental_id=out)
    # Direct markers naming a wrong asset or rental satisfy no line.
    with store.transaction():
        for asset_id, rid in ((2, returned), (1, 9999)):
            marker(
                store,
                asset_id,
                {
                    "kind": "checkout",
                    "reference": f"fake-{rid}.jpg",
                    "taken_at": OUT_S,
                    "rental_id": rid,
                    "note": "",
                },
            )
    before = audit_count(store)
    report = photos.missing_pairs(store)
    assert audit_count(store) == before  # read-only
    # The line-less rental is not checked at all.
    assert [e["rental_id"] for e in report["rentals"]] == [returned, bare, out]
    for field, want in [
        ("rentals_checked", 3),
        ("complete_rentals", 0),
        ("incomplete_rentals", 3),
        ("lines_checked", 4),
        ("complete_lines", 1),
        ("missing_checkout", 3),
        ("missing_return", 2),
        ("unreadable_records", 0),
    ]:
        assert report[field] == want
    first = report["rentals"][0]
    assert first["customer_code"] == "CUST-1" and first["complete"] is False
    assert [first[k] for k in ("checked_out_at", "due_at", "returned_at")] == [
        OUT_S,
        BACK_S,
        BACK_S,
    ]
    # Lines are asset-code ordered; two return angles count twice.
    assert first["lines"][0] == {
        "asset_code": "DRILL-1",
        "depot_code": "SOUTH",
        "checkout_photos": 0,
        "return_photos": 0,
        "return_pending": False,
        "missing": ["checkout", "return"],
        "complete": False,
    }
    gen = first["lines"][1]
    keys = ("asset_code", "depot_code", "checkout_photos", "return_photos", "missing", "complete")
    assert tuple(gen[k] for k in keys) == ("GEN-1", "NORTH", 1, 2, [], True)
    out_entry = report["rentals"][2]
    assert out_entry["returned_at"] is None and out_entry["complete"] is False
    assert out_entry["lines"][0]["return_pending"] is True
    assert out_entry["lines"][0]["missing"] == ["checkout"]
    # A single-rental report is the same entry with its own totals.
    single = photos.missing_pairs(store, returned)
    assert single["rentals"] == [first]
    for field, want in [
        ("lines_checked", 2),
        ("complete_lines", 1),
        ("missing_checkout", 1),
        ("missing_return", 1),
    ]:
        assert single[field] == want
    empty = photos.missing_pairs(store, line_less)  # checks nothing, not unknown
    assert empty["rentals"] == [] and empty["rentals_checked"] == 0
    with raises("bad_int"):
        photos.missing_pairs(store, -(10**5000))


def test_corrupt_markers_and_listing(store: Store) -> None:
    seed_fleet(store)
    returned = rent(store, 1, [1])
    reg(store, "GEN-1", "a.jpg", "checkout", rental_id=returned)
    reg(store, "GEN-1", "b.jpg", "inspection", rental_id=returned)
    reg(store, "GEN-1", "c.jpg", "inspection", BACK)
    good = dict(
        kind="return",
        reference="ok.jpg",
        taken_at="2026-02-04T11:00:00+02:00",
        rental_id=returned,
        note="kept",
        extra="ignored",
    )
    # (overrides, readable); {} is the good marker itself.
    variants = [
        ({}, True),  # offset normalised, extra field ignored
        ({"reference": "other.jpg", "note": None}, False),
        ({"reference": " padded.jpg "}, True),  # kept verbatim
        ({"reference": "   "}, False),
        ({"taken_at": "not a time"}, False),
        ({"taken_at": "2026-02-04T09:00:00"}, False),  # naive text
        ({"rental_id": None}, False),  # return must name its rental
        ({"rental_id": True}, False),
        ({"rental_id": 1.5}, False),
        ({"rental_id": 0}, False),
        ({"kind": "inspection", "rental_id": None}, True),
        ({"taken_at": "2026-02-04T09:00:00.500Z"}, False),  # fractional
        ({"rental_id": 10**30}, False),  # beyond SQLite id range
    ]
    raw = ["not json", "[1, 2]", '"text"', "null"]
    with store.transaction():
        for overrides, _readable in variants:
            marker(store, 1, {**good, **overrides})
        # A missing note defaults to blank and stays readable.
        marker(store, 1, {k: v for k, v in good.items() if k != "note"})
        for detail in raw:
            marker(store, 1, detail)
        # Wrong entity, wrong action and a vanished asset are invisible,
        # not unreadable.
        store.audit("sam", photos.REGISTERED_ACTION, "rental", 1, json.dumps(good))
        store.audit("sam", "asset_photo.other", "asset", 1, json.dumps(good))
        marker(store, 9999, good)
    listed = photos.list_photos(store, " GEN-1 ")
    # Oldest first is audit order; registered photos lead the markers.
    expected = [True] * 3 + [readable for _o, readable in variants]
    expected += [True] + [False] * len(raw)
    assert [p["readable"] for p in listed] == expected
    assert [p["id"] for p in listed] == sorted(p["id"] for p in listed)
    assert [p["reference"] for p in listed[:3]] == ["a.jpg", "b.jpg", "c.jpg"]
    assert listed[3]["taken_at"] == BACK_S and listed[3]["note"] == "kept"
    assert listed[5]["reference"] == " padded.jpg "
    assert listed[3 + len(variants)]["note"] == ""
    for photo in listed:
        if not photo["readable"]:
            assert tuple(photo[f] for f in FIELDS[1:5]) == (None,) * 4
            assert photo["note"] is None and photo["asset_code"] == "GEN-1"
    # Filters compose; unreadable markers match no kind or rental.
    refs = lambda rows: [p["reference"] for p in rows]  # noqa: E731
    assert refs(photos.list_photos(store, kind="inspection")) == ["b.jpg", "c.jpg", "ok.jpg"]
    assert refs(photos.list_photos(store, rental_id=returned))[:2] == ["a.jpg", "b.jpg"]
    # Listing precedence: kind, then asset, then rental shape, then rental.
    cases = [
        ({"kind": "delivery", "asset_code": "NOPE-1"}, "bad_choice"),
        ({"asset_code": "NOPE-1", "rental_id": 999}, "asset_not_found"),
        ({"asset_code": "bad code!"}, "bad_code"),
        ({"rental_id": True}, "bad_int"),
        ({"rental_id": 2**63}, "bad_int"),
        ({"rental_id": 2**63 - 1}, "rental_not_found"),
    ]
    for kwargs, code in cases:
        with raises(code):
            photos.list_photos(store, **kwargs)
    report = photos.missing_pairs(store, returned)
    assert report["unreadable_records"] == expected.count(False)
    line = report["rentals"][0]["lines"][0]
    # Readable returns satisfy the side; corrupt ones completed nothing.
    assert (line["checkout_photos"], line["return_photos"], line["missing"]) == (1, 3, [])
    # The padded hand-written reference blocks its stripped twin.
    with raises("duplicate_photo"):
        reg(store, "GEN-1", "padded.jpg", "return", BACK, rental_id=returned)


def test_validation_precedence_and_boundaries(store: Store) -> None:
    seed_fleet(store)
    returned = rent(store, 1, [1])
    base = dict(
        actor="sam",
        asset_code="GEN-1",
        reference="x.jpg",
        kind="checkout",
        at=OUT,
        rental_id=returned,
    )
    # Stacked faults pin the order: actor, kind, reference, note, at, rental, asset, link.
    stacked = [
        ({"actor": " ", "kind": "delivery"}, "blank"),
        ({"actor": "a" * 121, "kind": "delivery"}, "too_long"),
        ({"kind": "delivery", "reference": " "}, "bad_choice"),
        ({"kind": 10**5000}, "bad_choice"),
        ({"reference": "x" * 501, "note": "y" * 501}, "too_long"),
        ({"note": 7, "at": "junk"}, "bad_text"),
        ({"note": None}, "bad_text"),
        ({"kind": "k" * 5000}, "bad_choice"),
        ({"at": "junk", "rental_id": None}, "bad_time"),
        ({"asset_code": "NOPE-1", "rental_id": None}, "rental_required"),
        ({"asset_code": "NOPE-1", "rental_id": "1"}, "bad_int"),
        ({"asset_code": "NOPE-1", "rental_id": 999}, "asset_not_found"),
        ({"asset_code": "GEN-2", "rental_id": 999}, "rental_not_found"),
        ({"asset_code": "GEN-2", "at": BACK + timedelta(seconds=1)}, "asset_not_on_rental"),
    ]
    before = audit_count(store)
    for overrides, code in stacked:
        with raises(code) as caught:
            photos.register_photo(store, **{**base, **overrides})
        assert len(str(caught.value)) < 300  # absurd values never rendered
    bad_times = [
        datetime(2026, 2, 2, 9, 0),
        datetime(2026, 2, 2, 9, 0, tzinfo=OffsetlessTz()),
        datetime(2026, 2, 2, 9, 0, tzinfo=BrokenTz()),
        datetime(2026, 2, 2, 9, 0, tzinfo=WideTz()),
        datetime(2026, 2, 2, 9, 0, 0, 1, tzinfo=UTC),
        "2026-02-02T09:00:00.500Z",
        "2026-02-02T09:00:00",
        datetime(9999, 12, 31, 23, 0, tzinfo=timezone(timedelta(hours=-2))),
    ]
    for at in bad_times:
        with raises("bad_time"):
            photos.register_photo(store, **{**base, "at": at})
    for rental_id in (0, -1, True, 1.5, "1", 2**63, 10**5000):
        with raises("bad_int") as caught:
            photos.register_photo(store, **{**base, "rental_id": rental_id})
        assert len(str(caught.value)) < 300
    assert audit_count(store) == before
    # Boundaries admitted: actor 120, reference/note 500 stripped, offset to UTC.
    photo = photos.register_photo(
        store,
        **{
            **base,
            "actor": "a" * 120,
            "asset_code": " GEN-1 ",
            "reference": "  " + "r" * 500 + "  ",
            "at": "2026-02-02T11:00:00+02:00",
            "note": " " + "n" * 500 + " ",
        },
    )
    assert photo["reference"] == "r" * 500 and photo["note"] == "n" * 500
    assert photo["taken_at"] == OUT_S and photo["registered_by"] == "a" * 120


def test_timing_link_and_duplicate_law(store: Store) -> None:
    seed_fleet(store)
    returned = rent(store, 1, [1, 3])
    other = rent(store, 2, [2])
    out = rent(store, 1, [4], status="out", returned_at=None)
    # Boundaries: both kinds at the return instant; early preparation.
    reg(store, "GEN-1", "edge-out.jpg", "checkout", BACK, rental_id=returned)
    reg(store, "GEN-1", "edge-back.jpg", "return", BACK, rental_id=returned)
    reg(store, "DRILL-1", "prep.jpg", "checkout", OUT - timedelta(days=30), rental_id=returned)
    # Still-out checkout and inspection photos have no timing rule.
    reg(store, "SAW-1", "future.jpg", "checkout", BACK + timedelta(days=30), rental_id=out)
    reg(store, "GEN-1", "insp2.jpg", "inspection", BACK + timedelta(days=90), rental_id=returned)
    reg(store, "GEN-1", "insp-early.jpg", "inspection", OUT - timedelta(days=90))
    before = audit_count(store)
    # (asset, reference, kind, at, rental, code)
    refusals = [
        ("GEN-1", "late.jpg", "checkout", BACK + timedelta(seconds=1), returned, "bad_time"),
        ("GEN-1", "early.jpg", "return", BACK - timedelta(seconds=1), returned, "bad_time"),
        ("SAW-1", "back.jpg", "return", BACK, out, "rental_not_returned"),
        # Linked inspection still requires the asset to be on the rental.
        ("GEN-2", "insp.jpg", "inspection", OUT, returned, "asset_not_on_rental"),
        # Timing is judged before the duplicate check.
        ("GEN-1", "edge-back.jpg", "return", BACK - timedelta(seconds=1), returned, "bad_time"),
        # Padded reference is the same reference after stripping.
        ("GEN-1", " edge-out.jpg ", "checkout", OUT, returned, "duplicate_photo"),
    ]
    for asset, reference, kind, at, rental_id, code in refusals:
        with raises(code):
            reg(store, asset, reference, kind, at, rental_id=rental_id)
    assert audit_count(store) == before
    # Same reference is distinct per asset, kind and rental; case counts.
    reg(store, "DRILL-1", "edge-out.jpg", "checkout", rental_id=returned)
    reg(store, "GEN-1", "edge-out.jpg", "inspection", rental_id=returned)
    reg(store, "GEN-2", "edge-out.jpg", "checkout", rental_id=other)
    reg(store, "GEN-1", "EDGE-OUT.jpg", "checkout", rental_id=returned)
    # Retired and lost assets may still be photographed.
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET status = 'retired' WHERE code = 'GEN-2'")
        conn.execute("UPDATE assets SET status = 'lost' WHERE code = 'SAW-1'")
    assert reg(store, "GEN-2", "disposal.jpg", "inspection", BACK)["asset_status"] == "retired"
    assert reg(store, "SAW-1", "last.jpg", "inspection", BACK)["asset_status"] == "lost"


def test_current_register_and_cli_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    with Store.open(tmp_path / "kitward.db") as store:
        seed_fleet(store)
        returned = rent(store, 1, [1])
        reg(store, "GEN-1", "a.jpg", "checkout", rental_id=returned)
        # Rename, re-home, re-categorise and retire: listings and the
        # pair report follow the current register at once.
        with store.transaction() as conn:
            conn.execute(
                "INSERT INTO categories(code, name, created_at) VALUES "
                "('LIFT', 'Lifting', '2026-01-01T00:00:00Z')"
            )
            conn.execute(
                "UPDATE assets SET name = 'Generator X', depot_id = 2, "
                "category_id = (SELECT id FROM categories WHERE code = 'LIFT'), "
                "status = 'retired' WHERE code = 'GEN-1'"
            )
        photo = photos.list_photos(store, "GEN-1")[0]
        keys = ("asset_name", "depot_code", "category_code", "asset_status")
        assert tuple(photo[k] for k in keys) == ("Generator X", "SOUTH", "LIFT", "retired")
        line = photos.missing_pairs(store, returned)["rentals"][0]["lines"][0]
        assert line["depot_code"] == "SOUTH" and line["missing"] == ["return"]
    status, document = run_cli_json(db, capsys, "photo", "missing")
    assert status == 1 and document["missing_return"] == 1  # gap is negative
    back_args = (
        "register",
        "GEN-1",
        "--kind",
        "return",
        "--reference",
        "back.jpg",
        "--rental",
        str(returned),
        "--at",
        BACK_S,
    )
    status, document = run_cli_json(db, capsys, "photo", *back_args, "--note", " ok ")
    assert status == 0 and document["kind"] == "return" and document["note"] == "ok"
    status, document = run_cli_json(db, capsys, "photo", "missing", "--rental", str(returned))
    assert status == 0 and document["complete_rentals"] == 1
    status, document = run_cli_json(db, capsys, "photo", "list", "GEN-1", "--kind", "return")
    assert status == 0 and [p["reference"] for p in document] == ["back.jpg"]
    cases = [
        (back_args, 1, "duplicate_photo"),
        (("register", "GEN-1", "--kind", "checkout", "--reference", "x.jpg"), 2, "rental_required"),
        (("list", "NOPE-1"), 1, "asset_not_found"),
        (("missing", "--rental", "0"), 2, "bad_int"),
    ]
    for args, expected_status, code in cases:
        status, document = run_cli_json(db, capsys, "photo", *args)
        assert (status, document["error"]) == (expected_status, code), args
