"""Packing lists and handover sheets: the clipboard documents.

Both sheets are fixed-width plain text in the same style as the asset
labels: components and rental assets as tick-off checklists, money
figures as labelled fields, and signature rows to close. Nothing here
writes, and stored values of the wrong type are refused typed rather
than printed as a Python repr.
"""

from __future__ import annotations

from kitward import registry
from kitward.errors import NotFoundError
from kitward.labels_support import MIN_SHEET_WIDTH
from kitward.labels_support import checked_width as _checked_width
from kitward.labels_support import checklist_item as _checklist_item
from kitward.labels_support import clean as _clean
from kitward.labels_support import field as _field
from kitward.labels_support import signature_lines as _signature_lines
from kitward.labels_support import stored_int as _stored_int
from kitward.labels_support import stored_text as _stored_text
from kitward.labels_support import wrap as _wrap
from kitward.money import format_money
from kitward.store import Store
from kitward.validation import require_int

__all__ = [
    "kit_packing_list",
    "rental_handover_sheet",
]


def kit_packing_list(store: Store, kit_code: str, width: int = 72) -> str:
    """A tick-off packing list for one kit, with signature lines.

    Components are listed in code order with their home depot, followed
    by the combined daily rate and deposit of the whole kit. An empty
    kit still prints, saying so, rather than failing at the bench.
    """
    checked = _checked_width(width, minimum=MIN_SHEET_WIDTH)
    kit = registry.get_kit(store, kit_code)
    components = store.fetch_all(
        "SELECT assets.code, assets.name, assets.daily_rate_cents, "
        "assets.deposit_cents, assets.status, depots.code AS depot_code "
        "FROM kit_items "
        "JOIN assets ON assets.id = kit_items.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE kit_items.kit_id = ? ORDER BY assets.code",
        (kit["id"],),
    )
    lines = ["PACKING LIST", "=" * len("PACKING LIST")]
    kit_code = _stored_text(kit["code"], "kit code")
    lines.extend(_wrap(f"Kit: {kit_code} - {_clean(kit['name'], 'kit name')}", checked))
    lines.append(f"Components: {len(components)}")
    lines.append("")
    if components:
        codes = [_stored_text(row["code"], "asset code") for row in components]
        code_width = max(len(code) for code in codes)
        for row, code in zip(components, codes, strict=True):
            depot = _stored_text(row["depot_code"], "depot code")
            status = _stored_text(row["status"], "asset status")
            detail = f"{_clean(row['name'], 'asset name')}  ({depot}, {status})"
            lines.extend(_checklist_item(code, code_width, detail, checked))
    else:
        lines.append("  (no components)")
    lines.append("")
    rate = sum(_stored_int(row["daily_rate_cents"], "daily rate") for row in components)
    deposit = sum(_stored_int(row["deposit_cents"], "deposit") for row in components)
    lines.extend(_field("Rate:", f"{format_money(rate)}/day combined", checked))
    lines.extend(_field("Deposit:", f"{format_money(deposit)} combined", checked))
    lines.append("")
    lines.extend(_signature_lines("Packed by:", "Date:", checked))
    lines.extend(_signature_lines("Checked by:", "Date:", checked))
    return "\n".join(lines) + "\n"


def rental_handover_sheet(store: Store, rental_id: int, width: int = 72) -> str:
    """A handover sheet for one rental: assets, condition checks, signatures.

    Rates and deposits are the reservation-line snapshots the customer
    actually agreed to, alongside the deposit held at checkout. Each
    asset gets its own condition tick-boxes and notes line, then a
    shared checklist and signature rows close the sheet.
    """
    checked = _checked_width(width, minimum=MIN_SHEET_WIDTH)
    # Bounded to what SQLite can bind, so an absurd id refuses typed
    # instead of crashing the query with an overflow.
    wanted = require_int(rental_id, field="rental_id", minimum=1, maximum=2**63 - 1)
    rental = store.fetch_one(
        "SELECT rentals.*, reservations.customer_id, reservations.quoted_cents, "
        "reservations.deposit_cents AS deposit_required_cents, "
        "customers.code AS customer_code, customers.name AS customer_name "
        "FROM rentals "
        "JOIN reservations ON reservations.id = rentals.reservation_id "
        "JOIN customers ON customers.id = reservations.customer_id "
        "WHERE rentals.id = ?",
        (wanted,),
    )
    if rental is None:
        raise NotFoundError(f"rental {wanted} does not exist", code="not_found")
    assets = store.fetch_all(
        "SELECT assets.code, assets.name, assets.meter_hours, assets.status, "
        "depots.code AS depot_code, lines.daily_rate_cents, lines.deposit_cents "
        "FROM reservation_lines lines "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE lines.reservation_id = ? ORDER BY assets.code",
        (rental["reservation_id"],),
    )
    lines = ["HANDOVER SHEET", "=" * len("HANDOVER SHEET")]
    rental_ref = _stored_int(rental["id"], "rental id")
    rental_status = _stored_text(rental["status"], "rental status")
    lines.extend(_wrap(f"Rental: #{rental_ref} ({rental_status})", checked))
    customer = _stored_text(rental["customer_code"], "customer code")
    customer_name = _clean(rental["customer_name"], "customer name")
    lines.extend(_wrap(f"Customer: {customer} - {customer_name}", checked))
    reservation = _stored_int(rental["reservation_id"], "reservation id")
    lines.extend(_wrap(f"Reservation: #{reservation}", checked))
    checked_out = _stored_text(rental["checked_out_at"], "checked out at")
    lines.extend(_wrap(f"Checked out: {checked_out}", checked))
    due = _stored_text(rental["due_at"], "due at")
    lines.extend(_wrap(f"Due: {due}", checked))
    if rental["returned_at"] is not None:
        returned = _stored_text(rental["returned_at"], "returned at")
        if returned:
            lines.extend(_wrap(f"Returned: {returned}", checked))
    quoted = _stored_int(rental["quoted_cents"], "quoted amount")
    lines.extend(_field("Quoted:", format_money(quoted), checked))
    held = _stored_int(rental["deposit_held_cents"], "deposit held")
    lines.extend(_field("Deposit:", f"{format_money(held)} held", checked))
    required = _stored_int(rental["deposit_required_cents"], "deposit required")
    lines.extend(_field("Required:", f"{format_money(required)} deposit", checked))
    lines.extend(["", "Assets", "-" * len("Assets")])
    if assets:
        codes = [_stored_text(row["code"], "asset code") for row in assets]
        code_width = max(len(code) for code in codes)
        for row, code in zip(assets, codes, strict=True):
            depot = _stored_text(row["depot_code"], "depot code")
            status = _stored_text(row["status"], "asset status")
            detail = f"{_clean(row['name'], 'asset name')}  ({depot}, {status})"
            lines.extend(_checklist_item(code, code_width, detail, checked))
            rate = _stored_int(row["daily_rate_cents"], "daily rate")
            deposit = _stored_int(row["deposit_cents"], "deposit")
            meter = _stored_int(row["meter_hours"], "meter hours")
            lines.extend(
                _wrap(
                    f"Rate: {format_money(rate)}/day  "
                    f"Deposit: {format_money(deposit)}  "
                    f"Meter: {meter}h",
                    checked,
                    indent="    ",
                )
            )
            lines.append("    Condition: [ ] good  [ ] damage noted")
            lines.append(f"    Notes: {'_' * (checked - len('    Notes: '))}")
    else:
        lines.append("  (no assets)")
    lines.extend(["", "Checks", "-" * len("Checks")])
    for check in (
        "Fuel / charge level noted",
        "Attachments and accessories counted",
        "Manuals and safety gear included",
        "Existing damage photographed or noted",
    ):
        lines.extend(_wrap(check, checked, indent="[ ] "))
    lines.append("")
    lines.extend(_signature_lines("Handed over by:", "Date/time:", checked))
    lines.extend(_signature_lines("Received by:", "Date/time:", checked))
    return "\n".join(lines) + "\n"
