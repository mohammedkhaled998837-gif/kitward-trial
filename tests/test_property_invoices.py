"""Property laws for invoices, against a first-principles model."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import copy
import csv
import io
import random
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import raises_code, seed_fleet
from kitward.errors import NotFoundError, ValidationError
from kitward.invoices import build_invoice, render_invoice_csv, render_invoice_text
from kitward.store import Store
from seeders import insert_payment, insert_returned_rental

UTC = timezone.utc
ISSUED = datetime(2026, 1, 10, 9, 30, tzinfo=UTC)
KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
LABELS = dict(
    zip(KINDS, ("Rental", "Late return", "Damage", "Cleaning", "Delivery", "Other"), strict=True)
)
ASSET_CODES = ("GEN-1", "GEN-2", "DRILL-1", "SAW-1")  # first two NORTH, rest SOUTH
CUSTOMERS = {1: "CUST-1", 2: "CUST-2", 3: "CUST-BAD"}
MARKER_NOTES = (
    "deposit refund",
    "Deposit Refund: part",
    "DEPOSIT REFUNDS",
    " deposit refund",
    "deposit",
    "goodwill",
    "",
)


def snapshot(store: Store) -> tuple[int, int, int, int]:
    row = store.fetch_one(
        "SELECT (SELECT COUNT(*) FROM charges) AS c, (SELECT COUNT(*) FROM payments) AS p,"
        " (SELECT COUNT(*) FROM rentals) AS r, (SELECT COUNT(*) FROM audit_log) AS a"
    )
    assert row is not None
    return tuple(int(row[key]) for key in "cpra")  # type: ignore[return-value]


def hire(store, rental_id, customer=1, assets=(1,), held=0, due="2026-01-09T09:00:00Z"):
    out = (datetime.strptime(due, "%Y-%m-%dT%H:%M:%SZ") - timedelta(days=7)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    insert_returned_rental(
        store,
        rental_id,
        customer,
        list(assets),
        checked_out_at=out,
        due_at=due,
        deposit_held_cents=held,
    )


def add_charge(store: Store, rental_id: int, kind: str, amount: int, note: str) -> None:
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, "
        "created_at) VALUES (?, ?, ?, ?, '2026-01-05T09:00:00Z')",
        (rental_id, kind, amount, note),
    )
    store.connection.commit()


def tax_model(subtotal: int, percent: int) -> int:
    quotient, remainder = divmod(max(subtotal, 0) * percent, 100)
    return quotient + (1 if remainder >= 50 else 0)


def is_marker(note: str) -> bool:
    return note.lower().startswith("deposit refund")


def money_model(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    return f"{sign}{whole}.{part:02d}"


def test_seeded_rentals_match_first_principles_model(store: Store) -> None:
    seed_fleet(store)
    rng = random.Random(20261226)
    seen = {"negative": 0, "zero_charge": 0, "marker": 0, "ordinary": 0, "empty": 0}
    for rental_id in range(1, 41):
        customer = rng.choice((1, 2, 3))
        asset_ids = rng.sample((1, 2, 3, 4), rng.choice((0, 1, 1, 2, 3)))
        held = rng.choice((0, 1, 5000, 70000, 99999))
        hire(store, rental_id, customer, asset_ids, held)
        charges = []
        for _ in range(rng.randrange(0, 9)):
            kind = rng.choice(KINDS)
            amount = rng.choice((0, 1, -1, 99, 105, -2500, 10001, rng.randrange(-9000, 90001)))
            note = rng.choice(("", " ", "quoted", "agreed on site"))
            charges.append((kind, amount, note))
            add_charge(store, rental_id, kind, amount, note)
            seen["zero_charge"] += amount == 0
        payments = []
        for _ in range(rng.randrange(0, 7)):
            kind = rng.choice(("payment", "writeoff", "refund", "deposit"))
            amount = rng.choice((1, 500, 7777, rng.randrange(1, 60001)))
            note = rng.choice(MARKER_NOTES)
            payments.append((kind, amount, note))
            insert_payment(store, customer, rental_id, kind, amount, "2026-01-06T09:00:00Z", note)
            if kind == "refund":
                seen["marker" if is_marker(note) else "ordinary"] += 1
        tax = rng.choice((0, 1, 5, 10, 20, 33, 100))
        terms = rng.choice((0, 1, 14, 30, 365))
        offset = timezone(timedelta(hours=rng.choice((-12, -3, 0, 5, 14))))
        issued = datetime(2026, rng.randrange(1, 13), rng.randrange(1, 28), 9, 30, tzinfo=offset)
        before = snapshot(store)
        invoice = build_invoice(
            store, rental_id, tax_percent=tax, issued_at=issued, payment_terms_days=terms
        )
        assert snapshot(store) == before  # building writes nothing, audit included

        lines = []
        for kind in KINDS:
            group = [c for c in charges if c[0] == kind]
            if group:
                lines.append(
                    {
                        "kind": kind,
                        "label": LABELS[kind],
                        "count": len(group),
                        "amount_cents": sum(c[1] for c in group),
                        "notes": [c[2] for c in group if c[2]],
                    }
                )
        subtotal = sum(c[1] for c in charges)
        applied = sum(
            amount if kind in ("payment", "writeoff") else -amount
            for kind, amount, note in payments
            if kind != "deposit" and not (kind == "refund" and is_marker(note))
        )
        refunded = sum(
            amount for kind, amount, note in payments if kind == "refund" and is_marker(note)
        )
        seen["negative"] += subtotal < 0
        seen["empty"] += not charges
        utc_issued = issued.astimezone(UTC)
        assert invoice["lines"] == lines
        assert sum(line["amount_cents"] for line in lines) == subtotal
        figures = {
            "subtotal_cents": subtotal,
            "tax_cents": tax_model(subtotal, tax),
            "adjustments_cents": sum(c[1] for c in charges if c[1] < 0),
            "payments_applied_cents": applied,
            "ledger_balance_cents": subtotal - applied,
        }
        figures["total_cents"] = subtotal + figures["tax_cents"]
        figures["balance_due_cents"] = figures["total_cents"] - applied
        assert {key: invoice[key] for key in figures} == figures
        assert (
            invoice["balance_due_cents"] - invoice["ledger_balance_cents"] == figures["tax_cents"]
        )
        # invoices.py custody also reports deposit_applied_cents:
        # applied to the balance is spent, not still held. This model
        # inserts no method="deposit" payment and no applied custody
        # row, so applied is exactly 0; remaining is the still-
        # refundable part (ledger._deposit_position), floored at 0
        # when marker refunds inserted directly exceed what was held.
        assert invoice["custody"] == {
            "deposit_held_cents": held,
            "deposit_refunded_cents": refunded,
            "deposit_applied_cents": 0,
            "deposit_remaining_cents": max(held - refunded, 0),
            # Excess refunded beyond held is named, not hidden by
            # the remaining floor at zero.
            "deposit_over_refunded_cents": max(refunded - held, 0),
        }
        assert invoice["invoice_number"] == f"INV-{utc_issued.year}-{rental_id:06d}"
        assert invoice["issued_at"] == utc_issued.strftime("%Y-%m-%dT%H:%M:%SZ")
        due = datetime(2026, 1, 9, 9, tzinfo=UTC) + timedelta(days=terms)
        assert invoice["due_date"] == due.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert invoice["customer"]["code"] == CUSTOMERS[customer]
        assert [a["code"] for a in invoice["assets"]] == sorted(
            ASSET_CODES[a - 1] for a in asset_ids
        )
        assert [d["code"] for d in invoice["depots"]] == sorted(
            {"NORTH" if a < 3 else "SOUTH" for a in asset_ids}
        )
        assert invoice["status"] == "returned"
    assert all(count > 0 for count in seen.values()), seen


def test_tax_law_boundaries_and_monotonicity(store: Store) -> None:
    seed_fleet(store)
    hire(store, 1)
    add_charge(store, 1, "rental", 0, "")
    subtotals = (-10001, -1, 0, 1, 49, 50, 51, 99, 100, 101, 105, 115, 150, 9999, 10001)
    for subtotal in subtotals:
        store.connection.execute(
            "UPDATE charges SET amount_cents = ? WHERE rental_id = 1", (subtotal,)
        )
        store.connection.commit()
        percents = (0, 1, 5, 10, 33, 50, 99, 100)
        built = [build_invoice(store, 1, tax_percent=p, issued_at=ISSUED) for p in percents]
        taxes = [invoice["tax_cents"] for invoice in built]
        assert taxes == [tax_model(subtotal, p) for p in percents]
        assert all(
            i["total_cents"] == subtotal + i["tax_cents"] == i["balance_due_cents"] for i in built
        )
        assert taxes == sorted(taxes)  # never falls as the rate rises
        if subtotal <= 0:
            assert taxes == [0] * 8  # no tax, and no tax credit, on a credit balance
        else:
            assert taxes[0] == 0 and taxes[-1] == subtotal
    # Exact halves above round away from zero; 49 at 1% is under a half.


def test_number_due_date_and_revision_law(store: Store) -> None:
    seed_fleet(store)
    hire(store, 7, due="2028-02-28T08:00:00Z")
    add_charge(store, 7, "rental", 10000, "")
    # The number's year is the UTC issued year, not the local one.
    east = build_invoice(
        store, 7, issued_at=datetime(2027, 1, 1, 0, 30, tzinfo=timezone(timedelta(hours=14)))
    )
    west = build_invoice(
        store, 7, issued_at=datetime(2026, 12, 31, 23, 30, tzinfo=timezone(timedelta(hours=-12)))
    )
    assert east["invoice_number"] + east["issued_at"] == "INV-2026-0000072026-12-31T10:30:00Z"
    assert west["invoice_number"] + west["issued_at"] == "INV-2027-0000072027-01-01T11:30:00Z"
    # Due date counts from the rental's due instant, leap day included.
    for terms in (0, 1, 2, 365):
        invoice = build_invoice(
            store, 7, issued_at=datetime(2030, 6, 1, tzinfo=UTC), payment_terms_days=terms
        )
        due = datetime(2028, 2, 28, 8, tzinfo=UTC) + timedelta(days=terms)
        assert invoice["due_date"] == due.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert invoice["due_date"] == "2029-02-27T08:00:00Z"
    first = build_invoice(store, 7, tax_percent=10, issued_at=ISSUED)
    assert first == build_invoice(store, 7, tax_percent=10, issued_at=ISSUED)
    add_charge(store, 7, "late", 2500, "")
    insert_payment(store, 1, 7, "payment", 5000, "2026-01-06T09:00:00Z")
    revised = build_invoice(store, 7, tax_percent=10, issued_at=ISSUED)
    assert revised["invoice_number"] == first["invoice_number"]  # revised, not new
    figures = ("subtotal_cents", "tax_cents", "balance_due_cents")
    assert [revised[key] for key in figures] == [12500, 1250, 8750]
    # Ids past six digits are not truncated.
    hire(store, 1234567)
    assert build_invoice(store, 1234567, issued_at=ISSUED)["invoice_number"] == ("INV-2026-1234567")


def test_grouping_notes_and_custody_marker_law(store: Store) -> None:
    seed_fleet(store)
    # Lines hired south-first still list assets by code, depots once each.
    hire(store, 1, assets=(4, 2, 3, 1), held=1000)
    charges = zip(
        ("other", "rental", "damage", "rental", "other", "late"),
        (-300, 10000, 0, 1, 100, -50),
        ("goodwill", "", " ", "extra day", "", "waived"),
        strict=True,
    )
    for kind, amount, note in charges:
        add_charge(store, 1, kind, amount, note)
    # Marker matrix: prefix, case-insensitive; a leading space or a
    # bare "deposit" is an ordinary refund and settles charges.
    refunds = zip((100, 200, 400, 800, 1600, 3200), MARKER_NOTES[:6], strict=True)
    for amount, note in refunds:
        insert_payment(store, 1, 1, "refund", amount, "2026-01-06T09:00:00Z", note)
    for customer, kind, amount in (
        (1, "deposit", 6400),
        (2, "payment", 12800),
        (1, "writeoff", 25600),
    ):  # other payer still settles
        insert_payment(store, customer, 1, kind, amount, "2026-01-06T09:00:00Z")
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) "
        "VALUES (1, NULL, 'payment', 999999, '2026-01-06T09:00:00Z')"
    )
    store.connection.commit()
    invoice = build_invoice(store, 1, issued_at=ISSUED)
    assert [
        (line["kind"], line["count"], line["amount_cents"], line["notes"])
        for line in invoice["lines"]
    ] == [
        ("rental", 2, 10001, ["extra day"]),
        ("late", 1, -50, ["waived"]),
        ("damage", 1, 0, [" "]),  # zero lines and whitespace notes are shown
        ("other", 2, -200, ["goodwill"]),
    ]  # a net-credit kind is shown, not hidden
    assert invoice["payments_applied_cents"] == 12800 + 25600 - (800 + 1600 + 3200)
    # deposit_applied_cents is part of custody (invoices.py): the
    # kind="deposit" row is custody held, not applied to the balance,
    # so applied stays 0 here.
    assert invoice["custody"] == {
        "deposit_held_cents": 1000,
        "deposit_refunded_cents": 700,
        "deposit_applied_cents": 0,
        "deposit_remaining_cents": 300,
        "deposit_over_refunded_cents": 0,
    }
    assert [a["code"] for a in invoice["assets"]] == ["DRILL-1", "GEN-1", "GEN-2", "SAW-1"]
    assert [d["code"] for d in invoice["depots"]] == ["NORTH", "SOUTH"]
    # Custody over-refunded by direct rows: remaining is the still-
    # refundable part (ledger._deposit_position), floored at 0, while
    # refunded still reports the full 500 handed back. A line-less,
    # chargeless rental still invoices at zero.
    hire(store, 2, assets=(), held=100)
    insert_payment(store, 1, 2, "refund", 500, "2026-01-06T09:00:00Z", "deposit refund")
    empty = build_invoice(store, 2, tax_percent=20, issued_at=ISSUED)
    assert empty["lines"] == [] and empty["assets"] == [] and empty["depots"] == []
    assert (empty["subtotal_cents"], empty["tax_cents"], empty["total_cents"]) == (0, 0, 0)
    assert empty["custody"]["deposit_refunded_cents"] == 500
    assert empty["custody"]["deposit_remaining_cents"] == 0
    assert empty["custody"]["deposit_over_refunded_cents"] == 400


def test_validation_precedence_and_hostile_inputs(store: Store) -> None:
    seed_fleet(store)
    hire(store, 1)
    before = snapshot(store)
    naive = datetime(2026, 1, 10, 9, 30)
    # Stacked faults pin the order: rental id, tax, terms, issued, existence.
    stacked = (
        ({"rental_id": 0, "tax_percent": 101}, "bad_int", "rental_id"),
        ({"rental_id": 1, "tax_percent": 101, "payment_terms_days": 366}, "bad_int", "tax_percent"),
        (
            {"rental_id": 1, "payment_terms_days": 366, "issued_at": naive},
            "bad_int",
            "payment_terms_days",
        ),
        ({"rental_id": 404, "issued_at": naive}, "bad_time", "issued_at"),
        ({"rental_id": 404, "tax_percent": -1}, "bad_int", "tax_percent"),
    )
    for kwargs, code, field in stacked:
        rental_id = kwargs.pop("rental_id")
        with raises_code(ValidationError, code) as caught:
            build_invoice(store, rental_id, **kwargs)
        assert field in str(caught.value)
    bad_calls = [(bad, {}) for bad in (0, -1, True, 1.5, "7", None, 2**63, 10**5000)]
    bad_calls += [
        (1, {field: bad})
        for field, values in (
            ("tax_percent", (-1, 101, True, 2.5, "10", 10**5000)),
            ("payment_terms_days", (-1, 366, False, 1.5, "14", 10**5000)),
        )
        for bad in values
    ]
    for rental_id, kwargs in bad_calls:
        with raises_code(ValidationError, "bad_int") as caught:
            build_invoice(store, rental_id, issued_at=ISSUED, **kwargs)
        assert len(str(caught.value)) < 200  # absurd values are never rendered
    for bad_issued in [naive, "2026-01-10", 20260110, ISSUED.replace(microsecond=1)]:
        with raises_code(ValidationError, "bad_time"):
            build_invoice(store, 1, issued_at=bad_issued)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "not_found"):
        build_invoice(store, 2**63 - 1, issued_at=ISSUED)
    assert snapshot(store) == before
    # Boundaries are admitted exactly.
    edge = build_invoice(store, 1, tax_percent=100, issued_at=ISSUED, payment_terms_days=365)
    assert edge["tax_percent"] == 100 and edge["payment_terms_days"] == 365
    assert (
        build_invoice(store, 1, issued_at=ISSUED, payment_terms_days=0)["due_date"]
        == "2026-01-09T09:00:00Z"
    )


def test_renderers_parse_back_exactly(store: Store) -> None:
    seed_fleet(store)
    hire(store, 1, assets=(1, 3), held=70000)
    long_note = " ".join(["settlement"] * 30)
    add_charge(store, 1, "rental", 10001, long_note)
    add_charge(store, 1, "damage", -1500, "x" * 200)
    insert_payment(store, 1, 1, "payment", 5000, "2026-01-06T09:00:00Z")
    insert_payment(store, 1, 1, "refund", 20000, "2026-01-06T09:00:00Z", "deposit refund")
    invoice = build_invoice(store, 1, tax_percent=10, issued_at=ISSUED)
    text = render_invoice_text(invoice)
    rows = text.splitlines()
    assert all(len(row) <= 72 for row in rows)
    expected = {
        "Rental": 10001,
        "Damage": -1500,
        "Subtotal": 8501,
        "Tax (10%)": 850,
        "Total": 9351,
        "Payments applied": -5000,
        "Balance due": 4351,
        "Deposit held": 70000,
        "Deposit refunded": -20000,
        "Deposit remaining": 50000,
    }
    amounts = {}
    for label in expected:
        prefix = f"  {label}" if label.startswith("Deposit") else label
        row = next(r for r in rows if r.startswith(prefix) and len(r) == 72)
        amounts[label] = row[56:].strip()
    assert amounts == {label: money_model(cents) for label, cents in expected.items()}
    # Wrapped notes keep every word, indented, inside the width.
    note_rows = [r for r in rows if r.startswith("    ")]
    assert " ".join(r.strip() for r in note_rows if "settlement" in r) == long_note
    assert "".join(r.strip() for r in note_rows if set(r.strip()) == {"x"}) == "x" * 200
    assert "Depots" in rows and "  Generator 5kW" not in rows
    assert "  GEN-1  Generator 5kW" in rows and "  DRILL-1  Rotary drill" in rows

    parsed = list(csv.DictReader(io.StringIO(render_invoice_csv(invoice))))
    rows_expected = [("charge", "rental", 10001), ("charge", "damage", -1500)]
    rows_expected += [
        ("total", kind, cents)
        for kind, cents in (
            ("subtotal", 8501),
            ("tax", 850),
            ("total", 9351),
            ("payments_applied", -5000),
            ("balance_due", 4351),
        )
    ]
    rows_expected += [
        ("custody", kind, cents)
        for kind, cents in (
            ("deposit_held", 70000),
            ("deposit_refunded", -20000),
            ("deposit_remaining", 50000),
        )
    ]
    assert [(r["section"], r["kind"], int(r["amount_cents"])) for r in parsed] == rows_expected
    assert [r["amount"] for r in parsed] == [money_model(c) for _, _, c in rows_expected]
    charges = sum(int(r["amount_cents"]) for r in parsed if r["section"] == "charge")
    assert charges == invoice["subtotal_cents"]
    # Formula-leading descriptions are neutralised, safe ones untouched.
    for label in ("=2+5", "+2+5", "-2+5", "@SUM(A1)", " =2+5", "\t=2+5", "Rental"):
        rendered = label if label == "Rental" else f"'{label}"
        mutated = copy.deepcopy(invoice)
        mutated["lines"][0]["label"] = label
        first = next(csv.DictReader(io.StringIO(render_invoice_csv(mutated))))
        assert first["description"] == rendered
    # Stored text cannot forge rows or drive the terminal.
    store.connection.execute(
        "UPDATE customers SET name = ?, contact = ? WHERE id = 1",
        ("Alpha\nBalance due 0.00", "ops\x1b[2J@example"),
    )
    store.connection.commit()
    forged = render_invoice_text(build_invoice(store, 1, tax_percent=10, issued_at=ISSUED))
    assert "\x1b" not in forged
    assert forged.count(f"{'Balance due':<56}{'43.51':>16}") == 1
    assert "  Alpha Balance due 0.00 (CUST-1)" in forged.splitlines()


def test_malformed_invoice_matrix(store: Store) -> None:
    seed_fleet(store)
    hire(store, 1, held=1000)
    add_charge(store, 1, "rental", 10000, "quoted")
    base = build_invoice(store, 1, tax_percent=10, issued_at=ISSUED)
    mutations: list[Any] = [None, [], "invoice", 7, True]
    required = (  # noqa: SIM905 -- compact field list
        "invoice_number issued_at due_date customer depots assets lines subtotal_cents "
        "tax_percent tax_cents total_cents payments_applied_cents balance_due_cents custody"
    ).split()
    for key in required:  # every required field, removed one at a time
        broken = copy.deepcopy(base)
        del broken[key]
        mutations.append(broken)
    # Wrong-typed scalars and nested shapes, addressed by path.
    # due_date=None is not malformed: payment terms have no default
    # (README invoice terms), so build_invoice leaves due_date None
    # until the shop sets terms; only a wrong type (7) refuses.
    deep = [((key,), bad) for key in required[:2] for bad in (7, None)]
    deep += [(("due_date",), 7)]
    deep += [((key,), bad) for key in required[7:13] for bad in (True, "11.00", 10**5000)]
    deep += [
        (("customer",), {}),
        (("customer",), {"code": "CUST-1"}),
        (("customer", "contact"), 7),
        (("depots",), "NORTH"),
        (("depots",), [{"code": "NORTH"}]),
        (("depots", 0, "address"), 7),
        (("assets",), [{"name": "Generator 5kW"}]),
        (("lines",), "rental"),
        (("lines",), [{"kind": "rental"}]),
        (("lines", 0, "kind"), 7),
        (("lines", 0, "label"), None),
        (("lines", 0, "amount_cents"), True),
        (("lines", 0, "amount_cents"), 10**5000),
        (("lines", 0, "notes"), "quoted"),
        (("lines", 0, "notes"), [7]),
        (("custody",), {}),
        (("custody", "deposit_held_cents"), "10.00"),
        (("custody", "deposit_refunded_cents"), False),
        (("custody", "deposit_remaining_cents"), 10**5000),
    ]
    for path, bad in deep:
        broken = copy.deepcopy(base)
        target = broken
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = bad
        mutations.append(broken)
    for broken in mutations:
        for render in (render_invoice_text, render_invoice_csv):
            with raises_code(ValidationError, "bad_invoice"):
                render(broken)
    # The document build_invoice returns carries fields beyond the
    # renderers' required set; extra fields never refuse a render.
    # Terms not set yet: due_date None renders instead of refusing
    # (README: tax percent and payment terms have no default).
    unset_terms = copy.deepcopy(base)
    unset_terms["due_date"] = None
    assert render_invoice_text(unset_terms).startswith("INVOICE\n")
    assert render_invoice_csv(unset_terms).startswith("section,kind,description")
    enriched = copy.deepcopy(base)
    enriched["internal_note"] = "anything"
    assert render_invoice_text(enriched).startswith("INVOICE\n")
    assert render_invoice_csv(enriched).startswith("section,kind,description")
    with pytest.raises(ValidationError):
        render_invoice_text({})
