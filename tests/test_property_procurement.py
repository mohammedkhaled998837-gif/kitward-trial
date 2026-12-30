"""Property tests for procurement: order matrix, seeded money and summary
projections, chunked receiving, poisoned receipts, validation precedence,
lead-time expected dates, and vendor email and lifecycle laws."""

# ruff: noqa: S311,E731,SIM905 -- seeded cases; short wrappers and packed tables

import random
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import OffsetlessTz, audit_count, raises_code
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.ledger import MAX_AMOUNT_CENTS
from kitward.procurement import PURCHASE_ORDER_STATUSES as STATUSES
from kitward.procurement import cancel_purchase_order as cancel_po
from kitward.procurement import create_purchase_order as create_po
from kitward.procurement import get_purchase_order as get_po
from kitward.procurement import list_purchase_orders as list_po
from kitward.procurement import place_purchase_order as place_po
from kitward.procurement import purchase_order_summary as po_summary
from kitward.receiving import receive_purchase_order as receive_po
from kitward.registry import add_asset, add_category, add_depot, get_asset
from kitward.store import Store
from kitward.vendors import create_vendor, deactivate_vendor, get_vendor, list_vendors

ACTOR, UTC = "tester", timezone.utc
ORDERED = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)
ERRORS: dict[str, type[Exception]] = {}
for _codes, _error in [
    (("duplicate_code", "over_receipt"), ConflictError),
    (("vendor_inactive", "depot_inactive", "bad_transition"), StateError),
    (
        (
            "not_found",
            "vendor_not_found",
            "category_not_found",
            "depot_not_found",
            "line_not_found",
        ),
        NotFoundError,
    ),
]:
    ERRORS.update(dict.fromkeys(_codes, _error))
vendor = lambda store, code, name="Co", **over: create_vendor(store, ACTOR, code, name, **over)
place = lambda store, po_id, **over: place_po(store, ACTOR, po_id, **over)
cancel = lambda store, po_id, **over: cancel_po(store, ACTOR, po_id, **over)
receive = lambda store, po_id, rows, depot="MAIN": receive_po(store, ACTOR, po_id, rows, depot)
line = lambda c="GEN", quantity=2, cost=1000, **over: {
    **dict(category_code=c, description=f"{c} unit", quantity=quantity, unit_cost_cents=cost),
    **over,
}
receipt = lambda line_id, codes, **over: {
    **dict(
        line_id=line_id,
        quantity=len(codes),
        asset_codes=codes,
        daily_rate_cents=12000,
        deposit_cents=50000,
    ),
    **over,
}
make_order = lambda store, code="ACME", lines=None, **over: create_po(
    store, ACTOR, code, [line()] if lines is None else lines, **over
)


@pytest.fixture()
def seeded(store: Store) -> Store:
    add_depot(store, ACTOR, "MAIN", "Main depot")
    add_depot(store, ACTOR, "SIDE", "Side depot")
    store.connection.execute("UPDATE depots SET active = 0 WHERE code = 'SIDE'")
    for code in ("GEN", "DRILL", "PUMP"):
        add_category(store, ACTOR, code, f"{code} category")
    vendor(store, "ACME", "Acme Plant", lead_time_days=14)
    vendor(store, "BETA", "Beta Tools")
    return store


def snapshot(store: Store) -> tuple[Any, ...]:
    """Every table a procurement verb may write, in row order."""
    tables = (
        "vendors depots categories purchase_orders purchase_order_lines assets audit_log".split()
    )
    return tuple(tuple(store.fetch_all(f"SELECT * FROM {t} ORDER BY id")) for t in tables)  # noqa: S608


def refuses(store: Store, code: str, call: Any) -> None:
    """One typed refusal that writes nothing at all."""
    before = snapshot(store)
    with raises_code(ERRORS.get(code, ValidationError), code):
        call()
    assert snapshot(store) == before


def refuse_all(store: Store, cases: list[tuple[str, Any]]) -> None:
    for code, call in cases:
        refuses(store, code, call)


def order_in_status(store: Store, status: str, tag: str) -> dict[str, Any]:
    order = make_order(store)
    po_id, line_id = int(order["id"]), int(order["lines"][0]["id"])
    if status == "draft":
        return order
    if status == "cancelled":
        return cancel(store, po_id)
    place(store, po_id, ordered_at=ORDERED)
    if status == "placed":
        return get_po(store, po_id)
    receive(store, po_id, [receipt(line_id, [f"{tag}-1"])])
    if status == "partially_received":
        return get_po(store, po_id)
    return receive(store, po_id, [receipt(line_id, [f"{tag}-2"])])


def test_status_by_verb_matrix(seeded: Store) -> None:
    admitted = (
        "draft:place draft:cancel placed:cancel placed:receive partially_received:receive".split()
    )
    verbs = {
        "place": lambda o, tag: place(seeded, int(o["id"]), ordered_at=ORDERED),
        "cancel": lambda o, tag: cancel(seeded, int(o["id"]), reason="stop"),
        "receive": lambda o, tag: receive(
            seeded, int(o["id"]), [receipt(int(o["lines"][0]["id"]), [f"{tag}-X"])]
        ),
    }
    seen = 0
    for index, status in enumerate(STATUSES):
        for verb, act in verbs.items():
            tag = f"M{index}{verb[:2].upper()}"
            order = order_in_status(seeded, status, tag)
            assert order["status"] == status
            if f"{status}:{verb}" in admitted:
                result = act(order, tag)
                expected = {"place": "placed", "cancel": "cancelled"}.get(
                    verb, "received" if status == "partially_received" else "partially_received"
                )
                assert result["status"] == expected
                assert get_po(seeded, int(order["id"]))["status"] == result["status"]
                seen += 1
            else:
                refuses(seeded, "bad_transition", lambda a=act, o=order, t=tag: a(o, t))
    assert seen == 5


def test_seeded_population_money_summary_and_filters(seeded: Store) -> None:
    rng = random.Random(20261226)
    pick, rr = rng.choice, rng.randrange
    vendors = [f"V{i}" for i in range(4)]
    for code in vendors:
        vendor(seeded, code, lead_time_days=rr(30))
    model: list[tuple[Any, ...]] = []  # id, vendor, status, total, received, outstanding
    cats, costs = ["GEN", "DRILL", "PUMP"], [0, 1, 99, 1000, 40050, 250000]
    for index in range(36):
        status = STATUSES[index % len(STATUSES)]
        lines = [line(pick(cats), rr(1, 5), pick(costs)) for _ in range(rr(1, 4))]
        if status == "partially_received":
            lines[0]["quantity"] = max(2, int(lines[0]["quantity"]))
        order = make_order(seeded, vendors[index % 4], lines)
        po_id, received_qty = int(order["id"]), [0] * len(lines)
        if status == "cancelled":
            if index % 2:
                place(seeded, po_id, ordered_at=ORDERED)
            cancel(seeded, po_id)
        elif status != "draft":
            place(seeded, po_id, ordered_at=ORDERED)
            quantities = [int(e["quantity"]) for e in lines]
            received_qty = [{"placed": 0, "received": q}.get(status, rr(q + 1)) for q in quantities]
            if status == "partially_received" and not 0 < sum(received_qty) < sum(quantities):
                received_qty = [1] + [0] * (len(lines) - 1)
            entries = []
            for pos, count in enumerate(received_qty):
                if count:
                    codes = [f"A{index}-{pos}-{n}" for n in range(count)]
                    entries.append(receipt(int(order["lines"][pos]["id"]), codes))
            if entries:
                receive(seeded, po_id, entries)
        total = sum(e["quantity"] * e["unit_cost_cents"] for e in lines)
        received = sum(c * e["unit_cost_cents"] for c, e in zip(received_qty, lines, strict=True))
        outstanding = total - received if status in ("placed", "partially_received") else 0
        model.append((po_id, vendors[index % 4], status, total, received, outstanding))
    before = snapshot(seeded)
    keys = ["id", "vendor_code", "status", "total_cents", "received_cents", "outstanding_cents"]
    assert [tuple(o[k] for k in keys) for o in list_po(seeded)] == model
    for vc in [None, *vendors]:
        for st in [None, *STATUSES]:
            assert [o["id"] for o in list_po(seeded, vendor_code=vc, status=st)] == [
                m[0] for m in model if vc in (None, m[1]) and st in (None, m[2])
            ]
    s = po_summary(seeded)
    assert s["total_orders"] == len(model)
    for status in STATUSES:
        r = [m for m in model if m[2] == status]
        assert tuple(s["by_status"][status].values()) == (
            len(r),
            sum(m[3] for m in r),
            sum(m[4] for m in r),
            sum(m[5] for m in r),
        )
    for entry, code in zip(s["by_vendor"], vendors, strict=True):
        r = [m for m in model if m[1] == code]
        committed = sum(m[3] for m in r if m[2] in ("placed", "partially_received", "received"))
        assert tuple(entry.values()) == (
            code,
            len(r),
            committed,
            sum(m[4] for m in r),
            sum(m[5] for m in r),
        )
    assert (s["committed_cents"], s["received_cents"], s["outstanding_cents"]) == (
        sum(m[3] for m in model if m[2] in ("placed", "partially_received", "received")),
        sum(m[4] for m in model),
        sum(m[5] for m in model),
    )
    assert snapshot(seeded) == before  # every read above wrote nothing


def test_chunked_receiving_creates_exact_assets(seeded: Store) -> None:
    specs = [("GEN", 3, 250000), ("DRILL", 2, 40050), ("PUMP", 4, 999)]
    fields = (
        "status depot_code category_code name daily_rate_cents deposit_cents replacement_cents"
    ).split()
    order = make_order(seeded, lines=[line(c, q, cost) for c, q, cost in specs])
    po_id = int(order["id"])
    place(seeded, po_id, ordered_at=ORDERED)
    line_ids = [int(entry["id"]) for entry in order["lines"]]
    over = lambda: receive(seeded, po_id, [receipt(line_ids[0], ["X-1", "X-2", "X-3", "X-4"])])
    refuses(seeded, "over_receipt", over)
    received_qty, serial = [0, 0, 0], 0
    for step, (pos, count) in enumerate([(0, 1), (2, 2), (1, 1), (0, 2), (2, 1), (1, 1), (2, 1)]):
        codes = [f"U{serial + n}" for n in range(count)]
        serial += count
        explicit = step % 2 == 0
        extra = {"name": f"Named {step}", "replacement_cents": 777} if explicit else {}
        entry = receipt(
            line_ids[pos], codes, daily_rate_cents=1000 + step, deposit_cents=2000 + step, **extra
        )
        audits = audit_count(seeded)
        result = receive(seeded, po_id, [entry])
        received_qty[pos] += count
        complete = received_qty == [q for _, q, _ in specs]
        assert result["status"] == ("received" if complete else "partially_received")
        assert result["received_asset_codes"] == codes
        assert [e["received_quantity"] for e in result["lines"]] == received_qty
        assert result["received_cents"] == sum(received_qty[i] * specs[i][2] for i in range(3))
        assert result["outstanding_cents"] == result["total_cents"] - result["received_cents"]
        assert audit_count(seeded) == audits + count + 1
        name = f"Named {step}" if explicit else f"{specs[pos][0]} unit"
        expected = (
            "available",
            "MAIN",
            specs[pos][0],
            name,
            1000 + step,
            2000 + step,
            777 if explicit else specs[pos][2],
        )
        for code in codes:
            assert tuple(get_asset(seeded, code)[f] for f in fields) == expected
    assert serial == 9
    extra = lambda: receive(seeded, po_id, [receipt(line_ids[0], ["U-EXTRA"])])
    refuses(seeded, "bad_transition", extra)


def test_poisoned_receipts_land_nothing_and_precedence(seeded: Store) -> None:
    add_asset(seeded, ACTOR, "EXIST", "Existing", "GEN", "MAIN", 100, 100, 100)
    order = make_order(seeded, lines=[line("GEN", 2), line("DRILL", 2)])
    po_id = int(order["id"])
    place(seeded, po_id, ordered_at=ORDERED)
    first, second = (int(entry["id"]) for entry in order["lines"])
    valid = receipt(first, ["NEW-1"])
    attempt = lambda entries, depot="MAIN", target=None: receive(
        seeded, po_id if target is None else target, entries, depot
    )
    poisons = [
        (receipt(second, ["N-1", "N-2", "N-3"]), "over_receipt"),
        (receipt(second, ["EXIST"]), "duplicate_code"),
        (receipt(second, ["NEW-1"]), "duplicate_code"),
        (receipt(999999, ["N-1"]), "line_not_found"),
        (receipt(first, ["N-2"]), "duplicate_receipt_line"),
        (receipt(second, ["N-1"], quantity=2), "asset_code_count"),
        (receipt(second, ["N-1"], quantity=True), "bad_int"),
        (receipt(second, ["N-1"], daily_rate_cents=-1), "bad_money"),
        (receipt(second, ["N-1"], deposit_cents=10**5000), "bad_money"),
        (receipt(second, ["bad code!"]), "bad_code"),
        (receipt(second, ["N-1"], name="x" * 201), "too_long"),
        ({**receipt(second, ["N-1"]), "discount": 5}, "unknown_field"),
        ({"line_id": second}, "missing_field"),
    ]
    for entry, code in poisons:
        refuses(seeded, code, lambda e=entry: attempt([valid, e]))
    for depot, code in (
        ("NOPE", "depot_not_found"),
        ("SIDE", "depot_inactive"),
        ("bad depot!", "bad_code"),
    ):
        refuses(seeded, code, lambda d=depot: attempt([valid], d))
    draft_id = int(make_order(seeded)["id"])
    over, foreign = receipt(second, ["N-1", "N-2", "N-3"]), receipt(999999, ["F-1"])
    refuse_all(
        seeded,
        [
            ("blank", lambda: receive_po(seeded, " ", 0, [], "MAIN")),
            ("bad_int", lambda: receive_po(seeded, ACTOR, True, [], "MAIN")),
            ("empty_receipt", lambda: attempt([], "bad depot!")),
            ("too_many_receipts", lambda: attempt([valid] * 1001)),
            ("not_found", lambda: attempt([valid], "NOPE", 999999)),
            ("bad_transition", lambda: attempt([valid], "NOPE", draft_id)),
            ("depot_inactive", lambda: attempt([foreign], "SIDE")),
            ("line_not_found", lambda: attempt([foreign, over])),
            ("over_receipt", lambda: attempt([over, receipt(999999, ["N-4"])])),
        ],
    )
    current = get_po(seeded, po_id)
    assert current["status"] == "placed"
    assert [entry["received_quantity"] for entry in current["lines"]] == [0, 0]


def test_create_place_cancel_validation_precedence(seeded: Store) -> None:
    vendor(seeded, "INACT", "Inactive Co")
    deactivate_vendor(seeded, ACTOR, "INACT")
    good = line()
    cases: list[tuple[str, Any]] = [
        ("empty_lines", lambda: make_order(seeded, lines=[])),
        ("blank", lambda: create_po(seeded, " ", "ACME", [])),
        ("too_many_lines", lambda: create_po(seeded, ACTOR, "NOPE", [good] * 1001)),
        ("bad_record", lambda: make_order(seeded, lines=["nope"])),
        ("unknown_field", lambda: make_order(seeded, lines=[{**good, 7: "x"}])),
        (
            "unknown_field",
            lambda: make_order(seeded, lines=[{"category_code": "GEN", "discount": 1}]),
        ),
        ("missing_field", lambda: make_order(seeded, lines=[{"category_code": "GEN"}])),
        ("bad_code", lambda: make_order(seeded, lines=[line("bad code!", description="")])),
        ("blank", lambda: make_order(seeded, lines=[line(description=" ", quantity=0)])),
        ("too_long", lambda: make_order(seeded, lines=[line(description="x" * 201)])),
        ("bad_time", lambda: make_order(seeded, expected_at=datetime(2026, 2, 1), note=7)),
        ("bad_text", lambda: make_order(seeded, note=7)),
        ("too_long", lambda: make_order(seeded, note="x" * 501)),
        ("vendor_not_found", lambda: create_po(seeded, ACTOR, "NOPE", [line("NOPE")])),
        ("vendor_inactive", lambda: create_po(seeded, ACTOR, "INACT", [line("NOPE")])),
        ("category_not_found", lambda: make_order(seeded, lines=[good, line("NOPE")])),
        ("blank", lambda: place_po(seeded, " ", 0)),
        ("bad_int", lambda: place_po(seeded, ACTOR, 10**5000, ordered_at=datetime(2026, 1, 1))),
        ("bad_time", lambda: place_po(seeded, ACTOR, 999999, ordered_at=datetime(2026, 1, 1))),
        ("not_found", lambda: place(seeded, 999999, ordered_at=ORDERED)),
        ("bad_text", lambda: cancel(seeded, 999999, reason=7)),
        ("not_found", lambda: cancel(seeded, 999999)),
        ("bad_int", lambda: get_po(seeded, 2**63)),
        ("bad_choice", lambda: list_po(seeded, status=10**5000)),
        ("vendor_not_found", lambda: list_po(seeded, vendor_code="NOPE", status="shipped")),
    ]
    for qty in (0, 100001, True, 10**5000):
        cases.append(("bad_int", lambda q=qty: make_order(seeded, lines=[line(quantity=q)])))
    for cost in (-1, MAX_AMOUNT_CENTS + 1, 10**5000):
        cases.append(("bad_money", lambda c=cost: make_order(seeded, lines=[line(cost=c)])))
    moments = [
        datetime(2026, 2, 1, tzinfo=OffsetlessTz()),
        datetime(2026, 2, 1, 0, 0, 0, 1, tzinfo=UTC),
    ]
    for moment in moments:
        cases.append(("bad_time", lambda m=moment: make_order(seeded, expected_at=m)))
    refuse_all(seeded, cases)
    # Boundaries admitted exactly, whitespace stripped, tuple lines accepted.
    order = create_po(
        seeded,
        f" {ACTOR} ",
        " ACME ",
        (line(" GEN ", 1, MAX_AMOUNT_CENTS, description="  " + "x" * 200 + "  "),),
        note="  urgent  ",
    )
    assert (order["total_cents"], order["lines"][0]["description"], order["note"]) == (
        MAX_AMOUNT_CENTS,
        "x" * 200,
        "urgent",
    )
    cancelled = cancel(seeded, int(order["id"]), reason="  frozen  ")
    assert cancelled["note"] == "urgent (cancelled: frozen)"
    # Vendor inactivity is judged before the order's own transition.
    vendor(seeded, "GONE", "Gone Co")
    gone_id = int(make_order(seeded, "GONE")["id"])
    deactivate_vendor(seeded, ACTOR, "GONE")
    refuses(seeded, "vendor_inactive", lambda: place(seeded, gone_id, ordered_at=ORDERED))
    cancel(seeded, gone_id)
    refuses(seeded, "vendor_inactive", lambda: place(seeded, gone_id, ordered_at=ORDERED))
    bare_id = int(make_order(seeded, "BETA")["id"])
    assert cancel(seeded, bare_id, reason="   ")["note"] == ""


def test_lead_time_and_expected_date_law(seeded: Store) -> None:
    offsets = [timezone(timedelta(minutes=m)) for m in (330, -210, 0, 840)]
    for lead, offset in zip((0, 1, 14, 3650), offsets, strict=True):
        vendor(seeded, f"L{lead}", lead_time_days=lead)
        order = make_order(seeded, f"L{lead}")
        ordered = datetime(2026, 3, 10, 12, 0, tzinfo=offset)
        placed = place(seeded, int(order["id"]), ordered_at=ordered)
        assert placed["ordered_at"] == ordered.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        due = ordered.astimezone(UTC) + timedelta(days=lead)
        assert placed["expected_at"] == (None if lead == 0 else due.strftime("%Y-%m-%dT%H:%M:%SZ"))
    # An explicit expected date is kept, stored in UTC, and may equal ordered.
    explicit = make_order(seeded, expected_at=datetime(2026, 1, 1, 14, 30, tzinfo=offsets[0]))
    placed = place(seeded, int(explicit["id"]), ordered_at=ORDERED)
    assert placed["expected_at"] == "2026-01-01T09:00:00Z"
    early_id = int(make_order(seeded, expected_at=ORDERED - timedelta(seconds=1))["id"])
    refuses(seeded, "bad_time", lambda: place(seeded, early_id, ordered_at=ORDERED))
    assert get_po(seeded, early_id)["status"] == "draft"
    # No lead time means no expected date even at the representable edge.
    edge_id = int(make_order(seeded, "BETA")["id"])
    placed = place(seeded, edge_id, ordered_at=datetime(9999, 12, 31, tzinfo=UTC))
    assert placed["expected_at"] is None


def test_vendor_email_lead_and_lifecycle_law(seeded: Store) -> None:
    valid = "ops@localhost first.last+tag@sub.example.co a@b OPS@ACME.EXAMPLE".split()
    valid.append("x" * 100 + "@" + "y" * 99)
    for index, email in enumerate(valid):
        assert vendor(seeded, f"E{index}", contact_email=f"  {email}  ")["contact_email"] == email
    assert vendor(seeded, "NOEMAIL")["contact_email"] == ""
    assert vendor(seeded, "BLANK", contact_email="   ")["contact_email"] == ""
    invalid = (
        "plain|@acme.example|sales@|a@b@c|.a@b|a.@b|a@b.|a@.b|a@b..c|a..b@c|a b@c|a@b c".split("|")
    )
    invalid += ["a\x7f@b", "a@b\x01"]
    for index, email in enumerate(invalid):
        bad = lambda e=email, i=index: vendor(seeded, f"BAD{i}", contact_email=e)
        refuses(seeded, "bad_email", bad)
    long_email = lambda: vendor(seeded, "LONG", contact_email="x" * 100 + "@" + "y" * 100)
    refuses(seeded, "too_long", long_email)
    for lead in (0, 3650):
        assert vendor(seeded, f"LEAD{lead}", lead_time_days=lead)["lead_time_days"] == lead
    for lead in (-1, 3651, True, 1.5, "7", 10**5000):
        refuses(seeded, "bad_int", lambda lead=lead: vendor(seeded, "LEADX", lead_time_days=lead))
    # Precedence: actor, code, name, email, lead, then duplicate.
    refuse_all(
        seeded,
        [
            ("blank", lambda: create_vendor(seeded, " ", "bad code!", "")),
            ("bad_code", lambda: vendor(seeded, "bad code!", "")),
            ("blank", lambda: vendor(seeded, "NEWCO", " ")),
            ("bad_email", lambda: vendor(seeded, "ACME", contact_email="plain")),
            ("bad_int", lambda: vendor(seeded, "ACME", lead_time_days=-1)),
            ("duplicate_code", lambda: vendor(seeded, " ACME ")),
            ("vendor_not_found", lambda: get_vendor(seeded, "NOPE")),
            ("vendor_not_found", lambda: deactivate_vendor(seeded, ACTOR, "NOPE")),
        ],
    )
    assert get_vendor(seeded, " ACME ")["code"] == "ACME"
    audits = audit_count(seeded)
    assert deactivate_vendor(seeded, ACTOR, "BETA")["active"] == 0
    assert audit_count(seeded) == audits + 1
    assert deactivate_vendor(seeded, ACTOR, "BETA")["active"] == 0
    assert audit_count(seeded) == audits + 1  # second deactivation is a no-op
    refuses(seeded, "duplicate_code", lambda: vendor(seeded, "BETA", "Beta Again"))
    before = snapshot(seeded)
    active = [v["code"] for v in list_vendors(seeded)]
    everyone = [v["code"] for v in list_vendors(seeded, include_inactive=True)]
    assert active == sorted(active) and "BETA" not in active
    assert everyone == sorted(everyone) and "BETA" in everyone
    assert snapshot(seeded) == before
