"""Customer value matrix, exact bands, trends and cell totals."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import audit_count, raises_code
from kitward.customer_value_matrix import (
    customer_value_cell,
    value_matrix_report,
    value_matrix_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T00:00:00Z"
OLD = "2024-08-01T09:00:00Z"
OLD_RETURN = "2024-08-03T09:00:00Z"
PRIOR_AT = "2024-09-01T09:00:00Z"
RECENT_AT = "2026-01-15T09:00:00Z"


def _customer(
    store: Store, code: str, *, created_at: str = "2024-01-01T00:00:00Z", blocked: int = 0
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO customers(code, name, blocked, created_at) VALUES (?, ?, ?, ?)",
        (code, f"Customer {code}", blocked, created_at),
    )
    return int(cursor.lastrowid or 0)


def _hire(
    store: Store,
    customer_id: int,
    *,
    checked_out_at: str = OLD,
    returned_at: str | None = OLD_RETURN,
    charges: list[tuple[str, int, str]] | None = None,
) -> int:
    status = "returned" if returned_at else "out"
    ends_at = returned_at or "2026-06-03T09:00:00Z"
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
        (customer_id, checked_out_at, ends_at, checked_out_at),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
        (
            reservation_id,
            checked_out_at,
            returned_at or checked_out_at,
            returned_at,
            status,
            checked_out_at,
        ),
    )
    rental_id = int(cursor.lastrowid or 0)
    for kind, amount, at in charges or []:
        store.connection.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (?, ?, ?, '', ?)",
            (rental_id, kind, amount, at),
        )
    return rental_id


def _payment(
    store: Store, customer_id: int, rental_id: int, kind: str, amount: int, note: str = ""
) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (customer_id, rental_id, kind, amount, note, RECENT_AT),
    )


def _seed_matrix(store: Store) -> None:
    # Twelve rated customers, one per cell: four at 100,000 cents
    # (high), four at 30,000 (medium), four at 5,000 (low) of a
    # 540,000 rated total, trends split growing/stable/declining/new.
    plan = [
        (
            "STAR",
            OLD,
            [
                ("rental", 40_000, PRIOR_AT),
                ("rental", 55_000, RECENT_AT),
                ("damage", 5_000, RECENT_AT),
            ],
        ),
        ("CORE", OLD, [("rental", 50_000, PRIOR_AT), ("rental", 50_000, RECENT_AT)]),
        ("PROTECT", OLD, [("rental", 80_000, PRIOR_AT), ("rental", 20_000, RECENT_AT)]),
        ("NEWKEY", "2026-01-01T09:00:00Z", [("rental", 100_000, RECENT_AT)]),
        ("RISING", OLD, [("rental", 10_000, PRIOR_AT), ("rental", 20_000, RECENT_AT)]),
        (
            "STEADY",
            OLD,
            [
                ("rental", 15_000, PRIOR_AT),
                ("rental", 16_000, RECENT_AT),
                ("other", -1_000, RECENT_AT),
            ],
        ),
        ("SLIPPING", OLD, [("rental", 20_000, PRIOR_AT), ("rental", 10_000, RECENT_AT)]),
        ("PROMISING", "2026-02-01T09:00:00Z", [("rental", 30_000, RECENT_AT)]),
        ("NURTURE", OLD, [("rental", 2_000, PRIOR_AT), ("rental", 3_000, RECENT_AT)]),
        ("TRANSACTIONAL", OLD, [("rental", 2_500, PRIOR_AT), ("rental", 2_500, RECENT_AT)]),
        ("DORMANT", OLD, [("rental", 5_000, PRIOR_AT)]),
        ("TRIAL", "2026-03-01T09:00:00Z", [("rental", 5_000, RECENT_AT)]),
    ]
    rentals: dict[str, tuple[int, int]] = {}
    for code, checkout, charges in plan:
        customer_id = _customer(store, code)
        returned = OLD_RETURN if checkout == OLD else checkout.replace("T09:00:00Z", "T09:00:00Z")
        if checkout != OLD:
            moment = datetime.strptime(checkout, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            returned = (moment + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rentals[code] = (
            customer_id,
            _hire(
                store, customer_id, checked_out_at=checkout, returned_at=returned, charges=charges
            ),
        )
    star_customer, star_rental = rentals["STAR"]
    _payment(store, star_customer, star_rental, "payment", 90_000)
    _payment(store, star_customer, star_rental, "refund", 5_000)
    _payment(store, star_customer, star_rental, "refund", 20_000, note="Deposit refund")
    protect_customer, protect_rental = rentals["PROTECT"]
    _payment(store, protect_customer, protect_rental, "writeoff", 10_000)
    _customer(store, "NEVER")
    out_id = _customer(store, "OUT")
    _hire(
        store,
        out_id,
        checked_out_at="2026-06-01T09:00:00Z",
        returned_at=None,
        charges=[("rental", 7_000, "2026-06-01T09:00:00Z")],
    )
    _customer(store, "FUTURE", created_at="2026-08-01T00:00:00Z")


def test_matrix_cells_exact(store: Store) -> None:
    _seed_matrix(store)
    before = audit_count(store)
    report = value_matrix_report(store, as_of=AS_OF)
    assert audit_count(store) == before

    assert report["thresholds"] == {"high_value_cents": 54_000, "medium_value_cents": 10_800}
    assert report["recent_window"] == {
        "starts_after": "2025-07-01T00:00:00Z",
        "ends_at": AS_OF,
    }
    assert report["prior_window"] == {
        "starts_after": "2024-07-01T00:00:00Z",
        "ends_at": "2025-07-01T00:00:00Z",
    }
    cells = {cell["cell"]: cell for cell in report["cells"]}
    assert len(cells) == 12
    assert all(cell["customer_count"] == 1 for cell in cells.values())
    assert cells["stars"]["customer_codes"] == ["STAR"]
    assert cells["stars"]["value_cents"] == 100_000
    assert cells["stars"]["value_share_percent"] == 18.52
    assert cells["stars"]["customer_share_percent"] == 8.33
    assert cells["stars"]["recent_cents"] == 60_000
    assert cells["stars"]["prior_cents"] == 40_000
    assert cells["stars"]["balance_cents"] == 15_000
    assert cells["stars"]["friction_cents"] == 5_000
    assert cells["rising"]["value_share_percent"] == 5.56
    assert cells["trial"]["value_share_percent"] == 0.93
    assert cells["dormant"]["recent_cents"] == 0
    assert [cell["cell"] for cell in report["matrix"]["high"]] == [
        "stars",
        "core",
        "protect",
        "emerging_key",
    ]
    assert report["totals"] == {
        "customer_count": 14,
        "rated_customer_count": 12,
        "unrated_customer_count": 2,
        "excluded_registered_after_count": 1,
        "completed_rentals": 12,
        "rated_value_cents": 540_000,
        "value_cents": 547_000,
        "recent_cents": 315_500,
        "prior_cents": 224_500,
        "balance_cents": 445_000,
        "friction_cents": 5_000,
        "stars_value_cents": 100_000,
        "protect_value_cents": 100_000,
        "declining_value_cents": 135_000,
        "cell_counts": {name: 1 for name in cells},
    }


def test_customer_rows_exact(store: Store) -> None:
    _seed_matrix(store)
    report = value_matrix_report(store, as_of=AS_OF)
    rows = {row["customer_code"]: row for row in report["customers"]}
    assert [row["customer_code"] for row in report["customers"]] == [
        "CORE",
        "NEWKEY",
        "PROTECT",
        "STAR",
        "PROMISING",
        "RISING",
        "SLIPPING",
        "STEADY",
        "DORMANT",
        "NURTURE",
        "TRANSACTIONAL",
        "TRIAL",
        "OUT",
        "NEVER",
    ]
    star = rows["STAR"]
    assert star["rank"] == 4
    assert (star["value_band"], star["trend"], star["cell"]) == ("high", "growing", "stars")
    assert star["growth_percent"] == 50.0
    assert star["value_share_percent"] == 18.52
    assert star["cash_collected_cents"] == 85_000
    assert star["balance_cents"] == 15_000
    assert star["friction_percent"] == 5.0
    assert star["tenure_days"] == 698
    assert star["average_rental_cents"] == 100_000.0
    assert rows["PROTECT"]["growth_percent"] == -75.0
    assert rows["PROTECT"]["balance_cents"] == 90_000
    assert rows["NEWKEY"]["trend"] == "new"
    assert rows["NEWKEY"]["growth_percent"] is None
    assert rows["STEADY"]["gross_cents"] == 31_000
    assert rows["STEADY"]["credits_cents"] == 1_000
    assert rows["STEADY"]["value_cents"] == 30_000
    assert rows["DORMANT"]["growth_percent"] == -100.0
    out = rows["OUT"]
    assert out["rated"] is False
    assert out["cell"] is None and out["rank"] is None
    assert out["value_cents"] == 7_000
    assert rows["NEVER"]["value_cents"] == 0

    limited = value_matrix_report(store, as_of=AS_OF, limit=2)
    assert [row["customer_code"] for row in limited["customers"]] == ["CORE", "NEWKEY"]
    assert limited["totals"]["rated_value_cents"] == 540_000

    single = customer_value_cell(store, "STAR", as_of=AS_OF)
    assert single["cell"] == "stars" and single["rank"] == 4
    rows_flat = value_matrix_rows(report)
    assert rows_flat[3]["customer_code"] == "STAR"
    assert rows_flat[3]["cell"] == "stars"


def test_band_and_growth_boundaries(store: Store) -> None:
    # Exactly a tenth is high, exactly a fiftieth is medium.
    for code, value in [("TEN", 10_000), ("TWO", 2_000), ("REST", 88_000)]:
        _hire(
            store,
            _customer(store, code),
            checked_out_at="2026-01-01T09:00:00Z",
            returned_at="2026-01-03T09:00:00Z",
            charges=[("rental", value, RECENT_AT)],
        )
    report = value_matrix_report(store, as_of=AS_OF)
    bands = {row["customer_code"]: row["value_band"] for row in report["customers"]}
    assert bands == {"REST": "high", "TEN": "high", "TWO": "medium"}


def test_growth_boundaries_and_restart(store: Store) -> None:
    plan = [
        ("UP10", 10_000, 11_000, "growing", 10.0),
        ("DOWN10", 10_000, 9_000, "declining", -10.0),
        ("FLAT", 10_000, 10_999, "stable", 9.99),
        ("RESTART", -2_000, 5_000, "growing", None),
        ("SILENT", 0, 0, "declining", None),
    ]
    for code, prior, recent, _trend, _growth in plan:
        charges = []
        if prior:
            charges.append(("rental" if prior > 0 else "other", prior, PRIOR_AT))
        if recent:
            charges.append(("rental", recent, RECENT_AT))
        _hire(store, _customer(store, code), charges=charges)
    report = value_matrix_report(store, as_of=AS_OF)
    rows = {row["customer_code"]: row for row in report["customers"]}
    for code, _prior, _recent, trend, growth in plan:
        assert rows[code]["trend"] == trend, code
        assert rows[code]["growth_percent"] == growth, code


def test_window_boundaries(store: Store) -> None:
    # Charge on the recent boundary belongs to prior, charge on the
    # prior boundary to neither window but still to lifetime value,
    # charge at as_of to recent. First checkout exactly a year before
    # as_of is not new.
    customer_id = _customer(store, "EDGE")
    _hire(
        store,
        customer_id,
        checked_out_at="2025-07-01T00:00:00Z",
        returned_at="2025-07-02T00:00:00Z",
        charges=[
            ("rental", 1_000, "2024-07-01T00:00:00Z"),
            ("rental", 2_000, "2025-07-01T00:00:00Z"),
            ("rental", 4_000, AS_OF),
            ("rental", 8_000, "2026-07-02T00:00:00Z"),
        ],
    )
    row = customer_value_cell(store, "EDGE", as_of=AS_OF)
    assert row["value_cents"] == 7_000
    assert row["prior_cents"] == 2_000
    assert row["recent_cents"] == 4_000
    assert row["trend"] == "growing"
    assert row["growth_percent"] == 100.0


def test_nonpositive_rated_total(store: Store) -> None:
    _hire(
        store,
        _customer(store, "CREDIT"),
        charges=[("rental", 1_000, RECENT_AT), ("other", -6_000, RECENT_AT)],
    )
    report = value_matrix_report(store, as_of=AS_OF)
    row = report["customers"][0]
    assert row["value_cents"] == -5_000
    assert row["value_band"] == "low"
    assert row["value_share_percent"] is None
    assert report["thresholds"] == {"high_value_cents": None, "medium_value_cents": None}
    assert all(cell["value_share_percent"] is None for cell in report["cells"])


def test_empty_store_and_offset_equivalence(store: Store) -> None:
    report = value_matrix_report(store, as_of=AS_OF)
    assert report["customers"] == []
    assert len(report["cells"]) == 12
    assert report["totals"]["rated_value_cents"] == 0
    _seed_matrix(store)
    offset = value_matrix_report(store, as_of="2026-07-01T02:00:00+02:00")
    assert offset["as_of"] == AS_OF
    assert offset["totals"] == value_matrix_report(store, as_of=AS_OF)["totals"]


def test_single_lookup_errors(store: Store) -> None:
    _seed_matrix(store)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_value_cell(store, "NOPE", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        customer_value_cell(store, "FUTURE", as_of=AS_OF)
    with raises_code(ValidationError, "bad_report"):
        value_matrix_rows({"customers": [{"customer_code": "X"}]})
    with raises_code(ValidationError, "bad_report"):
        value_matrix_rows({})


class _Offsetless(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": 1001},
        {"limit": True},
        {"limit": 10**5000},
        {"limit": "3"},
        {"as_of": "2026-07-01T00:00:00.500Z"},
        {"as_of": "2026-07-01 00:00:00"},
        {"as_of": datetime(2026, 7, 1)},
        {"as_of": datetime(2026, 7, 1, tzinfo=_Offsetless())},
        {"as_of": datetime(2026, 7, 1, microsecond=1, tzinfo=timezone.utc)},
    ],
)
def test_validation_matrix(store: Store, kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        value_matrix_report(store, **kwargs)  # type: ignore[arg-type]
