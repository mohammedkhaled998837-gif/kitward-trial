"""Property laws for printable labels and sheets, against a model."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    CREATED,
    Capsys,
    all_tables_snapshot,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    raises_code,
    run_cli,
    seed_fleet,
    unchanged,
)
from conftest import money_text as money
from kitward import labels
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

# code, name, depot, category, rate, deposit, status, meter, serial
ASSETS: list[tuple[str, str, str, str, int, int, str, int, str]] = [
    ("A", "Alpha", "NORTH", "POWER", 0, 0, "available", 0, ""),
    ("GEN-1", "Gen\n5kW\t\x00\x1b[31m", "NORTH", "POWER", 10000, 50000, "available", 1234, "SN-1"),
    ("SAW-1", "  Circular   saw  ", "SOUTH", "TOOL", 1, 99, "maintenance", 7, "  \n\t "),
    ("DRILL-1", "Café — drill 北京", "SOUTH", "TOOL", 12345, 1, "retired", 987654, "SN\n2\tX"),
    ("PUMP-1", "diesel-silenced-canopy-x pump", "NORTH", "POWER", 250, 100000, "lost", 42, ""),
    ("MIX-1", "Mixer 2000 heavy duty drum", "SOUTH", "POWER", 123456789, 5, "available", 3, "M-1"),
    ("LONG-" + "X" * 35, "Long code asset", "NORTH", "TOOL", 100, 200, "available", 0, ""),
    ("Z" * 64, "Longest code asset", "SOUTH", "TOOL", 100, 200, "available", 0, ""),
]
DEPOT_NAMES = {"NORTH": "North\n depot\tA", "SOUTH": "South — depot", "EAST": "East depot"}
CATEGORY_NAMES = {"POWER": "Power tools", "TOOL": "Hand\ttools é"}
OUT, DUE = "2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z"


def bad(value: object) -> Any:
    return value


def cleaned(text: str) -> str:
    """The flattening model: non-printables to spaces, runs collapsed."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def snapshot(store: Store) -> tuple[tuple[str, list[dict[str, Any]]], ...]:
    return all_tables_snapshot(store)


def seed_custom(store: Store, *, extra: int = 0) -> list[str]:
    """The hostile fleet above, plus ``extra`` plain assets S-01... ."""
    depot_ids = {code: insert_depot(store, code, name=name) for code, name in DEPOT_NAMES.items()}
    cat_ids = {c: insert_category(store, c, name=n) for c, n in CATEGORY_NAMES.items()}
    keys = ("name", "daily_rate_cents", "deposit_cents", "status", "meter_hours")
    for code, name, depot, cat, rate, dep, status, meter, serial in ASSETS:
        kw = dict(zip(keys, (name, rate, dep, status, meter), strict=True))
        insert_asset(store, code, depot_ids[depot], cat_ids[cat], **kw)
        if serial:
            store.connection.execute("UPDATE assets SET serial = ? WHERE code = ?", (serial, code))
    for i in range(1, extra + 1):
        kw = dict(
            name=f"Spare unit {i}", daily_rate_cents=100 * i, deposit_cents=1000 * i, meter_hours=i
        )
        depot = depot_ids["NORTH" if i % 2 else "SOUTH"]
        insert_asset(store, f"S-{i:02d}", depot, cat_ids["TOOL"], **kw)
    return [row[0] for row in ASSETS] + [f"S-{i:02d}" for i in range(1, extra + 1)]


def signature_model(label: str, when: str, width: int) -> list[str]:
    if width >= 64:
        blanks = width - len(label) - len(when) - 18
        return [f"{label} {'_' * blanks}  {when} {'_' * 14}"]
    return [f"{label} {'_' * (width - len(label) - 1)}", f"  {when} {'_' * 14}"]


SG = signature_model


def test_label_geometry_and_content_law(store: Store) -> None:
    seed_custom(store)
    with unchanged(store, snapshot):  # rendering is a pure read
        rng = random.Random(20261226)
        counts = {"spaced": 0, "wrapped": 0, "serial": 0, "no_serial": 0, "big_money": 0}
        cases = [(row, w) for row in ASSETS for w in (30, 42, 120, rng.randint(30, 120))]
        cases += [(row, w) for row in (ASSETS[1], ASSETS[-1]) for w in range(30, 121)]
        for (code, name, depot, category, rate, deposit, status, meter, serial), width in cases:
            label = labels.asset_label(store, f"  {code}  ", width=width)
            assert label == labels.asset_label(store, code, width=width)  # deterministic
            assert label.endswith("+\n") and not label.endswith("\n\n")
            assert all(ord(c) >= 32 or c == "\n" for c in label)  # no escapes survive
            lines = label.splitlines()
            border = "+" + "-" * (width - 2) + "+"
            assert lines[0] == border and lines[-1] == border
            assert all(len(line) == width for line in lines)
            second = lines.index(border, 1)
            headline = [line[2:-2].strip() for line in lines[1:second]]
            inner, spaced = width - 4, " ".join(code)
            if len(spaced) <= inner:
                counts["spaced"] += 1
                assert headline == [spaced] and lines[1][2:-2] == spaced.center(inner)
            else:
                counts["wrapped"] += 1
                assert "".join(headline).replace(" ", "") == code
                assert all(len(chunk) <= inner for chunk in headline)
            body = " ".join(" ".join(line[2:-2] for line in lines[second + 1 : -1]).split())
            expected = (
                f"{cleaned(name)}|Category: {category} ({cleaned(CATEGORY_NAMES[category])})"
                f"|Depot: {depot} ({cleaned(DEPOT_NAMES[depot])})|Rate: {money(rate)}/day"
                f"|Deposit: {money(deposit)}|Status: {status}|Meter: {meter}h"
            ).split("|")
            if cleaned(serial):
                counts["serial"] += 1
                expected.append(f"Serial: {cleaned(serial)}")
            else:
                counts["no_serial"] += 1
                assert "Serial:" not in body
            if rate > 10**8:
                counts["big_money"] += 1
            position = 0
            for fragment in expected:  # every field, in order, exactly modelled
                found = body.find(fragment, position)
                assert found >= position, (code, width, fragment, body)
                position = found + len(fragment)
        assert all(count > 0 for count in counts.values()), counts


def sheet_model(store: Store, codes: list[str], per_page: int, width: int) -> str:
    blocks = [labels.asset_label(store, code, width=width).rstrip("\n") for code in codes]
    pages = [blocks[start : start + per_page] for start in range(0, len(blocks), per_page)]
    rendered = (
        f"Page {n} of {len(pages)}\n\n" + "\n\n".join(page) for n, page in enumerate(pages, start=1)
    )
    return "\n\f\n".join(rendered) + "\n"


def test_sheet_pagination_and_selection_law(store: Store) -> None:
    codes = seed_custom(store, extra=14)
    with unchanged(store, snapshot):
        shuffled = codes[:]
        random.Random(7).shuffle(shuffled)
        for per_page in (1, 2, 6, len(codes), 100):
            for width in (30, 42, 120):
                sheet = labels.label_sheet(store, shuffled, labels_per_page=per_page, width=width)
                assert sheet == sheet_model(store, shuffled, per_page, width)  # composition
                pages = sheet.rstrip("\n").split("\n\f\n")
                assert len(pages) == -(-len(codes) // per_page)
                assert sheet.count("\f") == len(pages) - 1
                for number, page in enumerate(pages, start=1):
                    assert page.startswith(f"Page {number} of {len(pages)}\n\n+")
        pair = labels.label_sheet(store, (" SAW-1 ", "A"), labels_per_page=1)  # tuple, padded
        assert pair == sheet_model(store, ["SAW-1", "A"], 1, 42)
        assert labels.label_sheet(store) == sheet_model(store, sorted(codes), 6, 42)
        for depot in ("NORTH", "SOUTH"):
            spares = [f"S-{i:02d}" for i in range(1, 15) if (i % 2 == 1) == (depot == "NORTH")]
            at_depot = [row[0] for row in ASSETS if row[2] == depot] + spares
            sheet = labels.label_sheet(store, depot_code=f" {depot} ")
            assert sheet == sheet_model(store, sorted(at_depot), 6, 42)
        north = [row[0] for row in ASSETS if row[2] == "NORTH"]  # caller order kept
        assert labels.label_sheet(store, north[::-1], "NORTH") == sheet_model(
            store, north[::-1], 6, 42
        )
        with raises_code(ValidationError, "empty_selection"):
            labels.label_sheet(store, depot_code="EAST")  # depot exists, holds nothing


def test_validation_precedence_law(store: Store) -> None:
    seed_fleet(store, kits=True)
    with unchanged(store, snapshot):  # refusals and renders write nothing
        not_found = {"depot_not_found", "asset_not_found", "kit_not_found", "not_found"}
        cases: list[tuple[Callable[[], object], str]] = [
            # Width before the code it would render; sheet: width, per-page, depot, codes.
            (lambda: labels.asset_label(store, "NOPE-1", width=29), "bad_int"),
            (lambda: labels.asset_label(store, bad(None), width=121), "bad_int"),
            (lambda: labels.kit_packing_list(store, "KIT-Z", width=47), "bad_int"),
            (lambda: labels.rental_handover_sheet(store, bad("x"), width=47), "bad_int"),
            (lambda: labels.label_sheet(store, labels_per_page=0, width=29), "bad_int"),
            (
                lambda: labels.label_sheet(store, bad("GEN-1"), "NOWHERE", labels_per_page=0),
                "bad_int",
            ),
            (lambda: labels.label_sheet(store, bad("GEN-1"), "NOWHERE"), "depot_not_found"),
            (lambda: labels.label_sheet(store, [], "NOWHERE"), "depot_not_found"),
            # The selection must be a list or tuple of codes, nothing iterable-ish.
            (lambda: labels.label_sheet(store, bad("GEN-1")), "bad_asset_codes"),
            (lambda: labels.label_sheet(store, bad({"GEN-1"})), "bad_asset_codes"),
            (lambda: labels.label_sheet(store, bad(c for c in ["GEN-1"])), "bad_asset_codes"),
            # Every element is validated before duplicates are judged.
            (lambda: labels.label_sheet(store, ["GEN-1", "GEN-1", "bad code!"]), "bad_code"),
            (lambda: labels.label_sheet(store, ["GEN-1", " GEN-1 "]), "duplicate_asset"),
            (lambda: labels.label_sheet(store, []), "empty_selection"),
            (lambda: labels.label_sheet(store, [bad(None)]), "blank"),
            (lambda: labels.label_sheet(store, ["A" * 65]), "too_long"),
            # Unknown and wrong-depot are judged in caller order.
            (lambda: labels.label_sheet(store, ["NOPE-1", "DRILL-1"], "NORTH"), "asset_not_found"),
            (
                lambda: labels.label_sheet(store, ["DRILL-1", "NOPE-1"], "NORTH"),
                "asset_not_at_depot",
            ),
            # Code shape: blank, then length, then alphabet.
            (lambda: labels.asset_label(store, "   "), "blank"),
            (lambda: labels.asset_label(store, "A" * 65), "too_long"),
            (lambda: labels.asset_label(store, "-ABC"), "bad_code"),
            (lambda: labels.asset_label(store, "A B"), "bad_code"),
            (lambda: labels.asset_label(store, "A" * 64), "asset_not_found"),
            (lambda: labels.kit_packing_list(store, "KIT-Z"), "kit_not_found"),
            # Numeric fields refuse non-integers and out-of-range values alike.
            (lambda: labels.asset_label(store, "GEN-1", width=bad(42.0)), "bad_int"),
            (lambda: labels.asset_label(store, "GEN-1", width=bad(True)), "bad_int"),
            (lambda: labels.label_sheet(store, labels_per_page=101), "bad_int"),
            (lambda: labels.rental_handover_sheet(store, 0), "bad_int"),
            (lambda: labels.rental_handover_sheet(store, bad(True)), "bad_int"),
            (lambda: labels.rental_handover_sheet(store, 999), "not_found"),
            # Absurd integers refuse typed, never crash formatting or binding.
            (lambda: labels.asset_label(store, "GEN-1", width=10**5000), "bad_int"),
            (lambda: labels.asset_label(store, "GEN-1", width=-(10**5000)), "bad_int"),
            (lambda: labels.label_sheet(store, labels_per_page=10**5000), "bad_int"),
            (lambda: labels.rental_handover_sheet(store, 2**63), "bad_int"),
            (lambda: labels.rental_handover_sheet(store, 10**5000), "bad_int"),
        ]
        for call, code in cases:
            with raises_code(NotFoundError if code in not_found else ValidationError, code):
                call()
        with pytest.raises(ValidationError) as caught:  # width before per-page
            labels.label_sheet(store, labels_per_page=0, width=29)
        assert "width" in str(caught.value)
        with pytest.raises(ValidationError) as caught:  # per-page before depot
            labels.label_sheet(store, labels_per_page=0, depot_code="NOWHERE")
        assert "labels per page" in str(caught.value)
        with pytest.raises(NotFoundError) as caught:  # first unknown, caller order
            labels.label_sheet(store, ["NOPE-2", "NOPE-1"])
        assert "NOPE-2" in str(caught.value)
        assert labels.asset_label(store, "GEN-1", width=30)  # boundaries admitted
        assert labels.asset_label(store, "GEN-1", width=120)
        assert labels.kit_packing_list(store, "KIT-A", width=48)
        assert labels.label_sheet(store, ["GEN-1"], labels_per_page=100)
        with pytest.raises(ValidationError) as caught:  # absurd value unrendered
            labels.asset_label(store, "GEN-1", width=10**5000)
        assert len(str(caught.value)) < 200


def seed_kits(store: Store) -> dict[str, list[tuple[str, str, str, str, int, int]]]:
    """Kits over the custom fleet; returns code -> modelled components."""
    seed_custom(store)
    by_code = {row[0]: row for row in ASSETS}
    # Members inserted out of order; the sheet must sort them by code.
    membership = {"KIT-R": ["SAW-1", "A", "GEN-1", "PUMP-1"], "KIT-ONE": ["DRILL-1"]}
    membership["KIT-NONE"] = []
    asset_ids = {row[0]: i for i, row in enumerate(ASSETS, start=1)}
    with store.transaction() as conn:
        kits = [(i, code, f"Kit\n{code}\tpack", CREATED) for i, code in enumerate(membership, 1)]
        conn.executemany("INSERT INTO kits(id, code, name, created_at) VALUES (?, ?, ?, ?)", kits)
        items = [(i, asset_ids[m]) for i, ms in enumerate(membership.values(), 1) for m in ms]
        conn.executemany("INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?)", items)
    pick = lambda m: tuple(by_code[m][j] for j in (0, 1, 2, 6, 4, 5))  # noqa: E731
    return {code: sorted(map(pick, ms)) for code, ms in membership.items()}


def test_kit_packing_list_law(store: Store) -> None:
    kits = seed_kits(store)
    with unchanged(store, snapshot):
        for code, components in kits.items():
            for width in (48, 63, 64, 72, 120):
                sheet = labels.kit_packing_list(store, f" {code} ", width=width)
                assert sheet == labels.kit_packing_list(store, code, width=width)
                assert sheet.endswith("\n") and not sheet.endswith("\n\n")
                assert all(ord(c) >= 32 or c == "\n" for c in sheet)
                lines = sheet.splitlines()
                assert all(len(line) <= width for line in lines)
                assert lines[:2] == ["PACKING LIST", "============"]
                flat = " ".join(" ".join(lines).split())
                assert f"Kit: {code} - Kit {code} pack" in flat
                assert f"Components: {len(components)}" in lines
                if components:
                    code_width = max(len(c[0]) for c in components)
                    starts = [line for line in lines if line.startswith("[ ] ")]
                    listed = [line[4 : 4 + code_width].strip() for line in starts]
                    assert listed == [c[0] for c in components]  # code order, aligned column
                    assert all(line[4 + code_width : 6 + code_width] == "  " for line in starts)
                    if width >= 72:
                        for comp_code, name, depot, status, _rate, _dep in components:
                            assert f"{cleaned(name)} ({depot}, {status})" in flat, comp_code
                else:
                    assert "  (no components)" in lines
                rate, deposit = sum(c[4] for c in components), sum(c[5] for c in components)
                assert f"Rate: {money(rate)}/day combined" in flat
                assert f"Deposit: {money(deposit)} combined" in flat
                signatures = SG("Packed by:", "Date:", width) + SG("Checked by:", "Date:", width)
                assert lines[-len(signatures) :] == signatures
                assert all(len(line) == width for line in signatures if not line.startswith("  "))


def seed_rental(
    store: Store, rental_id: int, lines: list[tuple[int, int, int]], *, returned: bool = False
) -> None:
    """One rental; lines are (asset_id, snapshot rate, snapshot deposit)."""
    kw = dict(checked_out_at=OUT, due_at=DUE, deposit_held_cents=65000)
    insert_returned_rental(store, rental_id, 1, [line[0] for line in lines], **kw)
    conn = store.connection
    run = conn.execute
    run("UPDATE reservations SET quoted_cents=28000,deposit_cents=70000 WHERE id=?", (rental_id,))
    rows = [(rate, dep, rental_id, aid) for aid, rate, dep in lines]
    sql = "UPDATE reservation_lines SET daily_rate_cents=?,deposit_cents=? WHERE reservation_id=?"
    conn.executemany(sql + " AND asset_id=?", rows)
    if returned:
        run("UPDATE rentals SET returned_at='2026-02-04T08:00:00Z' WHERE id=?", (rental_id,))
    else:
        run("UPDATE rentals SET returned_at=NULL,status='out' WHERE id=?", (rental_id,))


def test_rental_handover_sheet_law(store: Store) -> None:
    seed_custom(store)
    insert_customer(store, "CUST-1", name="Alpha\nBuilders\tLtd")
    seed_rental(store, 1, [(3, 111, 222), (2, 333, 444)], returned=True)  # snapshot money
    seed_rental(store, 2, [])
    with unchanged(store, snapshot):
        modelled = [ASSETS[1], ASSETS[2]]  # GEN-1 then SAW-1, in code order
        snapshots = {"GEN-1": (333, 444), "SAW-1": (111, 222)}
        for width in (48, 63, 64, 72, 120):
            sheet = labels.rental_handover_sheet(store, 1, width=width)
            assert sheet == labels.rental_handover_sheet(store, 1, width=width)
            lines = sheet.splitlines()
            assert all(len(line) <= width for line in lines)
            assert all(ord(c) >= 32 or c == "\n" for c in sheet)
            assert lines[:2] == ["HANDOVER SHEET", "=============="]
            flat = " ".join(" ".join(lines).split())
            for fragment in (
                "Rental: #1 (returned)",
                "Customer: CUST-1 - Alpha Builders Ltd",
                "Reservation: #1",
                "Checked out: 2026-02-02T09:00:00Z",
                "Due: 2026-02-04T09:00:00Z",
                "Returned: 2026-02-04T08:00:00Z",
                f"Quoted: {money(28000)}",
                f"Deposit: {money(65000)} held",
                f"Required: {money(70000)} deposit",
            ):
                assert fragment in flat, fragment
            checks = (  # noqa: SIM905 -- compact fixture table
                "[ ] Fuel / charge level noted|[ ] Attachments and accessories counted"
                "|[ ] Manuals and safety gear included"
                "|[ ] Existing damage photographed or noted"
            ).split("|")
            starts = [line for line in lines if line.startswith("[ ] ") and line not in checks]
            assert [line[4:9].strip() for line in starts] == [row[0] for row in modelled]
            assert [line for line in lines if line in checks] == checks
            for row in modelled:
                rate, deposit = snapshots[row[0]]
                assert f"{cleaned(row[1])} ({row[2]}, {row[6]})" in flat
                assert f"Rate: {money(rate)}/day Deposit: {money(deposit)} Meter: {row[7]}h" in flat
            assert lines.count("    Condition: [ ] good  [ ] damage noted") == 2
            notes = [line for line in lines if line.startswith("    Notes: ")]
            assert notes == ["    Notes: " + "_" * (width - 11)] * 2
            sig = SG("Handed over by:", "Date/time:", width) + SG(
                "Received by:", "Date/time:", width
            )
            assert lines[-len(sig) :] == sig
        empty = labels.rental_handover_sheet(store, 2)
        assert "Rental: #2 (out)" in empty and "Returned:" not in empty
        assert "  (no assets)" in empty.splitlines() and "Condition:" not in empty


def test_current_register_versus_snapshot_law(store: Store) -> None:
    kits = seed_kits(store)
    insert_customer(store, "CUST-1", name="Alpha Builders")
    seed_rental(store, 1, [(2, 333, 444)])
    label_before = labels.asset_label(store, "GEN-1")
    with store.transaction() as conn:  # rename, re-home, reprice, restatus, re-serial
        run = conn.execute
        run(
            "UPDATE assets SET name='Renamed unit',depot_id=2,daily_rate_cents=777,"
            "deposit_cents=888,status='maintenance',meter_hours=5555,serial='NEW-1' "
            "WHERE code='GEN-1'"
        )
        run("UPDATE categories SET name = 'Power kit' WHERE code = 'POWER'")
        run("UPDATE depots SET name = 'South yard' WHERE code = 'SOUTH'")
        run("UPDATE customers SET name = 'Alpha Group' WHERE code = 'CUST-1'")
    label = labels.asset_label(store, "GEN-1")
    assert label != label_before
    flat = " ".join(label.split())
    fragments = (  # noqa: SIM905 -- compact fixture table
        "Renamed unit|Category: POWER (Power kit)|Depot: SOUTH (South yard)"
        "|Rate: 7.77/day|Deposit: 8.88|Status: maintenance|Meter: 5555h"
        "|Serial: NEW-1"
    ).split("|")
    for fragment in fragments:
        assert fragment in flat, fragment
    assert "G E N - 1" not in labels.label_sheet(store, depot_code="NORTH")  # move followed
    assert "G E N - 1" in labels.label_sheet(store, depot_code="SOUTH")
    packing = " ".join(labels.kit_packing_list(store, "KIT-R").split())
    rate = sum(c[4] for c in kits["KIT-R"]) - 10000 + 777  # kit totals are current
    assert f"Rate: {money(rate)}/day combined" in packing
    assert "Renamed unit (SOUTH, maintenance)" in packing
    handover = " ".join(labels.rental_handover_sheet(store, 1).split())
    assert "Rate: 3.33/day Deposit: 4.44 Meter: 5555h" in handover  # snapshot money kept
    assert "Renamed unit (SOUTH, maintenance)" in handover
    assert "Customer: CUST-1 - Alpha Group" in handover


def test_cli_label_law(tmp_path: Path, capsys: Capsys) -> None:
    db = str(tmp_path / "kitward.db")
    store = Store.open(tmp_path / "kitward.db")
    seed_fleet(store, kits=True)
    seed_rental(store, 1, [(1, 10000, 50000), (3, 4000, 20000)])
    expected = [
        ("label asset GEN-1", labels.asset_label(store, "GEN-1")),
        ("label asset GEN-1 --width 30", labels.asset_label(store, "GEN-1", width=30)),
        (
            "label sheet SAW-1 GEN-1 --per-page 1 --width 34",
            labels.label_sheet(store, ["SAW-1", "GEN-1"], labels_per_page=1, width=34),
        ),
        ("label sheet --depot NORTH", labels.label_sheet(store, depot_code="NORTH")),
        ("label sheet", labels.label_sheet(store)),
        ("kit packing-list KIT-A", labels.kit_packing_list(store, "KIT-A")),
        (
            "kit packing-list KIT-EMPTY --width 48",
            labels.kit_packing_list(store, "KIT-EMPTY", width=48),
        ),
        ("rental handover 1", labels.rental_handover_sheet(store, 1)),
        ("rental handover 1 --width 48", labels.rental_handover_sheet(store, 1, width=48)),
    ]
    store.close()
    for args, document in expected:
        assert run_cli(db, *args.split()) == 0, args
        captured = capsys.readouterr()
        assert captured.out == document and captured.err == "", args  # byte for byte
    refusal_args = (  # noqa: SIM905 -- compact fixture table
        "label asset NOPE-1;label sheet --depot NOWHERE;kit packing-list KIT-Z;"
        "rental handover 999;label asset GEN-1 --width 29;label sheet GEN-1 GEN-1;"
        "label sheet --per-page 0;kit packing-list KIT-A --width 47;"
        "rental handover 0"
    ).split(";")
    for args, status in zip(refusal_args, [1, 1, 1, 1, 2, 2, 2, 2, 2], strict=True):
        assert run_cli(db, *args.split()) == status, args
        assert capsys.readouterr().out == ""  # a refused sheet prints nothing


def test_corrupt_stored_values_and_long_code_law(store: Store) -> None:
    seed_custom(store)
    insert_customer(store, "CUST-1", name="Alpha Builders")
    conn = store.connection
    run = conn.execute
    run("INSERT INTO kits(id,code,name,created_at) VALUES (1,'KIT-LONG','Long',?)", (CREATED,))
    run("INSERT INTO kit_items(kit_id, asset_id) VALUES (1, 8)")
    seed_rental(store, 1, [(8, 100, 200)])
    sheets = (
        labels.kit_packing_list(store, "KIT-LONG", width=48),
        labels.rental_handover_sheet(store, 1, width=48),
    )
    for sheet in sheets:  # a 64-char code wraps inside the sheet width
        assert all(len(line) <= 48 for line in sheet.splitlines())
        assert "Z" * 64 in "".join(sheet.split())
        assert "Longest code asset (SOUTH, available)" in " ".join(sheet.split())
    label = lambda: labels.asset_label(store, "GEN-1")  # noqa: E731
    kit = lambda: labels.kit_packing_list(store, "KIT-LONG", width=48)  # noqa: E731
    hand = lambda: labels.rental_handover_sheet(store, 1, width=48)  # noqa: E731
    cases: list[tuple[str, Callable[[], object]]] = [
        ("UPDATE assets SET name = X'00FF' WHERE code = 'GEN-1'", label),
        ("UPDATE assets SET serial = X'00FF' WHERE code = 'GEN-1'", label),
        ("UPDATE assets SET daily_rate_cents = 199.9 WHERE code = 'GEN-1'", label),
        ("UPDATE assets SET daily_rate_cents = 'oops' WHERE code = 'GEN-1'", label),
        ("UPDATE assets SET deposit_cents = X'00FF' WHERE code = 'GEN-1'", label),
        ("UPDATE assets SET meter_hours = 'oops' WHERE code = 'GEN-1'", label),
        ("UPDATE categories SET name = X'00FF' WHERE code = 'POWER'", label),
        ("UPDATE depots SET code = X'00FF' WHERE code = 'NORTH'", label),
        ("UPDATE assets SET daily_rate_cents = 199.9 WHERE id = 8", kit),
        ("UPDATE reservations SET quoted_cents = 'oops' WHERE id = 1", hand),
        ("UPDATE customers SET name = X'00FF' WHERE code = 'CUST-1'", hand),
        ("UPDATE rentals SET returned_at = X'00FF' WHERE id = 1", hand),
    ]
    for sql, call in cases:  # wrong-type stored values refuse, never render
        conn.execute("SAVEPOINT corrupt")
        conn.execute(sql)
        with raises_code(ValidationError, "label_record_corrupt"):
            call()
        conn.execute("ROLLBACK TO corrupt")
        conn.execute("RELEASE corrupt")
