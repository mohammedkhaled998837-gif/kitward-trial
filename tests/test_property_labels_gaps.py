"""Property laws for label gaps the sibling suites leave open.

An existing property suite covers label geometry, sheet pagination,
validation precedence, kit and handover fragments, current-register
reflection, CLI documents and several corrupt values broadly; this
suite targets its gaps: exact whole-document models over empty,
zero, huge and unicode register values, sheet selection shapes and
inactive depots, the checklist alignment threshold, empty and garbage
returned stamps, corrupt fields the sibling matrix misses, and CLI
argument shapes.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import random
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    CREATED,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    raises_code,
    run_cli,
    seed_fleet,
)
from kitward import labels
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

OUT, DUE = "2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z"
DEPOTS = {"NORTH": "North depot", "SOUTH": "South", "EAST": ""}
CATEGORIES = {"POWER": "Power tools", "TOOL": "Hand tools", "EMPTY": ""}
# code, name, depot, category, rate, deposit, status, meter, serial
ASSETS: list[tuple[str, str, str, str, int, int, str, int, str]] = [
    ("GEN-1", "Generator", "NORTH", "POWER", 10000, 50000, "available", 12, "SN-1"),
    ("gen-1", "", "SOUTH", "TOOL", 1, 0, "maintenance", 0, "  "),
    ("ZERO-1", "Free unit", "NORTH", "TOOL", 0, 1, "available", 0, ""),
    ("BIG-1", "x" * 90, "SOUTH", "POWER", 10**14, 10**14 - 1, "retired", 10**12, "S" * 70),
    ("UNI-1", "Cafe\u0301\u00a0drill \u5317\u4eac \U0001f527", "EAST", "EMPTY", 250, 5,
     "lost", 3, "u-1"),
    ("A.1", "Dot", "NORTH", "TOOL", 100, 200, "available", 1, ""),
    ("A-1", "Dash", "NORTH", "TOOL", 100, 200, "available", 1, ""),
    ("A_1", "Under", "NORTH", "TOOL", 100, 200, "available", 1, ""),
    ("A1", "Plain", "NORTH", "TOOL", 100, 200, "available", 1, ""),
    ("L" * 26, "Threshold aligned", "NORTH", "TOOL", 100, 200, "available", 1, ""),
    ("M" * 27, "Threshold wrapped", "NORTH", "TOOL", 100, 200, "available", 1, ""),
]
BY_CODE = {row[0]: row for row in ASSETS}


def bad(value: object) -> Any:
    return value


def cleaned(text: str) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    return f"{sign}{whole}.{part:02d}"


def wrap(text: str, width: int, indent: str = "") -> list[str]:
    return textwrap.wrap(text, width=width, initial_indent=indent, subsequent_indent=indent,
                         break_long_words=True, break_on_hyphens=False) or [indent.rstrip()]


def field(label: str, value: str, width: int) -> list[str]:
    prefix = f"{label:<10}"
    return textwrap.wrap(value, width=width, initial_indent=prefix,
                         subsequent_indent=" " * 10, break_long_words=True,
                         break_on_hyphens=False) or [prefix.rstrip()]


def label_model(row: tuple[str, str, str, str, int, int, str, int, str], width: int) -> str:
    code, name, depot, category, rate, deposit, status, meter, serial = row
    inner, border = width - 4, "+" + "-" * (width - 2) + "+"
    spaced = " ".join(code)
    headline = spaced if len(spaced) <= inner else code
    lines = [border] + [f"| {chunk.center(inner)} |" for chunk in wrap(headline, inner)]
    lines.append(border)
    body = wrap(cleaned(name), inner)
    body += field("Category:", f"{category} ({cleaned(CATEGORIES[category])})", inner)
    body += field("Depot:", f"{depot} ({cleaned(DEPOTS[depot])})", inner)
    body += field("Rate:", f"{money(rate)}/day", inner)
    body += field("Deposit:", money(deposit), inner)
    body += field("Status:", status, inner)
    body += field("Meter:", f"{meter}h", inner)
    if cleaned(serial):
        body += field("Serial:", cleaned(serial), inner)
    lines += [f"| {line:<{inner}} |" for line in body] + [border]
    return "\n".join(lines) + "\n"


def signature(label: str, when: str, width: int) -> list[str]:
    if width >= 64:
        return [f"{label} {'_' * (width - len(label) - len(when) - 18)}  {when} {'_' * 14}"]
    return [f"{label} {'_' * (width - len(label) - 1)}", f"  {when} {'_' * 14}"]


def checklist(code: str, code_width: int, detail: str, width: int) -> list[str]:
    prefix = f"[ ] {code:<{code_width}}  "
    if len(prefix) + 16 > width:
        head = textwrap.wrap(code, width=width, initial_indent="[ ] ",
                             subsequent_indent="    ", break_long_words=True,
                             break_on_hyphens=False)
        return head + wrap(detail, width, "    ")
    return textwrap.wrap(detail, width=width, initial_indent=prefix,
                         subsequent_indent=" " * len(prefix), break_long_words=True,
                         break_on_hyphens=False)


def seed(store: Store) -> dict[str, int]:
    depot_ids = {c: insert_depot(store, c, name=n or None, active=0 if c == "EAST" else 1)
                 for c, n in DEPOTS.items()}
    cat_ids = {c: insert_category(store, c, name=n or None) for c, n in CATEGORIES.items()}
    ids: dict[str, int] = {}
    for code, name, depot, category, rate, deposit, status, meter, serial in ASSETS:
        ids[code] = insert_asset(store, code, depot_ids[depot], cat_ids[category],
                                 name=name or None, daily_rate_cents=rate,
                                 deposit_cents=deposit, status=status, meter_hours=meter)
        store.connection.execute("UPDATE assets SET name=?, serial=? WHERE code=?",
                                 (name, serial, code))
    store.connection.execute("UPDATE depots SET name='' WHERE code='EAST'")
    store.connection.execute("UPDATE categories SET name='' WHERE code='EMPTY'")
    return ids


def seed_kit(store: Store, kit_id: int, code: str, name: str, asset_ids: list[int]) -> None:
    conn = store.connection
    conn.execute("INSERT INTO kits(id,code,name,created_at) VALUES (?,?,?,?)",
                 (kit_id, code, name, CREATED))
    conn.executemany("INSERT INTO kit_items(kit_id,asset_id) VALUES (?,?)",
                     [(kit_id, aid) for aid in asset_ids])


def kit_model(code: str, name: str, members: list[str], width: int) -> str:
    rows = [BY_CODE[c] for c in sorted(members)]
    lines = ["PACKING LIST", "=" * 12]
    lines += wrap(f"Kit: {code} - {cleaned(name)}", width)
    lines += [f"Components: {len(rows)}", ""]
    if rows:
        code_width = max(len(r[0]) for r in rows)
        for r in rows:
            detail = f"{cleaned(r[1])}  ({r[2]}, {r[6]})"
            lines += checklist(r[0], code_width, detail, width)
    else:
        lines.append("  (no components)")
    lines.append("")
    lines += field("Rate:", f"{money(sum(r[4] for r in rows))}/day combined", width)
    lines += field("Deposit:", f"{money(sum(r[5] for r in rows))} combined", width)
    lines.append("")
    lines += signature("Packed by:", "Date:", width)
    lines += signature("Checked by:", "Date:", width)
    return "\n".join(lines) + "\n"


def test_exact_label_model_over_edge_values(store: Store) -> None:
    seed(store)
    rng = random.Random(20261227)
    counts = {"zero_edge": 0, "huge": 0, "empty_name": 0, "unicode": 0, "serial": 0}
    for row in ASSETS:
        for width in (30, 31, 42, 63, 64, 120, rng.randint(30, 120)):
            assert labels.asset_label(store, row[0], width=width) == label_model(row, width)
        counts["zero_edge"] += row[4] <= 1 or row[5] <= 1 or row[7] == 0
        counts["huge"] += row[4] >= 10**12
        counts["empty_name"] += row[1] == ""
        counts["unicode"] += any(ord(c) > 127 for c in row[1])
        counts["serial"] += bool(cleaned(row[8]))
    assert all(count > 0 for count in counts.values()), counts
    empty = labels.asset_label(store, "gen-1", width=42).splitlines()
    assert empty[3] == "|" + " " * 40 + "|"  # empty name is one blank body line
    assert "Category: EMPTY ()" in labels.asset_label(store, "UNI-1", width=120)
    assert "Depot:    EAST ()" in labels.asset_label(store, "UNI-1", width=120)
    assert "Rate:     0.01/day" in labels.asset_label(store, "gen-1", width=120)
    assert "Deposit:  0.00" in labels.asset_label(store, "gen-1", width=120)
    assert "Meter:    0h" in labels.asset_label(store, "gen-1", width=120)


def test_sheet_selection_shapes_and_inactive_depot(store: Store) -> None:
    with raises_code(ValidationError, "empty_selection"):
        labels.label_sheet(store)  # no assets at all
    with raises_code(NotFoundError, "depot_not_found"):
        labels.label_sheet(store, depot_code="NORTH")  # depot judged before emptiness
    seed(store)
    codes = [row[0] for row in ASSETS]
    sheet = labels.label_sheet(store, labels_per_page=100)
    assert sheet.count("\f") == 0 and sheet.startswith("Page 1 of 1\n\n")
    ordered = [label_model(BY_CODE[c], 42).rstrip("\n") for c in sorted(codes)]
    assert sheet == "Page 1 of 1\n\n" + "\n\n".join(ordered) + "\n"  # binary code order
    four = ["GEN-1", "gen-1", "A.1", "A-1"]  # case-distinct codes coexist
    for per_page, pages in ((1, 4), (2, 2), (4, 1), (5, 1), (100, 1)):
        got = labels.label_sheet(store, four, labels_per_page=per_page)
        assert got.count("\f") == pages - 1
        assert f"Page {pages} of {pages}" in got and not got.endswith("\f\n")
    east = labels.label_sheet(store, depot_code="EAST")  # inactive depot still labels
    assert east == "Page 1 of 1\n\n" + label_model(BY_CODE["UNI-1"], 42)
    cases: list[tuple[Callable[[], object], type[Exception], str]] = [
        (lambda: labels.label_sheet(store, bad(b"GEN-1")), ValidationError, "bad_asset_codes"),
        (lambda: labels.label_sheet(store, bad({"GEN-1": 1})), ValidationError, "bad_asset_codes"),
        (lambda: labels.label_sheet(store, bad([["GEN-1"]])), ValidationError, "blank"),
        (lambda: labels.label_sheet(store, bad([123])), ValidationError, "blank"),
        (lambda: labels.label_sheet(store, bad([b"GEN-1"])), ValidationError, "blank"),
        (lambda: labels.label_sheet(store, depot_code=bad(123)), ValidationError, "blank"),
        (lambda: labels.label_sheet(store, depot_code=""), ValidationError, "blank"),
        (lambda: labels.label_sheet(store, depot_code=" north "), NotFoundError, "depot_not_found"),
        (lambda: labels.label_sheet(store, labels_per_page=bad(True)), ValidationError, "bad_int"),
        (lambda: labels.label_sheet(store, labels_per_page=bad(6.0)), ValidationError, "bad_int"),
        (lambda: labels.label_sheet(store, labels_per_page=bad("6")), ValidationError, "bad_int"),
        (lambda: labels.label_sheet(store, labels_per_page=bad(None)), ValidationError, "bad_int"),
        (lambda: labels.label_sheet(store, width=bad("42")), ValidationError, "bad_int"),
        (lambda: labels.label_sheet(store, width=bad(None)), ValidationError, "bad_int"),
        # Per-page before depot shape; depot shape before the codes shape.
        (lambda: labels.label_sheet(store, bad("x"), bad(123), labels_per_page=0),
         ValidationError, "bad_int"),
        (lambda: labels.label_sheet(store, bad("x"), bad(123)), ValidationError, "blank"),
    ]
    for call, error, code in cases:
        with raises_code(error, code):
            call()


def test_kit_exact_model_and_checklist_threshold(store: Store) -> None:
    ids = seed(store)
    members = ["BIG-1", "gen-1", "GEN-1", "ZERO-1"]
    seed_kit(store, 1, "KIT-X", "Mixed\nkit", [ids[c] for c in members])
    seed_kit(store, 2, "KIT-BLANK", "", [])
    seed_kit(store, 3, "KIT-ALIGNED", "Aligned", [ids["L" * 26]])
    seed_kit(store, 4, "KIT-WRAPPED", "Wrapped", [ids["M" * 27]])
    rng = random.Random(99)
    for width in (48, 63, 64, 72, 120, rng.randint(48, 120)):
        assert labels.kit_packing_list(store, "KIT-X", width=width) == \
            kit_model("KIT-X", "Mixed\nkit", members, width)
    assert labels.kit_packing_list(store, "KIT-BLANK", width=48) == \
        kit_model("KIT-BLANK", "", [], 48)
    aligned = labels.kit_packing_list(store, "KIT-ALIGNED", width=48)
    assert aligned == kit_model("KIT-ALIGNED", "Aligned", ["L" * 26], 48)
    assert f"[ ] {'L' * 26}  Threshold" in aligned  # prefix + 16 == width stays aligned
    wrapped = labels.kit_packing_list(store, "KIT-WRAPPED", width=48)
    assert wrapped == kit_model("KIT-WRAPPED", "Wrapped", ["M" * 27], 48)
    assert f"[ ] {'M' * 27}\n    Threshold wrapped" in wrapped  # one char over wraps
    cases: list[tuple[Callable[[], object], type[Exception], str]] = [
        (lambda: labels.kit_packing_list(store, bad(None)), ValidationError, "blank"),
        (lambda: labels.kit_packing_list(store, bad(123)), ValidationError, "blank"),
        (lambda: labels.kit_packing_list(store, "  "), ValidationError, "blank"),
        (lambda: labels.kit_packing_list(store, "K" * 65), ValidationError, "too_long"),
        (lambda: labels.kit_packing_list(store, "bad kit!"), ValidationError, "bad_code"),
        (lambda: labels.kit_packing_list(store, "kit-x"), NotFoundError, "kit_not_found"),
        (lambda: labels.kit_packing_list(store, "KIT-X", width=bad("72")),
         ValidationError, "bad_int"),
        (lambda: labels.kit_packing_list(store, "KIT-X", width=bad(None)),
         ValidationError, "bad_int"),
        (lambda: labels.kit_packing_list(store, bad(None), width=47),
         ValidationError, "bad_int"),  # width before kit code
    ]
    for call, error, code in cases:
        with raises_code(error, code):
            call()


def seed_rental(store: Store, rental_id: int, lines: list[tuple[int, int, int]],
                *, returned: str | None, status: str) -> None:
    insert_returned_rental(store, rental_id, 1, [line[0] for line in lines],
                           checked_out_at=OUT, due_at=DUE, deposit_held_cents=10**14)
    conn = store.connection
    conn.execute("UPDATE reservations SET quoted_cents=1,deposit_cents=0 WHERE id=?",
                 (rental_id,))
    conn.executemany(
        "UPDATE reservation_lines SET daily_rate_cents=?,deposit_cents=? "
        "WHERE reservation_id=? AND asset_id=?",
        [(rate, dep, rental_id, aid) for aid, rate, dep in lines])
    conn.execute("UPDATE rentals SET returned_at=?,status=? WHERE id=?",
                 (returned, status, rental_id))


def handover_model(width: int) -> str:
    rows = [("BIG-1", 5, 10**13), ("GEN-1", 333, 444), ("ZERO-1", 0, 1)]
    lines = ["HANDOVER SHEET", "=" * 14]
    lines += wrap("Rental: #1 (out)", width)
    lines += wrap("Customer: CUST-1 - ", width)
    lines += wrap("Reservation: #1", width)
    lines += wrap(f"Checked out: {OUT}", width) + wrap(f"Due: {DUE}", width)
    lines += field("Quoted:", money(1), width)
    lines += field("Deposit:", f"{money(10**14)} held", width)
    lines += field("Required:", f"{money(0)} deposit", width)
    lines += ["", "Assets", "-" * 6]
    code_width = max(len(code) for code, _r, _d in rows)
    for code, rate, deposit in rows:
        row = BY_CODE[code]
        lines += checklist(code, code_width, f"{cleaned(row[1])}  ({row[2]}, {row[6]})", width)
        lines += wrap(f"Rate: {money(rate)}/day  Deposit: {money(deposit)}  "
                      f"Meter: {row[7]}h", width, "    ")
        lines.append("    Condition: [ ] good  [ ] damage noted")
        lines.append("    Notes: " + "_" * (width - 11))
    lines += ["", "Checks", "-" * 6]
    for check in ("Fuel / charge level noted", "Attachments and accessories counted",
                  "Manuals and safety gear included",
                  "Existing damage photographed or noted"):
        lines += wrap(check, width, "[ ] ")
    lines.append("")
    lines += signature("Handed over by:", "Date/time:", width)
    lines += signature("Received by:", "Date/time:", width)
    return "\n".join(lines) + "\n"


def test_handover_exact_model_and_stamp_edges(store: Store) -> None:
    ids = seed(store)
    insert_customer(store, "CUST-1", name="Alpha")
    store.connection.execute("UPDATE customers SET name='' WHERE code='CUST-1'")
    lines = [(ids["GEN-1"], 333, 444), (ids["ZERO-1"], 0, 1), (ids["BIG-1"], 5, 10**13)]
    seed_rental(store, 1, lines, returned="", status="out")  # empty stamp is omitted
    seed_rental(store, 2, [], returned="not-a-date", status="out")
    for width in (48, 63, 64, 72, 120):
        assert labels.rental_handover_sheet(store, 1, width=width) == handover_model(width)
    garbage = labels.rental_handover_sheet(store, 2, width=72)
    assert "Returned: not-a-date" in garbage  # stored stamp prints verbatim, unjudged
    assert "Rental: #2 (out)" in garbage and "  (no assets)" in garbage
    cases: list[tuple[Callable[[], object], type[Exception], str]] = [
        (lambda: labels.rental_handover_sheet(store, bad(1.0)), ValidationError, "bad_int"),
        (lambda: labels.rental_handover_sheet(store, bad("1")), ValidationError, "bad_int"),
        (lambda: labels.rental_handover_sheet(store, bad(None)), ValidationError, "bad_int"),
        (lambda: labels.rental_handover_sheet(store, -1), ValidationError, "bad_int"),
        (lambda: labels.rental_handover_sheet(store, 2**63 - 1), NotFoundError, "not_found"),
        (lambda: labels.rental_handover_sheet(store, 1, width=bad("72")),
         ValidationError, "bad_int"),
        (lambda: labels.rental_handover_sheet(store, bad("x"), width=121),
         ValidationError, "bad_int"),  # width before rental id
    ]
    for call, error, code in cases:
        with raises_code(error, code):
            call()


def test_corrupt_fields_the_sibling_matrix_misses(store: Store) -> None:
    ids = seed(store)
    insert_customer(store, "CUST-1", name="Alpha")
    seed_kit(store, 1, "KIT-X", "Kit", [ids["GEN-1"]])
    seed_rental(store, 1, [(ids["GEN-1"], 100, 200)], returned=DUE, status="returned")
    label = lambda: labels.asset_label(store, "GEN-1")  # noqa: E731
    sheet = lambda: labels.label_sheet(store)  # noqa: E731
    kit = lambda: labels.kit_packing_list(store, "KIT-X")  # noqa: E731
    hand = lambda: labels.rental_handover_sheet(store, 1)  # noqa: E731
    cases: list[tuple[str, Callable[[], object]]] = [
        ("UPDATE assets SET meter_hours=1.5 WHERE code='GEN-1'", label),
        ("UPDATE categories SET code=X'00FF' WHERE code='POWER'", label),
        ("UPDATE depots SET name=X'00FF' WHERE code='NORTH'", label),
        ("UPDATE assets SET code=X'00FF' WHERE code='GEN-1'", sheet),
        ("UPDATE kits SET name=X'00FF' WHERE code='KIT-X'", kit),
        ("UPDATE depots SET code=X'00FF' WHERE code='NORTH'", kit),
        ("UPDATE customers SET code=X'00FF' WHERE code='CUST-1'", hand),
        ("UPDATE rentals SET checked_out_at=X'00FF' WHERE id=1", hand),
        ("UPDATE rentals SET due_at=X'00FF' WHERE id=1", hand),
        ("UPDATE rentals SET deposit_held_cents=1.5 WHERE id=1", hand),
        ("UPDATE reservations SET deposit_cents='oops' WHERE id=1", hand),
        ("UPDATE reservation_lines SET daily_rate_cents=X'00FF' WHERE reservation_id=1", hand),
        ("UPDATE reservation_lines SET deposit_cents=2.5 WHERE reservation_id=1", hand),
        ("UPDATE assets SET meter_hours='oops' WHERE code='GEN-1'", hand),
    ]
    conn = store.connection
    for sql, call in cases:
        conn.execute("SAVEPOINT corrupt")
        conn.execute(sql)
        with raises_code(ValidationError, "label_record_corrupt") as caught:
            call()
        assert "b'" not in str(caught.value) and len(str(caught.value)) < 200
        conn.execute("ROLLBACK TO corrupt")
        conn.execute("RELEASE corrupt")
    # Corruption elsewhere never blocks a document that does not read it.
    conn.execute("UPDATE assets SET name=X'00FF' WHERE code='ZERO-1'")
    assert labels.asset_label(store, "GEN-1") == label_model(BY_CODE["GEN-1"], 42)
    assert labels.label_sheet(store, ["GEN-1"]) == \
        "Page 1 of 1\n\n" + label_model(BY_CODE["GEN-1"], 42)
    assert labels.kit_packing_list(store, "KIT-X") == \
        kit_model("KIT-X", "Kit", ["GEN-1"], 72)
    with raises_code(ValidationError, "label_record_corrupt"):
        labels.label_sheet(store)  # the all-assets sheet does read it


def test_cli_argument_shapes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    store = Store.open(tmp_path / "kitward.db")
    seed_fleet(store, kits=True)
    insert_returned_rental(store, 1, 1, [1], checked_out_at=OUT, due_at=DUE,
                           deposit_held_cents=65000)
    documents = [
        ("label sheet --per-page 100", labels.label_sheet(store, labels_per_page=100)),
        ("kit packing-list KIT-A --width 120",
         labels.kit_packing_list(store, "KIT-A", width=120)),
        ("label asset GEN-1 --width 120", labels.asset_label(store, "GEN-1", width=120)),
    ]
    store.close()
    for args, document in documents:
        assert run_cli(db, *args.split()) == 0, args
        captured = capsys.readouterr()
        assert captured.out == document and captured.err == "", args
    refusals = [("label asset gen-1", 1), ("label asset ''", 2),
                ("label sheet GEN-1 --depot SOUTH", 2), ("label sheet --depot north", 1),
                ("rental handover -1", 2), ("kit packing-list kit-a", 1)]
    for args, status in refusals:
        argv = [a.strip("'") for a in args.split()]
        assert run_cli(db, *argv) == status, args
        assert capsys.readouterr().out == "", args  # a refused sheet prints nothing
    for args in (["label", "asset", "GEN-1", "--width", "abc"],
                 ["label", "asset", "GEN-1", "--width", "9" * 5000],
                 ["label", "sheet", "--per-page", "6.0"],
                 ["rental", "handover", "1.0"]):
        with pytest.raises(SystemExit) as caught:
            run_cli(db, *args)
        assert caught.value.code == 2, args
        capsys.readouterr()
