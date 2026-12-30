"""Property laws for condition-photo gaps the sibling suites leave open.

An existing property suite covers the registration walk, pair report,
corrupt markers, precedence, timing and CLI broadly; this suite targets
its gaps: hand markers interleaved with registrations, whole-dict shape,
status/returned-at disagreement, marker shapes beyond the API limits,
recode following, and bounded refusals.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import audit_count, insert_reservation, raises_code, run_cli_json, seed_fleet
from kitward import asset_photos as photos
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
OUT = datetime(2026, 2, 2, 9, 0, tzinfo=UTC)
BACK = datetime(2026, 2, 4, 9, 0, tzinfo=UTC)
OUT_S, BACK_S = "2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z"
ASSETS = {1: "GEN-1", 2: "GEN-2", 3: "DRILL-1", 4: "SAW-1"}
ERRORS = dict.fromkeys(["rental_not_found", "asset_not_found"], NotFoundError)
ERRORS.update(rental_not_returned=StateError, duplicate_photo=ConflictError)


def raises(code):
    return raises_code(ERRORS.get(code, ValidationError), code)


def rent(store, customer_id, asset_ids, status="returned", returned_at=BACK_S):
    reservation_id = insert_reservation(
        store, customer_id, [(asset_id, 10_000) for asset_id in asset_ids],
        starts_at=OUT_S, ends_at=BACK_S, quoted_cents=20_000)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (reservation_id, OUT_S, BACK_S, returned_at, status, OUT_S))
    return int(cursor.lastrowid or 0)


def reg(store, asset, reference, kind, at=OUT, **kwargs):
    return photos.register_photo(store, "sam", asset, reference, kind, at, **kwargs)


def marker(store, asset_id, detail):
    store.audit("sam", photos.REGISTERED_ACTION, "asset", asset_id,
                detail if isinstance(detail, str) else json.dumps(detail))


def proj(rows):
    return [(p["asset_code"], p["kind"], p["reference"], p["taken_at"],
             p["rental_id"], p["readable"]) for p in rows]


def test_seeded_walk_with_hand_markers(store: Store) -> None:
    seed_fleet(store)
    rentals = {rent(store, 1, [1, 3]): ([1, 3], "returned"),
               rent(store, 2, [2], status="out", returned_at=None): ([2], "out")}
    rng = random.Random(20260204)
    model, seen, counts = [], set(), {}
    base = audit_count(store)
    for step in range(200):
        asset_id = rng.choice(sorted(ASSETS))
        kind = rng.choice(photos.PHOTO_KINDS)
        rental_id = rng.choice([None, *rentals])
        reference = f"w/{rng.randrange(8)}.jpg"
        taken = BACK + timedelta(seconds=rng.choice([-3600, 0, 3600]))
        if step % 17 == 16:
            # Hand markers join the same register: readable ones count
            # toward pairs and duplicates, unreadable ones satisfy
            # nothing but are counted.
            readable = step % 34 == 16
            detail = {"kind": "checkout", "reference": f"hand-{step}.jpg",
                      "taken_at": OUT_S, "rental_id": next(iter(rentals)), "note": ""}
            if not readable:
                detail["kind"] = "delivery"
            with store.transaction():
                marker(store, 1, detail)
            model.append(("GEN-1", "checkout" if readable else None,
                          f"hand-{step}.jpg" if readable else None,
                          OUT_S if readable else None,
                          next(iter(rentals)) if readable else None, readable))
            if readable:
                seen.add(("GEN-1", "checkout", f"hand-{step}.jpg", next(iter(rentals))))
            counts["hand"] = counts.get("hand", 0) + 1
            continue
        on_rental = rental_id in rentals and asset_id in rentals[rental_id][0]
        returned = rental_id in rentals and rentals[rental_id][1] == "returned"
        if kind in ("checkout", "return") and rental_id is None:
            expected = "rental_required"
        elif rental_id is not None and not on_rental:
            expected = "asset_not_on_rental"
        elif kind == "return" and not returned:
            expected = "rental_not_returned"
        elif (kind == "return" and taken < BACK) or (
                kind == "checkout" and returned and taken > BACK):
            expected = "bad_time"
        elif (ASSETS[asset_id], kind, reference, rental_id) in seen:
            expected = "duplicate_photo"
        else:
            expected = None
        counts[expected or "ok"] = counts.get(expected or "ok", 0) + 1
        if expected is None:
            reg(store, ASSETS[asset_id], reference, kind, taken, rental_id=rental_id)
            model.append((ASSETS[asset_id], kind, reference,
                          f"{taken:%Y-%m-%dT%H:%M:%SZ}", rental_id, True))
            seen.add((ASSETS[asset_id], kind, reference, rental_id))
        else:
            with raises(expected):
                reg(store, ASSETS[asset_id], reference, kind, taken, rental_id=rental_id)
        assert audit_count(store) == base + len(model)
        if step % 25 == 24:
            assert proj(photos.list_photos(store)) == model
            for kind_filter in photos.PHOTO_KINDS:
                want = [m for m in model if m[1] == kind_filter]
                assert proj(photos.list_photos(store, kind=kind_filter)) == want
            for rid in rentals:
                want = [m for m in model if m[4] == rid]
                assert proj(photos.list_photos(store, rental_id=rid)) == want
            report = photos.missing_pairs(store)
            assert report["unreadable_records"] == sum(1 for m in model if not m[5])
            pair_counts = {}
            for code, k, _r, _t, rid, ok in model:
                if ok and rid is not None and k in ("checkout", "return"):
                    pair_counts[(rid, code, k)] = pair_counts.get((rid, code, k), 0) + 1
            for entry in report["rentals"]:
                for line in entry["lines"]:
                    key = (entry["rental_id"], line["asset_code"])
                    assert line["checkout_photos"] == pair_counts.get((*key, "checkout"), 0)
                    assert line["return_photos"] == pair_counts.get((*key, "return"), 0)
    assert counts["ok"] >= 30 and counts["hand"] >= 10
    assert counts.get("duplicate_photo", 0) >= 3


def test_whole_dict_marker_and_default_instant(store: Store) -> None:
    seed_fleet(store)
    returned = rent(store, 1, [1])
    before = audit_count(store)
    photo = photos.register_photo(
        store, " sam ", "GEN-1", " =formula/ünïcode\nline.jpg ", "checkout",
        "2026-02-02T11:00:00+02:00", rental_id=returned, note=" scratch\nnoted ")
    assert audit_count(store) == before + 1
    expected = {"asset_code": "GEN-1", "asset_name": "Generator 5kW",
                "asset_status": "available", "category_code": "POWER",
                "depot_code": "NORTH", "kind": "checkout",
                "reference": "=formula/ünïcode\nline.jpg", "taken_at": OUT_S,
                "rental_id": returned, "note": "scratch\nnoted",
                "registered_by": "sam", "readable": True}
    assert {k: photo[k] for k in expected} == expected
    assert set(photo) == {*expected, "id", "registered_at"}
    assert isinstance(photo["id"], int) and photo["id"] > 0
    # The audit row is the marker: sorted-key JSON detail, exact fields.
    row = store.fetch_one("SELECT * FROM audit_log WHERE id = ?", (photo["id"],))
    assert row is not None
    assert (row["actor"], row["action"], row["entity"], row["entity_id"]) == (
        "sam", photos.REGISTERED_ACTION, "asset", 1)
    assert row["created_at"] == photo["registered_at"]
    assert row["detail"] == json.dumps(
        {"kind": "checkout", "note": "scratch\nnoted", "reference": expected["reference"],
         "rental_id": returned, "taken_at": OUT_S}, sort_keys=True)
    # Combined filters intersect; a filter that matches nothing is [].
    assert photos.list_photos(store, "GEN-1", kind="checkout",
                              rental_id=returned) == [photo]
    assert photos.list_photos(store, "GEN-1", kind="return", rental_id=returned) == []
    assert photos.list_photos(store, "GEN-2", kind="checkout") == []
    # No taken-at instant means now, whole seconds, registered then too.
    lo = datetime.now(UTC).replace(microsecond=0)
    now_photo = photos.register_photo(store, "sam", "GEN-2", "now.jpg", "inspection")
    hi = datetime.now(UTC).replace(microsecond=0)
    for field in ("taken_at", "registered_at"):
        stamp = datetime.strptime(now_photo[field], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        assert lo <= stamp <= hi, field
    assert now_photo["rental_id"] is None and now_photo["note"] == ""


def test_status_and_returned_at_disagreement(store: Store) -> None:
    seed_fleet(store)
    # Status and the return stamp can disagree only by direct write;
    # each rule must say which one it judges.
    combos = {}
    for asset_id, (status, returned_at) in enumerate(
            [("out", None), ("out", BACK_S), ("returned", BACK_S), ("returned", None)], 1):
        combos[(status, returned_at)] = rent(store, 1, [asset_id], status=status,
                                             returned_at=returned_at)
    out_open = combos[("out", None)]
    out_stamped = combos[("out", BACK_S)]
    back = combos[("returned", BACK_S)]
    back_unstamped = combos[("returned", None)]
    # Checkout timing judges the stamp: after it is refused even while
    # the rental still reads out; with no stamp any instant is allowed.
    reg(store, "GEN-2", "a.jpg", "checkout", BACK, rental_id=out_stamped)
    with raises("bad_time"):
        reg(store, "GEN-2", "b.jpg", "checkout", BACK + timedelta(seconds=1),
            rental_id=out_stamped)
    reg(store, "SAW-1", "c.jpg", "checkout", BACK + timedelta(days=9),
        rental_id=back_unstamped)
    # Return photos judge status first, then the stamp: out-with-stamp
    # and returned-without-stamp both refuse as not returned.
    for asset, rid in (("GEN-1", out_open), ("GEN-2", out_stamped), ("SAW-1", back_unstamped)):
        with raises("rental_not_returned"):
            reg(store, asset, "back.jpg", "return", BACK, rental_id=rid)
    reg(store, "DRILL-1", "back.jpg", "return", BACK, rental_id=back)
    # The pair report judges status alone: pending follows status, and
    # a returned-but-unstamped line is missing its return photo.
    report = photos.missing_pairs(store)
    by_id = {e["rental_id"]: e for e in report["rentals"]}
    assert by_id[out_stamped]["lines"][0]["return_pending"] is True
    assert by_id[out_stamped]["lines"][0]["missing"] == []
    assert by_id[out_stamped]["complete"] is True
    assert by_id[back_unstamped]["lines"][0]["return_pending"] is False
    assert by_id[back_unstamped]["lines"][0]["missing"] == ["return"]
    assert by_id[out_open]["lines"][0]["missing"] == ["checkout"]
    # Missing checkouts: the open rental and the returned one (return only).
    assert report["missing_return"] == 1 and report["missing_checkout"] == 2


def test_marker_shapes_beyond_api_limits(store: Store) -> None:
    seed_fleet(store)
    returned = rent(store, 1, [1])
    good = {"kind": "return", "reference": "ok.jpg", "taken_at": BACK_S,
            "rental_id": returned, "note": ""}
    variants = [
        ({}, True),
        ({"kind": "RETURN"}, False),               # vocabulary is exact
        ({"kind": 7}, False),
        ({"reference": 7}, False),
        ({"reference": "x" * 5000}, True),         # beyond the API cap, verbatim
        ({"note": "n" * 5000}, True),
        ({"reference": "a\nb.jpg"}, True),
        ({"taken_at": 7}, False),
        ({"taken_at": "2026-02-04"}, False),       # a date is not an instant
        ({"taken_at": " 2026-02-04T09:00:00Z "}, True),  # parser strips
        ({"rental_id": str(returned)}, False),
        ({"rental_id": -1}, False),
        # Timing is not re-judged on read: a return photo taken before
        # the return, and a checkout after it, still satisfy the pair.
        ({"taken_at": OUT_S}, True),
        ({"kind": "checkout", "taken_at": "2026-03-01T09:00:00Z"}, True),
        # A ghost rental id reads fine; it just satisfies no line.
        ({"kind": "inspection", "rental_id": 9999}, True),
    ]
    missing = [{k: v for k, v in good.items() if k != field}
               for field in ("kind", "reference", "taken_at")]
    with store.transaction():
        for overrides, _ok in variants:
            marker(store, 1, {**good, **overrides})
        for detail in missing:
            marker(store, 1, detail)
        # Duplicate JSON keys keep the last value.
        marker(store, 1, '{"kind": "inspection", "kind": "return", '
                         f'"reference": "dup.jpg", "taken_at": "{BACK_S}", '
                         f'"rental_id": {returned}, "note": ""}}')
    listed = photos.list_photos(store, "GEN-1")
    expected = [ok for _o, ok in variants] + [False] * len(missing) + [True]
    assert [p["readable"] for p in listed] == expected
    assert listed[4]["reference"] == "x" * 5000 and listed[5]["note"] == "n" * 5000
    assert listed[-1]["kind"] == "return" and listed[-1]["reference"] == "dup.jpg"
    report = photos.missing_pairs(store, returned)
    assert report["unreadable_records"] == expected.count(False)
    line = report["rentals"][0]["lines"][0]
    readable_returns = sum(1 for o, ok in variants if ok and o.get("kind", "return") == "return")
    assert line["return_photos"] == readable_returns + 1  # + duplicate-key marker
    assert line["checkout_photos"] == 1 and line["missing"] == []
    # The ghost-rental inspection is listed unfiltered, but filtering
    # by that rental refuses: unknown is an error, not an empty list.
    assert any(p["rental_id"] == 9999 for p in listed)
    with raises("rental_not_found"):
        photos.list_photos(store, rental_id=9999)
    # An unreadable marker blocks no duplicate; the readable twin does.
    with store.transaction():
        marker(store, 1, {**good, "kind": "delivery", "reference": "free.jpg"})
    reg(store, "GEN-1", "free.jpg", "return", BACK, rental_id=returned)
    with raises("duplicate_photo"):
        reg(store, "GEN-1", "ok.jpg", "return", BACK, rental_id=returned)


def test_recode_and_current_register_follow(store: Store) -> None:
    seed_fleet(store)
    returned = rent(store, 1, [1, 3])
    reg(store, "GEN-1", "a.jpg", "checkout", rental_id=returned)
    reg(store, "GEN-1", "b.jpg", "return", BACK, rental_id=returned)
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET code = 'GEN-9', name = 'Generator Nine' "
                     "WHERE code = 'GEN-1'")
        conn.execute("UPDATE customers SET code = 'CUST-9' WHERE code = 'CUST-1'")
        conn.execute("UPDATE depots SET code = 'NORTH-9' WHERE code = 'NORTH'")
    # Photos hang off the asset id: the recode carries them, the old
    # code is gone, and the pair still counts under the new code.
    listed = photos.list_photos(store, "GEN-9")
    assert [p["reference"] for p in listed] == ["a.jpg", "b.jpg"]
    assert {p["asset_name"] for p in listed} == {"Generator Nine"}
    assert {p["depot_code"] for p in listed} == {"NORTH-9"}
    with raises("asset_not_found"):
        photos.list_photos(store, "GEN-1")
    report = photos.missing_pairs(store, returned)
    assert report["rentals"][0]["customer_code"] == "CUST-9"
    lines = {line["asset_code"]: line for line in report["rentals"][0]["lines"]}
    assert lines["GEN-9"]["missing"] == [] and lines["GEN-9"]["depot_code"] == "NORTH-9"
    assert lines["DRILL-1"]["missing"] == ["checkout", "return"]
    # Duplicate scope follows the recode too.
    with raises("duplicate_photo"):
        reg(store, "GEN-9", "a.jpg", "checkout", rental_id=returned)
    reg(store, "GEN-9", "c.jpg", "inspection", BACK)


def test_validation_gaps_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    with Store.open(tmp_path / "kitward.db") as store:
        seed_fleet(store)
        returned = rent(store, 1, [1])
        base = dict(actor="sam", asset_code="GEN-1", reference="x.jpg",
                    kind="checkout", at=OUT, rental_id=returned)
        cases = [
            ({"actor": 7}, "blank"),
            ({"actor": None}, "blank"),
            ({"kind": " checkout"}, "bad_choice"),   # kind is not stripped
            ({"kind": ["checkout"]}, "bad_choice"),
            ({"reference": 7}, "blank"),
            ({"reference": None}, "blank"),
            ({"at": 7}, "bad_time"),
            ({"at": 10**5000}, "bad_time"),
            ({"at": "x" * 5000}, "bad_time"),
            ({"asset_code": "x" * 5000}, "too_long"),
            ({"asset_code": "bad code!"}, "bad_code"),
            ({"asset_code": 7}, "blank"),
        ]
        before = audit_count(store)
        for overrides, code in cases:
            with raises(code) as caught:
                photos.register_photo(store, **{**base, **overrides})
            assert len(str(caught.value)) < 300, overrides
        assert audit_count(store) == before
        reg(store, "GEN-1", "a.jpg", "checkout", rental_id=returned)
    # CLI gaps: inspection needs no rental, list filters by rental,
    # unknown rental is a negative answer on both readers.
    status, doc = run_cli_json(db, capsys, "photo", "register", "GEN-1",
                               "--kind", "inspection", "--reference", "insp.jpg",
                               "--at", BACK_S)
    assert status == 0 and doc["rental_id"] is None and doc["kind"] == "inspection"
    status, doc = run_cli_json(db, capsys, "photo", "list", "--rental", str(returned))
    assert status == 0 and [p["reference"] for p in doc] == ["a.jpg"]
    status, doc = run_cli_json(db, capsys, "photo", "list", "--rental", "9999")
    assert (status, doc["error"]) == (1, "rental_not_found")
    status, doc = run_cli_json(db, capsys, "photo", "missing", "--rental", "9999")
    assert (status, doc["error"]) == (1, "rental_not_found")
    status, doc = run_cli_json(db, capsys, "photo", "list", "GEN-1", "--kind", "return")
    assert status == 0 and doc == []
# fmt: on
