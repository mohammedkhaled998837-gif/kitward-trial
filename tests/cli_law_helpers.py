"""Shared refusal tails for the property tests' CLI law checks.

Every ``test_cli_law`` in ``test_property_*.py`` ends the same way:
named refusals against one base command (a missing entity answers 1,
a bad number or choice answers 2, a reversed window answers
``bad_window``) and argument shapes argparse itself refuses with
``SystemExit`` 2. That tail lives here once; each test still spells
out its own command, extras, and error names, so no expected number
moves.

The boundaries tests in the same files refuse the same argument
shapes everywhere: a fractional, naive, or dateless instant, a
foreign report document handed to the rows reader, and a limit that
is not a plain whole number in range. Those shapes live here once;
each test still names its own report, moment, and extra shapes. The
seeded sweeps likewise share one case builder: fixed cases first,
then seeded random ones drawn in the test's own order. The worlds
those sweeps read likewise share one fulfilled-rental seeder: a
reservation, its rental, and its charges, spelled once here, and
one reservation-line insert for the worlds that seed their own.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any, TypeVar

import pytest

from cli_drivers import Capsys, run_cli_json
from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    audit_count,
    depreciation_valuation,
    fraction_2dp,
    fulfilled_rental_row,
    md_h,
    parse_instant,
    percent_2dp,
    profitability_rollup,
    raises_code,
    round_half_away,
    seed_cli,
    stamp_utc,
    unchanged,
    ymd_h,
)
from kitward import rental_profitability as rp
from kitward.errors import ValidationError
from kitward.store import Store
from seeders import stamp

# Extra arguments appended to the base command.
Extra = Sequence[str]
# A missing-entity refusal: the extras and the named error.
NotFound = tuple[Extra, str]
# A full refusal: the whole command, the exit status, the error.
Refusal = tuple[Sequence[str], int, str]


def assert_cli_law_tail(
    db: str,
    capsys: Capsys,
    base: Sequence[str],
    *,
    not_found: Sequence[NotFound] = (),
    bad_int: Sequence[Extra] = (),
    bad_choice: Sequence[Extra] = (),
    bad_time: Sequence[Extra] = (),
    bad_window: Sequence[str] | None = None,
    window_refusals: tuple[Sequence[str], str, str] | None = None,
    refusals: Sequence[Refusal] = (),
    junk: Sequence[Sequence[str]] = (),
) -> None:
    """The base command's refusals, then its argparse refusals.

    ``window_refusals`` is a window report's command with its good
    start and end: the reversed window is refused ``bad_window``
    and a junk start is an argparse refusal, spelled here once.
    """
    cases: list[Refusal] = []
    cases.extend(((*base, *extra), 1, error) for extra, error in not_found)
    cases.extend(((*base, *extra), 2, "bad_int") for extra in bad_int)
    cases.extend(((*base, *extra), 2, "bad_choice") for extra in bad_choice)
    cases.extend(((*base, *extra), 2, "bad_time") for extra in bad_time)
    if bad_window is not None:
        cases.append((bad_window, 2, "bad_window"))
    junk_cases = list(junk)
    if window_refusals is not None:
        command, start, end = window_refusals
        cases.append(((*command, "--from", end, "--to", start), 2, "bad_window"))
        junk_cases.append((*command, "--from", "junk", "--to", end))
    cases.extend(refusals)
    for args, exit_code, error in cases:
        code, document = run_cli_json(db, capsys, *args)
        assert code == exit_code and document["error"] == error, (args, document)
    for args in junk_cases:
        with pytest.raises(SystemExit) as caught:
            run_cli_json(db, capsys, *args)
        assert caught.value.code == 2


@contextmanager
def seeded_unchanged(store: Store, seed_world: Callable[[Store], Any]) -> Iterator[None]:
    """Seed the world, then hold the audit count still inside.

    Every seeded sweep opens the same way: build its world, then read
    it under ``unchanged`` so a report that writes fails. That opening
    lives here once; each test keeps its own seed and sweep body.
    """
    seed_world(store)
    with unchanged(store, audit_count):
        yield


def assert_cli_answer(
    db: str,
    capsys: Capsys,
    args: Sequence[str],
    expected: Any,
    *,
    exit_code: int = 0,
) -> Any:
    """The CLI document equals the library answer, status included."""
    code, document = run_cli_json(db, capsys, *args)
    assert code == exit_code and document == expected, (args, document)
    return document


def bad_instants(
    moment: datetime,
    *extra: Any,
    oversized: bool = True,
) -> tuple[Any, ...]:
    """Instant shapes every report refuses as ``bad_time``.

    Fractional or naive text, a bare date, blank and oversized text,
    a packed date number, a naive datetime, an offsetless tzinfo,
    and a sub-second aware datetime, all around ``moment``. Shapes a
    single report also refuses (``None``, bytes, a broken or wide
    tzinfo) ride along as ``extra`` so no case is dropped. A report
    whose refusal echoes the refused text takes ``oversized=False``:
    its message is then as long as the input, which the short-message
    check would rightly fail.
    """
    text = moment.strftime("%Y-%m-%dT%H:%M:%S")
    return (
        f"{text}.500Z",
        text,
        moment.strftime("%Y-%m-%d"),
        "",
        *(("x" * 5000,) if oversized else ()),
        int(moment.strftime("%Y%m%d")),
        moment.replace(tzinfo=None),
        moment.replace(tzinfo=OffsetlessTz()),  # type: ignore[abstract]
        moment.replace(microsecond=500000),
        *extra,
    )


def broken_tz_instants(moment: datetime) -> tuple[Any, ...]:
    """``moment`` under a tzinfo that raises or overflows its offset."""
    return (
        moment.replace(tzinfo=BrokenTz()),  # type: ignore[abstract]
        moment.replace(tzinfo=WideTz()),  # type: ignore[abstract]
    )


def assert_bad_instants_refused(
    call: Callable[..., Any],
    bads: Iterable[Any],
    window: tuple[Any, Any] | None = None,
) -> None:
    """Each bad instant is refused as ``bad_time``, message short.

    Without ``window`` the call takes the bad instant alone (an
    ``as_of`` report); with it, the bad instant is tried in each
    bound of the window in turn, the other bound kept good.
    """
    for bad in bads:
        cases = ((bad, window[1]), (window[0], bad)) if window else ((bad,),)
        for args in cases:
            with raises_code(ValidationError, "bad_time", short=True):
                call(*args)


def assert_foreign_rows_refused(
    rows: Callable[[Any], Any],
    *foreign: Any,
    error: str = "bad_report",
) -> None:
    """A rows reader refuses documents that are not its own report."""
    for document in foreign:
        with raises_code(ValidationError, error):
            rows(document)


# Limit shapes every report refuses as ``bad_int``: below the range,
# above it, a bool, a fraction, text, and an absurd magnitude.
BAD_LIMITS: tuple[Any, ...] = (0, -1, 1001, True, 1.5, "2", 10**5000)


def assert_bad_limits_refused(
    call: Callable[[Any], Any],
    *,
    short: bool = False,
) -> None:
    """Each ``BAD_LIMITS`` shape is refused as ``bad_int``."""
    for bad in BAD_LIMITS:
        with raises_code(ValidationError, "bad_int", short=short):
            call(bad)


Case = TypeVar("Case")


def sweep_cases(
    fixed: Sequence[Case],
    make_random: Callable[[random.Random], Case],
    *,
    seed: int,
    count: int = 160,
) -> tuple[list[Case], random.Random]:
    """Fixed sweep cases, then ``count`` seeded random ones.

    ``make_random`` draws from the generator in the same order the
    test spelled out inline, so the cases are the same ones. The
    generator comes back for tests that keep drawing inside the
    sweep loop itself.
    """
    rng = random.Random(seed)  # noqa: S311 - seeded test data
    cases = list(fixed)
    for _ in range(count):
        cases.append(make_random(rng))
    return cases, rng


def insert_asset_row(
    store: Store,
    code: str,
    name: str,
    category_id: int,
    depot_id: int,
    replacement_cents: int,
    status: str,
    created_at: str,
    *,
    daily_rate_cents: int = 10000,
    deposit_cents: int = 50000,
) -> int:
    """One seeded asset row; returns its id.

    The worlds that mirror assets in memory all insert the same row
    shape, differing only in the values above, so the insert lives
    here once and each world keeps its own entry dict.
    """
    cursor = store.connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            code,
            name,
            category_id,
            depot_id,
            daily_rate_cents,
            deposit_cents,
            replacement_cents,
            status,
            created_at,
        ),
    )
    return int(cursor.lastrowid or 0)


def insert_reservation_lines(
    execute: Callable[..., Any],
    reservation_id: int,
    lines: Iterable[tuple[int, int, int]],
) -> None:
    """Seeded reservation lines for one reservation.

    Each line is ``(asset_id, daily_rate_cents, deposit_cents)``.
    The worlds that mirror reservations in memory all insert the
    same row shape, differing only in those values, so the insert
    lives here once and each world keeps its own line list. The
    caller passes its own ``execute`` so a line seeded inside a
    transaction stays in that transaction.
    """
    for asset_id, daily_rate_cents, deposit_cents in lines:
        execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, ?, ?)",
            (reservation_id, asset_id, daily_rate_cents, deposit_cents),
        )


# An instant as the seed tables spell it: a datetime or stored text.
Instant = datetime | str


def _stored(instant: Instant) -> str:
    return instant if isinstance(instant, str) else stamp(instant)


def seed_fulfilled_rental(
    store: Store,
    customer_id: int,
    out: Instant,
    due: Instant,
    returned: Instant | None,
    charges: Sequence[tuple[str, int, Instant]] = (),
    *,
    quoted_cents: int = 0,
    deposit_held_cents: int = 0,
    ends: Instant | None = None,
    status: str | None = None,
    created: Instant | None = None,
) -> tuple[int, int]:
    """One fulfilled reservation, its rental, and its charges.

    The reservation runs ``out`` to ``ends`` (``due`` unless named),
    the rental is checked out at ``out``, due at ``due``, and back
    at ``returned`` (still out when ``None``); both rows are created
    at ``created`` (``out`` unless named). ``status`` names the
    rental status when it does not follow ``returned``. Charges are
    ``(kind, cents, instant)``. Both ids come back, reservation
    first, so a test can still hang lines, deliveries, or surveys
    on them.
    """
    return fulfilled_rental_row(
        store,
        customer_id,
        starts_at=_stored(out),
        ends_at=_stored(due if ends is None else ends),
        quoted_cents=quoted_cents,
        reservation_created_at=_stored(out if created is None else created),
        checked_out_at=_stored(out),
        due_at=_stored(due),
        returned_at=None if returned is None else _stored(returned),
        status=status,
        deposit_held_cents=deposit_held_cents,
        rental_created_at=_stored(out if created is None else created),
        charges=[(kind, cents, _stored(at)) for kind, cents, at in charges],
    )


def seed_cli_customer(db: str, capsys: Capsys) -> tuple[Store, int]:
    """The CLI-law register, opened, with its customer's id.

    Every ``test_cli_law`` that hangs its own rows on the seeded
    register opened it the same way: ``seed_cli``, ``Store.open``,
    then fetch CUST-1. That opening lives here once; each test
    keeps its own rows and answers.
    """
    seed_cli(db, capsys)
    store = Store.open(db)
    customer = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")
    assert customer is not None
    return store, int(customer["id"])


def seed_cli_rental(
    db: str,
    capsys: Capsys,
    *,
    due: str = "2026-02-12T09:00:00Z",
    returned: str = "2026-02-12T09:00:00Z",
    charges: Sequence[tuple[str, int, str]] = (("rental", 30001, "2026-02-10T09:00:00Z"),),
    deposit_held_cents: int = 0,
    ends: str | None = None,
    before: Callable[[Store, int, int], None] | None = None,
) -> tuple[Store, int, int]:
    """The CLI-law world: seeded CLI register plus one fulfilled rental.

    DRILL-1 goes out to CUST-1 on 2026-02-10 with the named charges
    and a 2500/10000 reservation line; ``before`` may hang extra rows
    on the asset and customer first. Returns the open store and the
    asset and customer ids, uncommitted, for the test's own rows.
    """
    store, cust = seed_cli_customer(db, capsys)
    asset = store.fetch_one("SELECT id FROM assets WHERE code = 'DRILL-1'")["id"]
    if before is not None:
        before(store, asset, cust)
    assert seed_fulfilled_rental(
        store,
        cust,
        "2026-02-10T09:00:00Z",
        due,
        returned,
        charges,
        deposit_held_cents=deposit_held_cents,
        ends=ends,
        created="2026-02-01T09:00:00Z",
    ) == (1, 1)
    insert_reservation_lines(store.connection.execute, 1, [(asset, 2500, 10000)])
    return store, asset, cust


# The rental-profitability report's exact model, shared by the two
# property worlds that sweep it. A rental is the seed table's tuple:
# customer, line codes, out, due, returned, status, held cents,
# charges (kind, cents), payments (kind, cents, note), and
# inspections (damage cents, or (asset code, damage cents)). Assets
# map a code to (depot, category, replacement cents).
PROFITABILITY_KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
_PROFITABILITY_MONEY = (
    "gross_revenue_cents",
    "credits_cents",
    "net_revenue_cents",
    "cash_payments_cents",
    "ordinary_refunds_cents",
    "writeoff_cents",
    "outstanding_cents",
    "deposit_held_cents",
    "deposit_refunded_cents",
    "deposit_outstanding_cents",
    "inspection_damage_cents",
    "unrecovered_damage_cents",
    "depreciation_cents",
    "direct_costs_cents",
    "profit_cents",
)


def profitability_entry(
    rental_id: int,
    rental: Sequence[Any],
    assets: Mapping[str, tuple[str, str, int]],
    life_years: int,
) -> dict[str, Any]:
    """One rental's profitability entry, modelled from its seed tuple."""
    cust, lines, out, due, returned, status, held, charges, payments, inspections = rental
    ordered = sorted(lines)
    hire_end = returned if returned is not None else due
    hire = int((hire_end - out).total_seconds())
    still = status == "out"
    gross = sum(amount for _kind, amount in charges if amount > 0)
    credits = sum(-amount for _kind, amount in charges if amount < 0)
    net = gross - credits
    cash = sum(amount for kind, amount, _note in payments if kind == "payment")
    writeoff = sum(amount for kind, amount, _note in payments if kind == "writeoff")
    deposit_refunded = sum(
        amount
        for kind, amount, note in payments
        if kind == "refund" and note.lower().startswith("deposit refund")
    )
    refunds = sum(
        amount
        for kind, amount, note in payments
        if kind == "refund" and not note.lower().startswith("deposit refund")
    )
    inspection_damage = sum(item if isinstance(item, int) else item[1] for item in inspections)
    damage_net = sum(amount for kind, amount in charges if kind == "damage")
    unrecovered = max(0, inspection_damage - max(0, damage_net))
    replacement = sum(assets[code][2] for code in ordered)
    depreciation = round_half_away(Fraction(replacement * max(0, hire), life_years * 365 * 86400))
    direct = depreciation + writeoff + unrecovered
    profit = net - direct
    outstanding = net - cash + refunds - writeoff
    flags = [
        name
        for name, applies in (
            ("provisional", still),
            ("loss_making", profit < 0),
            ("writeoff_present", bool(writeoff)),
            ("unrecovered_damage", bool(unrecovered)),
            ("outstanding", not still and outstanding > 0),
            ("deposit_over_refunded", deposit_refunded > held),
            ("negative_hire_duration", hire < 0),
        )
        if applies
    ]
    result: dict[str, Any] = {
        "rental_id": rental_id,
        "reservation_id": rental_id,
        "customer_code": cust,
        "customer_name": f"Customer {cust}",
        "depot_code": assets[ordered[0]][0] if ordered else None,
        "asset_codes": ordered,
        "category_codes": sorted({assets[code][1] for code in ordered}),
        "status": status,
        "provisional": still,
        "checked_out_at": stamp(out),
        "due_at": stamp(due),
        "returned_at": None if returned is None else stamp(returned),
        "hire_seconds": hire,
        "late_seconds": (
            None if returned is None else max(0, int((returned - due).total_seconds()))
        ),
        "charge_count": len(charges),
        "gross_revenue_cents": gross,
        "credits_cents": credits,
        "net_revenue_cents": net,
        "cash_payments_cents": cash,
        "ordinary_refunds_cents": refunds,
        "writeoff_cents": writeoff,
        "outstanding_cents": outstanding,
        "collection_percent": percent_2dp(cash - refunds, net),
        "deposit_held_cents": held,
        "deposit_refunded_cents": deposit_refunded,
        "deposit_outstanding_cents": held - deposit_refunded,
        "inspection_count": len(inspections),
        "inspection_damage_cents": inspection_damage,
        "unrecovered_damage_cents": unrecovered,
        "replacement_value_cents": replacement,
        "depreciation_cents": depreciation,
        "direct_costs_cents": direct,
        "profit_cents": profit,
        "margin_percent": percent_2dp(profit, net),
        "profit_per_hire_day_cents": (
            None if hire <= 0 else fraction_2dp(Fraction(profit * 86400, hire))
        ),
        "band": ("profitable" if profit > 0 else "break_even" if profit == 0 else "loss_making"),
        "flags": flags,
    }
    result.update(
        {
            f"{kind}_cents": sum(amount for charge_kind, amount in charges if charge_kind == kind)
            for kind in PROFITABILITY_KINDS
        }
    )
    return result


def profitability_totals(entries: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The report totals over modelled entries."""
    totals: dict[str, Any] = {
        "rental_count": len(entries),
        "returned_count": sum(entry["status"] == "returned" for entry in entries),
        "out_count": sum(entry["status"] == "out" for entry in entries),
        "profitable_count": sum(entry["band"] == "profitable" for entry in entries),
        "break_even_count": sum(entry["band"] == "break_even" for entry in entries),
        "loss_making_count": sum(entry["band"] == "loss_making" for entry in entries),
        "hire_seconds": sum(entry["hire_seconds"] for entry in entries),
    }
    totals.update(
        {
            field: sum(entry[field] for entry in entries)
            for field in (
                *_PROFITABILITY_MONEY,
                *(f"{kind}_cents" for kind in PROFITABILITY_KINDS),
            )
        }
    )
    profits = sorted(entry["profit_cents"] for entry in entries)
    if profits:
        middle = len(profits) // 2
        median = (
            Fraction(profits[middle])
            if len(profits) % 2
            else Fraction(profits[middle - 1] + profits[middle], 2)
        )
        totals["average_profit_cents"] = fraction_2dp(
            Fraction(totals["profit_cents"], len(profits))
        )
        totals["median_profit_cents"] = fraction_2dp(median)
    else:
        totals["average_profit_cents"] = totals["median_profit_cents"] = None
    totals["margin_percent"] = percent_2dp(totals["profit_cents"], totals["net_revenue_cents"])
    totals["collection_percent"] = percent_2dp(
        totals["cash_payments_cents"] - totals["ordinary_refunds_cents"],
        totals["net_revenue_cents"],
    )
    return totals


def profitability_model(
    rentals: Sequence[Sequence[Any]],
    assets: Mapping[str, tuple[str, str, int]],
    start: datetime,
    end: datetime,
    life_years: int = 10,
    customer: str | None = None,
    depot: str | None = None,
    status: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """The whole rental-profitability report, modelled from seed tuples."""
    entries = [
        profitability_entry(rental_id, rental, assets, life_years)
        for rental_id, rental in enumerate(rentals, 1)
        if start <= rental[2] < end
    ]
    if customer is not None:
        entries = [entry for entry in entries if entry["customer_code"] == customer]
    if depot is not None:
        entries = [entry for entry in entries if entry["depot_code"] == depot]
    if status is not None:
        entries = [entry for entry in entries if entry["status"] == status]
    ranked = sorted(
        entries,
        key=lambda entry: (
            -entry["profit_cents"],
            -entry["net_revenue_cents"],
            entry["rental_id"],
        ),
    )
    for rank, entry in enumerate(ranked, 1):
        entry["rank"] = rank
    selected = ranked[:limit] if limit is not None else ranked
    return {
        "starts_at": stamp(start),
        "ends_at": stamp(end),
        "life_years": life_years,
        "rentals": selected,
        "rental_count": len(selected),
        "truncated": limit is not None and len(ranked) > limit,
        "totals": profitability_totals(entries),
        "by_customer": profitability_rollup(entries, "customer_code"),
        "by_depot": profitability_rollup(entries, "depot_code"),
    }


def profitability_sweep(
    store: Store,
    seed_world: Callable[[Store], Any],
    model: Callable[..., dict[str, Any]],
    cases: Sequence[Sequence[Any]],
    seen: dict[str, int],
) -> dict[str, int]:
    """Seed one profitability world and sweep report against model.

    Each case is (start, end, life, customer, depot, status, limit);
    ``seen`` counts the shapes the sweep must prove it exercised, and
    a world only names the shapes it tracks.
    """
    seed_world(store)
    with unchanged(store, audit_count):
        for start, end, life, customer, depot, status, limit in cases:
            got = rp.rental_profitability_report(
                store,
                stamp(start),
                stamp(end),
                life_years=life,
                customer_code=customer,
                depot_code=depot,
                status=status,
                limit=limit,
            )
            assert got == model(start, end, life, customer, depot, status, limit)
            full = model(start, end, life, customer, depot, status)
            for entry in full["rentals"]:
                seen[entry["band"]] += 1
                seen["provisional"] += entry["provisional"]
                if "writeoff" in seen:
                    seen["writeoff"] += "writeoff_present" in entry["flags"]
                seen["unrecovered"] += "unrecovered_damage" in entry["flags"]
                seen["outstanding"] += "outstanding" in entry["flags"]
                seen["over_refunded"] += "deposit_over_refunded" in entry["flags"]
                negative = "negative" if "negative" in seen else "negative_hire"
                seen[negative] += "negative_hire_duration" in entry["flags"]
                lineless = "line_less" if "line_less" in seen else "lineless"
                seen[lineless] += entry["depot_code"] is None
            seen["truncated"] += got["truncated"]
            seen["filtered"] += any(value is not None for value in (customer, depot, status))
            seen["empty"] += not full["rentals"]
    return seen


def profitability_cases(
    fixed: Sequence[tuple[datetime, datetime]],
    variants: Sequence[tuple[Any, ...]],
    customers: Sequence[Any],
    limits: Sequence[Any],
    day_span: int,
) -> list[tuple[Any, ...]]:
    """Fixed profitability windows crossed with variants, then random ones.

    The random draws keep the order each profitability sweep spelled
    out inline (start day, start hour, span, life, customer, depot,
    status, limit), so the cases are the same ones.
    """

    def make_random(rng: random.Random) -> tuple[Any, ...]:
        start = ymd_h(2025, 11, 1, 0) + timedelta(
            days=rng.randrange(0, day_span), hours=rng.randrange(0, 24)
        )
        return (
            start,
            start + timedelta(days=rng.choice((1, 7, 28, 90, 365))),
            rng.choice((1, 5, 10, 100)),
            rng.choice(customers),
            rng.choice((None, None, "NORTH", "EAST")),
            rng.choice((None, None, "out", "returned")),
            rng.choice(limits),
        )

    fixed_cases = [(start, end, *variant) for start, end in fixed for variant in variants]
    cases, _rng = sweep_cases(fixed_cases, make_random, seed=20261227)
    return cases


def assert_profitability_precedence(
    store: Store,
    start: datetime,
    end: datetime,
    bad_status: str,
    bad_choice_customer: str = "not a code!",
) -> None:
    """Refusal precedence: time, window, numbers, choice, code shape."""
    refusals = (
        (("junk", "junk"), {"life_years": 0}, "bad_time"),
        ((stamp(start), "junk"), {"life_years": 0}, "bad_time"),
        ((stamp(end), stamp(start)), {"life_years": 0}, "bad_window"),
        ((stamp(start), stamp(end)), {"life_years": 0, "limit": 0}, "bad_int"),
        ((stamp(start), stamp(end)), {"limit": 0, "status": bad_status}, "bad_int"),
        (
            (stamp(start), stamp(end)),
            {"status": bad_status, "customer_code": bad_choice_customer},
            "bad_choice",
        ),
        (
            (stamp(start), stamp(end)),
            {"customer_code": "not a code!", "depot_code": "NOPE"},
            "bad_code",
        ),
    )
    for args, kwargs, code in refusals:
        with raises_code(ValidationError, code):
            rp.rental_profitability_report(store, *args, **kwargs)  # type: ignore[arg-type]


# The depot survey world the benchmark and efficiency property tests
# mirror: five depots, fourteen reservations (lines, starts, ends,
# status, due, returned, charges (cents, created), survey (score, at)
# or None), and nine maintenance orders (asset, starts, status, cost).
# Each test keeps its own asset table (statuses and replacement cents
# differ) and may append its own reservations.
DEPOT_WORLD_DEPOTS = [
    ("NORTH", 1),
    ("SOUTH", 1),
    ("EAST", 0),
    ("WEST", 1),
    ("YARD", 1),
]


def _depot_instant(text: str) -> datetime:
    parts = [int(part) for part in text.split("-")]
    if len(parts) == 3:
        return md_h(parts[0], parts[1], y=parts[2])
    return md_h(parts[0], parts[1])


def _depot_reservation(row: Sequence[Any]) -> tuple[Any, ...]:
    lines, starts, ends, status, due, returned, charges, survey = row
    return (
        lines,
        _depot_instant(starts),
        _depot_instant(ends),
        status,
        _depot_instant(due),
        _depot_instant(returned) if returned else None,
        tuple((amount, _depot_instant(created)) for amount, created in charges),
        (survey[0], _depot_instant(survey[1])) if survey else None,
    )


# (lines, starts, ends, status, due, returned, charges, survey) with
# instants as "month-day[-year]" at 09:00, charges (cents, created),
# survey (score, at) or None.
_DEPOT_RESERVATION_ROWS = [
    ((0,), "2-2", "2-4", "confirmed", "2-4", "2-5", ((20001, "2-2"), (10000, "2-5")), (5, "2-6")),
    ((2,), "2-2", "2-3", "fulfilled", "2-3", "2-3", ((4000, "2-2"),), (2, "2-4")),
    (
        (1, 2),
        "2-3",
        "2-5",
        "confirmed",
        "2-5",
        None,
        ((38001, "2-3"), (-501, "2-4"), (-1001, "2-4")),
        None,
    ),
    ((), "2-2", "2-3", "confirmed", "2-3", "2-3", ((333, "2-3"),), (1, "2-4")),
    ((4,), "1-30", "2-3", "confirmed", "2-3", "2-2", ((9000, "1-31"),), (4, "2-3")),
    ((3,), "2-6", "2-8", "draft", "2-8", None, ((7000, "2-6"),), None),
    ((0, 1, 2), "3-1", "3-4", "cancelled", "3-4", "3-6", ((30002, "3-1"), (-2, "3-2")), (3, "3-7")),
    ((1,), "2-10", "2-12", "expired", "2-12", None, ((-5000, "2-10"),), None),
    ((1,), "4-1", "4-2", "confirmed", "4-2", "4-2", ((10**12, "4-1"),), (5, "4-3")),
    (
        (2, 3),
        "2-15",
        "2-17",
        "confirmed",
        "2-17",
        "2-17",
        ((8001, "2-15"), (1001, "2-15"), (-1001, "2-16")),
        None,
    ),
    ((4, 0), "2-20", "2-22", "confirmed", "2-22", "2-25", ((11001, "2-20"),), (2, "2-26")),
    ((3,), "12-30-2025", "1-2", "fulfilled", "1-2", "1-2", ((6000, "12-31-2025"),), (4, "1-3")),
    ((0,), "5-10", "5-11", "confirmed", "5-11", None, ((5000, "5-10"),), None),
    ((5,), "2-2", "2-3", "cancelled", "2-3", "2-3", ((0, "2-2"),), None),
]
DEPOT_WORLD_RESERVATIONS = [_depot_reservation(row) for row in _DEPOT_RESERVATION_ROWS]
# (asset, starts, status, cost) with starts as "month-day".
_DEPOT_MAINTENANCE_ROWS = [
    (0, "2-3", "done", 7500),
    (2, "2-3", "done", 2000),
    (4, "1-15", "done", 3000),
    (1, "2-3", "scheduled", 9999),
    (3, "3-2", "done", 4500),
    (0, "2-4", "cancelled", 1111),
    (2, "4-1", "done", 10**9),
    (1, "2-20", "done", 60000),
    (5, "2-2", "done", 0),
]
DEPOT_WORLD_MAINTENANCE = [
    (asset, _depot_instant(starts), status, cost)
    for asset, starts, status, cost in _DEPOT_MAINTENANCE_ROWS
]


def depot_world_rows(
    start: datetime,
    end: datetime,
    assets: Sequence[Sequence[Any]],
    reservations: Sequence[Sequence[Any]],
) -> tuple[list[dict[str, Any]], int, list[int]]:
    """Per-depot raw figures for the depot survey world in a window.

    Booked seconds overlap confirmed/fulfilled reservations; charge
    revenue splits across a reservation's lines with the remainder on
    the first line by (depot code, asset code), line-less charges
    unattributed; due/overdue lines and survey scores land per depot,
    headline scores once per reservation; done maintenance costs its
    asset's depot. Assets are (code, depot index, ...) rows.
    """
    window = int((end - start).total_seconds())
    rows: list[dict[str, Any]] = []
    for index, (code, active) in enumerate(DEPOT_WORLD_DEPOTS):
        count = sum(1 for asset in assets if asset[1] == index)
        rows.append(
            {
                "depot_code": code,
                "name": f"{code.title()} depot",
                "active": bool(active),
                "asset_count": count,
                "booked_seconds": 0,
                "capacity_seconds": count * window,
                "revenue_cents": 0,
                "maintenance_cost_cents": 0,
                "due_lines": 0,
                "overdue_lines": 0,
                "surveys": [],
            }
        )
    unattributed = 0
    headline: list[int] = []
    for lines, starts, ends, status, due, returned, charges, survey in reservations:
        if status in ("confirmed", "fulfilled"):
            overlap = max(0, int((min(end, ends) - max(start, starts)).total_seconds()))
            for line in lines:
                rows[assets[line][1]]["booked_seconds"] += overlap
        for amount, created in charges:
            if not start <= created < end:
                continue
            if not lines:
                unattributed += amount
                continue
            share = abs(amount) // len(lines) * (1 if amount >= 0 else -1)
            first = min(
                lines,
                key=lambda i: (DEPOT_WORLD_DEPOTS[assets[i][1]][0], assets[i][0]),
            )
            for line in lines:
                rows[assets[line][1]]["revenue_cents"] += share
            rows[assets[first][1]]["revenue_cents"] += amount - share * len(lines)
        if start <= due < end:
            overdue = (returned is not None and returned > due) or (returned is None and due < end)
            for line in lines:
                rows[assets[line][1]]["due_lines"] += 1
                rows[assets[line][1]]["overdue_lines"] += int(overdue)
        if survey and start <= survey[1] < end:
            headline.append(survey[0])
            for depot in {assets[line][1] for line in lines}:
                rows[depot]["surveys"].append(survey[0])
    for asset, starts, status, cost in DEPOT_WORLD_MAINTENANCE:
        if status == "done" and start <= starts < end:
            rows[assets[asset][1]]["maintenance_cost_cents"] += cost
    for row in rows:
        row["profit_cents"] = row["revenue_cents"] - row["maintenance_cost_cents"]
    return rows, unattributed, headline


FLEET_STATUSES = ("available", "maintenance", "retired", "lost")


def fleet_valuation_model(
    assets: Sequence[Mapping[str, Any]],
    depots: Sequence[str],
    method: str,
    life: int,
    salvage: int,
    as_of: datetime,
    *,
    normalize_in_service: bool = False,
) -> dict[str, Any]:
    """Whole fleet valuation dict from mirrored asset rows.

    Assets not yet in service are excluded and counted; the rest are
    valued from first principles and totalled overall, per depot
    (every depot listed, empty ones at zero), and per status. Each
    asset row carries code, depot, status, cost, and created; the
    in-service stamp is the stored text unless ``normalize_in_service``
    asks for the parsed instant restamped in UTC.
    """
    valued_assets: list[dict[str, Any]] = []
    excluded = 0
    for entry in sorted(assets, key=lambda item: item["code"]):
        in_service = parse_instant(entry["created"])
        if in_service > as_of:
            excluded += 1
            continue
        figures = depreciation_valuation(entry["cost"], in_service, method, life, salvage, as_of)
        valued_assets.append(
            {
                "asset_code": entry["code"],
                "depot_code": entry["depot"],
                "status": entry["status"],
                "in_service_at": (
                    stamp_utc(in_service) if normalize_in_service else entry["created"]
                ),
                **{
                    key: figures[key]
                    for key in (
                        "cost_cents",
                        "salvage_cents",
                        "accumulated_cents",
                        "book_value_cents",
                        "fully_depreciated",
                    )
                },
            }
        )

    def totals(group: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "asset_count": len(group),
            **{
                key: sum(asset[key] for asset in group)
                for key in ("cost_cents", "accumulated_cents", "book_value_cents")
            },
        }

    return {
        "method": method,
        "life_years": life,
        "salvage_percent": salvage,
        "as_of": stamp_utc(as_of),
        "assets": valued_assets,
        "by_depot": [
            {
                "depot_code": code,
                **totals([a for a in valued_assets if a["depot_code"] == code]),
            }
            for code in sorted(depots)
        ],
        "by_status": [
            {
                "status": status,
                **totals([a for a in valued_assets if a["status"] == status]),
            }
            for status in FLEET_STATUSES
        ],
        "totals": {
            **totals(valued_assets),
            "salvage_cents": sum(a["salvage_cents"] for a in valued_assets),
            "fully_depreciated_count": sum(1 for a in valued_assets if a["fully_depreciated"]),
            "excluded_not_in_service": excluded,
        },
    }
