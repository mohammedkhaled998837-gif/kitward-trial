"""Property cash flow: whole-report first-principles model."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    audit_count,
    hire_cli,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_returned_rental,
    raises_code,
    report_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
)
from kitward.cash_flow import cash_flow, cash_flow_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
MON = datetime(2026, 2, 2, tzinfo=UTC)  # a Monday
DAY = timedelta(days=1)
WEEK = timedelta(days=7)
SEC = timedelta(seconds=1)
MARKER = "deposit refund"

def _text(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

def _percent(part: int, total: int) -> float | None:
    if total <= 0:
        return None
    return float((Decimal(part * 100) / Decimal(total)).quantize(
        Decimal("0.01"), ROUND_HALF_UP))

class World:
    """Seeded payments/charges plus the exact data the model judges from."""

    def __init__(self, store: Store) -> None:
        self.store = store
        depot = insert_depot(store, "NORTH")
        category = insert_category(store, "POWER")
        self.asset = insert_asset(store, "GEN-1", depot, category)
        self.customers: dict[str, int] = {}
        self.rentals: dict[str, int] = {}
        self.payments: list[dict[str, Any]] = []
        self.charges: list[dict[str, Any]] = []
        self._next_rental = 1

    def customer(self, code: str, *, blocked: int = 0) -> None:
        self.customers[code] = insert_customer(self.store, code, blocked=blocked)
        rid = self._next_rental
        self._next_rental += 1
        insert_returned_rental(self.store, rid, self.customers[code], [self.asset],
            checked_out_at="2026-01-05T09:00:00Z", due_at="2026-01-07T09:00:00Z",
            deposit_held_cents=0)
        self.rentals[code] = rid

    def payment(self, code: str, kind: str, amount: int, at: datetime, *,
                note: str = "", rental_of: str | None = None,
                rental_less: bool = False) -> None:
        rid = None if rental_less else self.rentals[rental_of or code]
        insert_payment(self.store, self.customers[code], rid, kind, amount,
                       _text(at), note=note)
        self.payments.append({"customer": code, "kind": kind, "amount": amount,
                              "at": at, "note": note})

    def charge(self, code: str, amount: int, at: datetime, kind: str = "rental") -> None:
        insert_charge(self.store, self.rentals[code], kind, amount, _text(at))
        self.charges.append({"customer": code, "amount": amount, "at": at})

    def model(self, start: datetime, end: datetime,
              customer: str | None = None) -> dict[str, Any]:
        first = (start - timedelta(days=start.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0)
        starts = []
        cursor = first
        while cursor < end:
            starts.append(cursor)
            cursor += WEEK
        blank = {"payments_in_cents": 0, "deposits_in_cents": 0, "refunds_out_cents": 0,
                 "deposit_refunds_out_cents": 0, "writeoff_cents": 0,
                 "billed_gross_cents": 0, "billed_credits_cents": 0,
                 "payment_count": 0, "charge_count": 0}
        weeks = [dict(blank) for _ in starts]
        def bucket(at: datetime) -> dict[str, int]:
            return weeks[(at - first).days // 7]
        for pay in self.payments:
            if not start <= pay["at"] < end:
                continue
            if customer is not None and pay["customer"] != customer:
                continue
            week = bucket(pay["at"])
            week["payment_count"] += 1
            if pay["kind"] == "payment":
                week["payments_in_cents"] += pay["amount"]
            elif pay["kind"] == "deposit":
                week["deposits_in_cents"] += pay["amount"]
            elif pay["kind"] == "writeoff":
                week["writeoff_cents"] += pay["amount"]
            elif pay["note"].lower().startswith(MARKER):
                week["deposit_refunds_out_cents"] += pay["amount"]
            else:
                week["refunds_out_cents"] += pay["amount"]
        for chg in self.charges:
            if not start <= chg["at"] < end:
                continue
            if customer is not None and chg["customer"] != customer:
                continue
            week = bucket(chg["at"])
            week["charge_count"] += 1
            if chg["amount"] > 0:
                week["billed_gross_cents"] += chg["amount"]
            elif chg["amount"] < 0:
                week["billed_credits_cents"] -= chg["amount"]
        def figures(raw: dict[str, int]) -> dict[str, Any]:
            cash_in = raw["payments_in_cents"] + raw["deposits_in_cents"]
            cash_out = raw["refunds_out_cents"] + raw["deposit_refunds_out_cents"]
            billed_net = raw["billed_gross_cents"] - raw["billed_credits_cents"]
            return {"payments_in_cents": raw["payments_in_cents"],
                    "deposits_in_cents": raw["deposits_in_cents"],
                    "cash_in_cents": cash_in,
                    "refunds_out_cents": raw["refunds_out_cents"],
                    "deposit_refunds_out_cents": raw["deposit_refunds_out_cents"],
                    "cash_out_cents": cash_out,
                    "net_cash_cents": cash_in - cash_out,
                    "writeoff_cents": raw["writeoff_cents"],
                    "billed_gross_cents": raw["billed_gross_cents"],
                    "billed_credits_cents": raw["billed_credits_cents"],
                    "billed_net_cents": billed_net,
                    "receivables_change_cents": billed_net - raw["payments_in_cents"]
                        + raw["refunds_out_cents"] - raw["writeoff_cents"],
                    "custody_change_cents": raw["deposits_in_cents"]
                        - raw["deposit_refunds_out_cents"],
                    "collection_percent": _percent(raw["payments_in_cents"], billed_net),
                    "payment_count": raw["payment_count"],
                    "charge_count": raw["charge_count"]}
        entries, cumulative = [], 0
        for week_start, raw in zip(starts, weeks, strict=True):
            fig = figures(raw)
            cumulative += fig["net_cash_cents"]
            entries.append({"week_start": _text(week_start),
                            "starts_at": _text(max(week_start, start)),
                            "ends_at": _text(min(week_start + WEEK, end)), **fig,
                            "cumulative_net_cash_cents": cumulative})
        totals_raw = {key: sum(w[key] for w in weeks) for key in blank}
        totals = {**figures(totals_raw), "week_count": len(entries),
                  "positive_weeks": sum(1 for e in entries if e["net_cash_cents"] > 0),
                  "negative_weeks": sum(1 for e in entries if e["net_cash_cents"] < 0)}
        return {"starts_at": _text(start), "ends_at": _text(end),
                "customer_code": customer, "weeks": entries, "totals": totals}

def _seed(store: Store) -> World:
    world = World(store)
    world.customer("CUST-1")
    world.customer("cust-2", blocked=1)
    world.customer("QUIET-1")
    at = MON - 3 * DAY  # Friday before the first Monday
    # Rows before/after any sweep window, and exactly on week edges.
    world.payment("CUST-1", "payment", 99999, at)
    world.charge("CUST-1", 88888, at)
    world.payment("CUST-1", "deposit", 50000, MON)
    world.charge("CUST-1", 40000, MON + 9 * timedelta(hours=1))
    world.charge("CUST-1", -5000, MON + 2 * DAY, "damage")
    world.charge("CUST-1", 0, MON + 2 * DAY, "other")
    world.payment("CUST-1", "payment", 30000, MON + 4 * DAY)
    world.payment("CUST-1", "refund", 2000, MON + WEEK + DAY, note="goodwill")
    world.payment("CUST-1", "writeoff", 3000, MON + WEEK + DAY)
    world.payment("CUST-1", "refund", 50000, MON + WEEK + 3 * DAY,
                  note="Deposit Refund returned")
    world.charge("CUST-1", 10000, MON + WEEK + 2 * DAY, "late")
    # Marker spellings: plural still matches the prefix, leading space does not,
    # and the marker on a payment/writeoff kind is ignored (kind wins).
    world.payment("cust-2", "refund", 7000, MON + 2 * WEEK, note="deposit refunds batch")
    world.payment("cust-2", "refund", 1100, MON + 2 * WEEK + DAY, note=" deposit refund")
    world.payment("cust-2", "payment", 2200, MON + 2 * WEEK + DAY, note="deposit refund")
    world.payment("cust-2", "writeoff", 3300, MON + 2 * WEEK + 2 * DAY,
                  note="DEPOSIT REFUND")
    world.charge("cust-2", -9000, MON + 2 * WEEK + DAY, "damage")
    world.charge("cust-2", 1000, MON + 2 * WEEK + 2 * DAY)
    # Mismatched sides: payment recorded under cust-2 for CUST-1's rental, and a
    # rental-less payment; the filter judges each side by its own customer.
    world.payment("cust-2", "payment", 4400, MON + 3 * WEEK, rental_of="CUST-1")
    world.payment("CUST-1", "payment", 5500, MON + 3 * WEEK + DAY, rental_less=True)
    world.charge("CUST-1", 6600, MON + 3 * WEEK + DAY)
    # Huge exact amounts and a late-recorded payment in a later week.
    world.charge("CUST-1", 10**12, MON + 4 * WEEK)
    world.payment("CUST-1", "payment", 10**12 - 1, MON + 5 * WEEK)
    world.payment("CUST-1", "deposit", 1, MON + 6 * WEEK - SEC)
    world.payment("CUST-1", "refund", 1, MON + 6 * WEEK, note="deposit refund")
    return world

def test_seeded_sweep_whole_report_model(store: Store) -> None:
    world = _seed(store)
    before = audit_count(store)
    rng = random.Random(20260202)
    seen = {"positive": 0, "negative": 0, "zero_week": 0, "clipped": 0,
            "collection_none": 0, "collection_over": 0, "custody": 0,
            "writeoff": 0, "filtered": 0, "quiet_customer": 0}
    for _ in range(160):
        start = MON - 10 * DAY + timedelta(seconds=rng.randrange(0, 60 * 86400))
        end = start + timedelta(seconds=rng.randrange(1, 45 * 86400))
        customer = rng.choice([None, None, "CUST-1", "cust-2", "QUIET-1"])
        report = cash_flow(store, start, end, customer_code=customer)
        assert report == world.model(start, end, customer)
        totals = report["totals"]
        seen["positive"] += totals["positive_weeks"] > 0
        seen["negative"] += totals["negative_weeks"] > 0
        seen["zero_week"] += any(w["payment_count"] == 0 and w["charge_count"] == 0
                                 for w in report["weeks"])
        seen["clipped"] += report["weeks"][0]["starts_at"] != report["weeks"][0]["week_start"]
        seen["collection_none"] += totals["collection_percent"] is None
        seen["collection_over"] += (totals["collection_percent"] or 0) > 100
        seen["custody"] += totals["custody_change_cents"] != 0
        seen["writeoff"] += totals["writeoff_cents"] > 0
        seen["filtered"] += customer is not None
        seen["quiet_customer"] += customer == "QUIET-1"
        # Weekly figures sum to totals; cumulative ends at total net.
        for key in ("cash_in_cents", "cash_out_cents", "net_cash_cents",
                    "billed_net_cents", "receivables_change_cents",
                    "custody_change_cents", "payment_count", "charge_count"):
            assert sum(w[key] for w in report["weeks"]) == totals[key]
        assert report["weeks"][-1]["cumulative_net_cash_cents"] == totals["net_cash_cents"]
    assert audit_count(store) == before  # reads write nothing
    assert all(count >= 3 for count in seen.values()), seen

def test_boundaries_clipping_and_collection(store: Store) -> None:
    world = _seed(store)
    # One-second window inside a week; Sunday-to-Monday spans two clipped weeks.
    start = MON + 2 * DAY + timedelta(hours=12)
    assert cash_flow(store, start, start + SEC) == world.model(start, start + SEC)
    sunday = MON + 6 * DAY + timedelta(hours=23, minutes=59, seconds=59)
    report = cash_flow(store, sunday, sunday + 2 * SEC)
    assert report == world.model(sunday, sunday + 2 * SEC)
    assert [w["week_start"] for w in report["weeks"]] == [_text(MON), _text(MON + WEEK)]
    assert report["weeks"][0]["ends_at"] == _text(MON + WEEK)
    assert report["weeks"][1]["starts_at"] == _text(MON + WEEK)
    # Exact Monday-to-Monday: full weeks, no trailing empty week.
    report = cash_flow(store, MON, MON + 2 * WEEK)
    assert report == world.model(MON, MON + 2 * WEEK)
    assert len(report["weeks"]) == 2
    assert all(w["starts_at"] == w["week_start"] for w in report["weeks"])
    # Adjacent windows partition every additive figure exactly.
    mid = MON + 17 * DAY + timedelta(hours=5)
    left = cash_flow(store, MON - DAY, mid)["totals"]
    right = cash_flow(store, mid, MON + 7 * WEEK)["totals"]
    whole = cash_flow(store, MON - DAY, MON + 7 * WEEK)["totals"]
    for key in ("payments_in_cents", "deposits_in_cents", "cash_in_cents",
                "refunds_out_cents", "deposit_refunds_out_cents", "cash_out_cents",
                "net_cash_cents", "writeoff_cents", "billed_gross_cents",
                "billed_credits_cents", "billed_net_cents",
                "receivables_change_cents", "custody_change_cents",
                "payment_count", "charge_count"):
        assert left[key] + right[key] == whole[key], key
    # Collection ties half-up; non-positive billing is None, never zero.
    world2 = World(Store.open(":memory:"))
    world2.customer("TIE-1")
    world2.charge("TIE-1", 800, MON)
    world2.payment("TIE-1", "payment", 1, MON + DAY)
    world2.charge("TIE-1", -700, MON + WEEK, "damage")
    world2.payment("TIE-1", "payment", 500, MON + WEEK + DAY)
    world2.charge("TIE-1", 100, MON + 2 * WEEK)
    world2.charge("TIE-1", -100, MON + 2 * WEEK + DAY, "damage")
    report = cash_flow(world2.store, MON, MON + 3 * WEEK)
    assert report == world2.model(MON, MON + 3 * WEEK)
    assert [w["collection_percent"] for w in report["weeks"]] == [0.13, None, None]
    assert report["totals"]["collection_percent"] == 501.0  # 501 collected of 100 billed

def test_validation_precedence_and_boundaries(store: Store) -> None:
    world = _seed(store)
    before = audit_count(store)
    naive = datetime(2026, 2, 4)
    cases: list[tuple[Any, Any, Any, type[Exception], str]] = [
        # start judged before end, end before window order, window before customer.
        ("not-a-time", "also-bad", "NOPE", ValidationError, "bad_time"),
        (MON, "not-a-time", "NOPE", ValidationError, "bad_time"),
        (MON + WEEK, MON, "NOPE", ValidationError, "bad_window"),
        (MON, MON, "NOPE", ValidationError, "bad_window"),
        (MON, MON + WEEK, "NOPE", NotFoundError, "customer_not_found"),
        (MON, MON + WEEK, "cust-1", NotFoundError, "customer_not_found"),  # case
        (MON, MON + WEEK, "", ValidationError, "blank"),
        (MON, MON + WEEK, "   ", ValidationError, "blank"),
        (MON, MON + WEEK, None.__class__, ValidationError, "blank"),
        (MON, MON + WEEK, "bad code!", ValidationError, "bad_code"),
        (MON, MON + WEEK, "x" * 65, ValidationError, "too_long"),
        (MON, MON + WEEK, "x" * 5000, ValidationError, "too_long"),
    ]
    for starts, ends, customer, error, code in cases:
        with raises_code(error, code) as caught:
            cash_flow(store, starts, ends, customer_code=customer)
        assert len(str(caught.value)) < 300
    bad_instants: list[Any] = [
        naive, datetime(2026, 2, 4, tzinfo=OffsetlessTz()),
        datetime(2026, 2, 4, tzinfo=BrokenTz()),
        datetime(2026, 2, 4, tzinfo=WideTz()),
        datetime(2026, 2, 4, microsecond=500000, tzinfo=UTC),
        "2026-02-04T00:00:00.500Z", "2026-02-04T00:00:00.000Z",
        "2026-02-04T00:00:00,500Z", "2026-02-04T00:00:00,000Z",
        "2026-02-04", "2026-02-04T00:00:00", "", "x" * 5000, None,
        date(2026, 2, 4), 20260204, b"2026-02-04T00:00:00Z",
    ]
    for bad in bad_instants:
        for starts, ends in ((bad, MON + WEEK), (MON, bad)):
            with raises_code(ValidationError, "bad_time") as caught:
                cash_flow(store, starts, ends)
            assert len(str(caught.value)) < 300
    # Week cap: exactly 520 Mondays admitted, one second more refused; an
    # unknown customer is judged before the cap.
    report = cash_flow(store, MON, MON + 520 * WEEK)
    assert report["totals"]["week_count"] == 520
    assert report == world.model(MON, MON + 520 * WEEK)
    with raises_code(ValidationError, "bad_window"):
        cash_flow(store, MON, MON + 520 * WEEK + SEC)
    with raises_code(NotFoundError, "customer_not_found"):
        cash_flow(store, MON, MON + 600 * WEEK, customer_code="NOPE")
    assert audit_count(store) == before

def test_rows_foreign_empty_and_current_register(store: Store) -> None:
    world = _seed(store)
    report = cash_flow(store, MON, MON + 7 * WEEK, customer_code="CUST-1")
    rows = cash_flow_rows(report)
    assert rows == report["weeks"]
    assert [row["week_start"] for row in rows] == [w["week_start"] for w in report["weeks"]]
    for foreign in ({"weeks": "nope"}, {"totals": {}}, {}, None, [],
                    {"weeks": [{"net_cash_cents": 1}]},
                    {"weeks": [{"week_start": "x"}]},
                    {"weeks": ["nope"]}, {"weeks": [None]}):
        with raises_code(ValidationError, "bad_report"):
            cash_flow_rows(foreign)  # type: ignore[arg-type]
    assert cash_flow_rows({"weeks": []}) == []
    # Empty store: zero-filled weeks, no invented collection percent.
    empty = cash_flow(Store.open(":memory:"), MON + DAY, MON + 3 * WEEK)
    assert len(empty["weeks"]) == 3
    assert empty["totals"]["net_cash_cents"] == 0
    assert empty["totals"]["collection_percent"] is None
    assert empty["totals"]["positive_weeks"] == 0
    assert empty["totals"]["negative_weeks"] == 0
    assert all(w["cumulative_net_cash_cents"] == 0 for w in empty["weeks"])
    # Padded filter code is cleaned for the lookup; figures match the exact code.
    padded = cash_flow(store, MON, MON + 7 * WEEK, customer_code=" CUST-1 ")
    assert padded["weeks"] == report["weeks"] and padded["totals"] == report["totals"]
    # Recode: history follows the customer id, old code stops answering.
    store.connection.execute(
        "UPDATE customers SET code = 'CUST-9' WHERE code = 'CUST-1'")
    world.customers["CUST-9"] = world.customers.pop("CUST-1")
    for row in (*world.payments, *world.charges):
        if row["customer"] == "CUST-1":
            row["customer"] = "CUST-9"
    assert cash_flow(store, MON, MON + 7 * WEEK, customer_code="CUST-9") == \
        world.model(MON, MON + 7 * WEEK, "CUST-9")
    with raises_code(NotFoundError, "customer_not_found"):
        cash_flow(store, MON, MON + 7 * WEEK, customer_code="CUST-1")

def test_spellings_reproduce_report(store: Store) -> None:
    world = _seed(store)
    start, end = MON + DAY, MON + 4 * WEEK
    expected = world.model(start, end)
    for starts, ends in (
            (_text(start), _text(end)),
            ("2026-02-03T02:00:00+02:00", "2026-03-02T02:00:00+02:00"),
            ("2026-02-02T19:00:00-05:00", "2026-03-01T19:00:00-05:00"),
            (f"  {_text(start)}  ", _text(end).lower()),
            (start, end),
            (start.astimezone(timezone(timedelta(hours=2))),
             end.astimezone(timezone(timedelta(hours=-5))))):
        assert cash_flow(store, starts, ends) == expected

def test_cli_cash_flow_exact_and_refusals(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    _, rental = hire_cli(db, capsys, "CUST-1", "2026-02-02T09:00:00Z",
                         "2026-02-04T09:00:00Z", "DRILL-1", deposit="100.00")
    return_rental_cli(db, capsys, str(rental), at="2026-02-04T09:00:00Z")
    store = Store.open(db)
    cust = int(store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")["id"])
    insert_payment(store, cust, rental, "payment", 1234, "2026-02-10T09:00:00Z")
    insert_charge(store, rental, "damage", -500, "2026-02-11T09:00:00Z")
    window = ("--from", "2026-02-02T00:00:00Z", "--to", "2026-02-23T00:00:00Z")
    document = report_cli(db, capsys, "cash-flow", *window)
    assert document == cash_flow(store, "2026-02-02T00:00:00Z", "2026-02-23T00:00:00Z")
    rows = report_cli(db, capsys, "cash-flow-rows", *window, "--customer", "CUST-1")
    assert rows == cash_flow_rows(cash_flow(
        store, "2026-02-02T00:00:00Z", "2026-02-23T00:00:00Z", customer_code="CUST-1"))
    code, doc = run_cli_json(db, capsys, "report", "cash-flow", *window,
                             "--customer", "NOPE")
    assert code == 1 and doc["error"] == "customer_not_found"
    code, doc = run_cli_json(db, capsys, "report", "cash-flow",
                             "--from", "2026-02-23T00:00:00Z",
                             "--to", "2026-02-02T00:00:00Z")
    assert code == 2 and doc["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "cash-flow",
                     "--from", "not-a-time", "--to", "2026-02-23T00:00:00Z")
    assert caught.value.code == 2
