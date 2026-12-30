"""Exact-layout tests for printable labels and sheets.

The expected strings are written out in full: a label that shifts by one
column is a different label on paper, so these tests pin every space.
"""

from __future__ import annotations

import pytest

from conftest import CREATED, seed_fleet
from kitward import labels
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store


@pytest.fixture()
def fleet(store: Store) -> Store:
    seed_fleet(store, kits=True)
    return store


def seed_rental(store: Store, *, returned: bool = False) -> int:
    conn = store.connection
    conn.execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
        "quoted_cents, deposit_cents, created_at) VALUES "
        "(1, 1, '2026-02-02T09:00:00Z', '2026-02-04T09:00:00Z', 'fulfilled', "
        "28000, 70000, ?)",
        (CREATED,),
    )
    conn.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (1, 1, 10000, 50000), (1, 3, 4000, 20000)"
    )
    conn.execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES "
        "(1, 1, '2026-02-02T09:00:00Z', '2026-02-04T09:00:00Z', ?, ?, 70000, ?)",
        (
            "2026-02-04T08:00:00Z" if returned else None,
            "returned" if returned else "out",
            CREATED,
        ),
    )
    return 1


def test_asset_label_exact_layout(fleet: Store) -> None:
    assert labels.asset_label(fleet, "GEN-1") == (
        "+----------------------------------------+\n"
        "|               G E N - 1                |\n"
        "+----------------------------------------+\n"
        "| Generator 5kW                          |\n"
        "| Category: POWER (Power tools)          |\n"
        "| Depot:    NORTH (North depot)          |\n"
        "| Rate:     100.00/day                   |\n"
        "| Deposit:  500.00                       |\n"
        "| Status:   available                    |\n"
        "| Meter:    0h                           |\n"
        "+----------------------------------------+\n"
    )


def test_asset_label_serial_and_meter(fleet: Store) -> None:
    fleet.connection.execute(
        "UPDATE assets SET serial = 'SN-8842', meter_hours = 1234 WHERE code = 'GEN-1'"
    )
    label = labels.asset_label(fleet, "GEN-1")
    assert "| Meter:    1234h                        |\n" in label
    assert label.endswith("| Serial:   SN-8842                      |\n" + "+" + "-" * 40 + "+\n")


def test_asset_label_wraps_long_names_inside_the_box(fleet: Store) -> None:
    fleet.connection.execute(
        "UPDATE assets SET name = ? WHERE code = 'GEN-1'",
        ("Generator 5kW diesel silenced canopy model with long range tank",),
    )
    label = labels.asset_label(fleet, "GEN-1", width=34)
    assert all(len(line) == 34 for line in label.splitlines())
    assert "Generator 5kW diesel silenced" in label
    assert "canopy model with long range" in label


def test_asset_label_flattens_control_characters(fleet: Store) -> None:
    fleet.connection.execute(
        "UPDATE assets SET name = ? WHERE code = 'GEN-1'", ("Generator\n5kW\tunit",)
    )
    label = labels.asset_label(fleet, "GEN-1")
    assert "| Generator 5kW unit                     |\n" in label


def test_asset_label_unknown_and_bad_width(fleet: Store) -> None:
    with pytest.raises(NotFoundError) as caught:
        labels.asset_label(fleet, "NOPE-1")
    assert caught.value.code == "asset_not_found"
    for width in (29, 121, True):
        with pytest.raises(ValidationError) as caught:
            labels.asset_label(fleet, "GEN-1", width=width)  # type: ignore[arg-type]
        assert caught.value.code == "bad_int"


def test_label_sheet_paginates_and_keeps_caller_order(fleet: Store) -> None:
    sheet = labels.label_sheet(fleet, ["SAW-1", "GEN-1", "DRILL-1"], labels_per_page=2)
    assert sheet.startswith("Page 1 of 2\n\n+")
    assert sheet.count("\f") == 1
    assert sheet.index("S A W - 1") < sheet.index("G E N - 1") < sheet.index("Page 2 of 2")
    assert sheet.index("Page 2 of 2") < sheet.index("D R I L L - 1")
    assert sheet.endswith("+\n")


def test_label_sheet_by_depot_and_all_assets(fleet: Store) -> None:
    north = labels.label_sheet(fleet, depot_code="NORTH")
    assert "Page 1 of 1" in north
    assert "G E N - 1" in north and "G E N - 2" in north
    assert "D R I L L - 1" not in north
    everything = labels.label_sheet(fleet)
    for code in ("G E N - 1", "G E N - 2", "D R I L L - 1", "S A W - 1"):
        assert code in everything


def test_label_sheet_refusals(fleet: Store) -> None:
    cases = [
        (lambda: labels.label_sheet(fleet, []), "empty_selection"),
        (lambda: labels.label_sheet(fleet, ["GEN-1", "GEN-1"]), "duplicate_asset"),
        (lambda: labels.label_sheet(fleet, "GEN-1"), "bad_asset_codes"),  # type: ignore[arg-type]
        (lambda: labels.label_sheet(fleet, ["GEN-1"], "SOUTH"), "asset_not_at_depot"),
        (lambda: labels.label_sheet(fleet, labels_per_page=0), "bad_int"),
        (lambda: labels.label_sheet(fleet, labels_per_page=101), "bad_int"),
    ]
    for call, code in cases:
        with pytest.raises(ValidationError) as caught:
            call()
        assert caught.value.code == code
    with pytest.raises(NotFoundError) as caught:
        labels.label_sheet(fleet, ["GEN-1", "NOPE-1"])
    assert caught.value.code == "asset_not_found"
    with pytest.raises(NotFoundError) as caught:
        labels.label_sheet(fleet, depot_code="NOWHERE")
    assert caught.value.code == "depot_not_found"


def test_label_sheet_empty_depot_refused(fleet: Store) -> None:
    fleet.connection.execute(
        "INSERT INTO depots(id, code, name, created_at) VALUES (9, 'EAST', 'East depot', ?)",
        (CREATED,),
    )
    with pytest.raises(ValidationError) as caught:
        labels.label_sheet(fleet, depot_code="EAST")
    assert caught.value.code == "empty_selection"


def test_kit_packing_list_exact_layout(fleet: Store) -> None:
    assert labels.kit_packing_list(fleet, "KIT-A") == (
        "PACKING LIST\n"
        "============\n"
        "Kit: KIT-A - Generator and drill\n"
        "Components: 2\n"
        "\n"
        "[ ] DRILL-1  Rotary drill  (SOUTH, available)\n"
        "[ ] GEN-1    Generator 5kW  (NORTH, available)\n"
        "\n"
        "Rate:     140.00/day combined\n"
        "Deposit:  700.00 combined\n"
        "\n"
        "Packed by: " + "_" * 39 + "  Date: " + "_" * 14 + "\n"
        "Checked by: " + "_" * 38 + "  Date: " + "_" * 14 + "\n"
    )


def test_kit_packing_list_empty_kit_and_unknown(fleet: Store) -> None:
    sheet = labels.kit_packing_list(fleet, "KIT-EMPTY")
    assert "Components: 0\n\n  (no components)\n" in sheet
    assert "Rate:     0.00/day combined\n" in sheet
    assert "Deposit:  0.00 combined\n" in sheet
    with pytest.raises(NotFoundError) as caught:
        labels.kit_packing_list(fleet, "KIT-Z")
    assert caught.value.code == "kit_not_found"
    with pytest.raises(ValidationError) as caught:
        labels.kit_packing_list(fleet, "KIT-A", width=47)
    assert caught.value.code == "bad_int"


def test_kit_packing_list_narrow_width(fleet: Store) -> None:
    sheet = labels.kit_packing_list(fleet, "KIT-A", width=48)
    assert all(len(line) <= 48 for line in sheet.splitlines())
    assert "Packed by: " + "_" * 37 + "\n  Date: " + "_" * 14 + "\n" in sheet


def test_rental_handover_sheet_exact_layout(fleet: Store) -> None:
    rental_id = seed_rental(fleet)
    notes = "    Notes: " + "_" * 61 + "\n"
    assert labels.rental_handover_sheet(fleet, rental_id) == (
        "HANDOVER SHEET\n"
        "==============\n"
        "Rental: #1 (out)\n"
        "Customer: CUST-1 - Alpha Builders\n"
        "Reservation: #1\n"
        "Checked out: 2026-02-02T09:00:00Z\n"
        "Due: 2026-02-04T09:00:00Z\n"
        "Quoted:   280.00\n"
        "Deposit:  700.00 held\n"
        "Required: 700.00 deposit\n"
        "\n"
        "Assets\n"
        "------\n"
        "[ ] DRILL-1  Rotary drill  (SOUTH, available)\n"
        "    Rate: 40.00/day  Deposit: 200.00  Meter: 0h\n"
        "    Condition: [ ] good  [ ] damage noted\n"
        + notes
        + "[ ] GEN-1    Generator 5kW  (NORTH, available)\n"
        "    Rate: 100.00/day  Deposit: 500.00  Meter: 0h\n"
        "    Condition: [ ] good  [ ] damage noted\n" + notes + "\n"
        "Checks\n"
        "------\n"
        "[ ] Fuel / charge level noted\n"
        "[ ] Attachments and accessories counted\n"
        "[ ] Manuals and safety gear included\n"
        "[ ] Existing damage photographed or noted\n"
        "\n"
        "Handed over by: " + "_" * 29 + "  Date/time: " + "_" * 14 + "\n"
        "Received by: " + "_" * 32 + "  Date/time: " + "_" * 14 + "\n"
    )


def test_rental_handover_sheet_returned_and_narrow(fleet: Store) -> None:
    rental_id = seed_rental(fleet, returned=True)
    sheet = labels.rental_handover_sheet(fleet, rental_id, width=48)
    assert "Rental: #1 (returned)\n" in sheet
    assert "Returned: 2026-02-04T08:00:00Z\n" in sheet
    assert all(len(line) <= 48 for line in sheet.splitlines())
    assert "Handed over by: " + "_" * 32 + "\n  Date/time: " + "_" * 14 + "\n" in sheet


def test_rental_handover_sheet_refusals(fleet: Store) -> None:
    with pytest.raises(NotFoundError) as caught:
        labels.rental_handover_sheet(fleet, 999)
    assert caught.value.code == "not_found"
    for rental_id in (0, -1, True):
        with pytest.raises(ValidationError) as caught:
            labels.rental_handover_sheet(fleet, rental_id)  # type: ignore[arg-type]
        assert caught.value.code == "bad_int"
