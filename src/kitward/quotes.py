"""Reservation quotes: price and availability without writing anything.

A quote answers the question a customer asks before committing -- what
would this window cost, and could it actually be honoured -- without
creating the draft reservation that :func:`kitward.bookings.create_reservation`
would. Nothing is inserted, updated or audited: quoting the same window
twice leaves the database exactly as it was, and a quote holds no asset
against anyone else. Confirmation re-checks every clash at booking time,
so a quote is a snapshot of prices and availability at the moment it was
given, never a promise.

Validation is deliberately identical to drafting a reservation: the
customer, assets and kits must exist, naming one asset twice (directly,
through a kit, or through two kits) is refused, and retired or lost
assets cannot be quoted at all. An asset in maintenance can be quoted,
exactly as it can be drafted, but its line reports the status as the
reason the window is not currently bookable. A blocked customer can
likewise be quoted -- drafting is allowed, confirming is not -- and the
quote says so through ``customer_blocked`` and ``bookable`` rather than
refusing to price the hire.

Each line carries an availability assessment for the quoted window:
``available`` is true only when nothing would block confirmation, and
``blocking`` otherwise names the first blocker in the same priority
order confirmation checks them -- asset status, then an overlapping
confirmed or fulfilled booking, then scheduled or in-progress
maintenance, then a planned or in-transit transfer. Windows are
half-open, so a booking that ends exactly when the quoted window starts
does not block it, and draft reservations never block: a draft is only
someone else's quote.

Prices come from :func:`kitward.pricing.quote_window`, so grace days,
weekend uplift and discounts agree cent-for-cent with the reservation
that would be created from the same inputs. The breakdown is always
reported; without a pricing rule the uplift and discount are zero and
the base is the quoted total. Deposits are reported alongside, never
folded into the rental: ``upfront_cents`` is simply their sum, the cash
that changes hands at checkout, of which the deposit part is held.

A quote is valid for the period the shop states when sending it,
entered as ``validity_hours`` from ``now`` (the current instant unless
the caller pins one, as tests and back-office reprints do). Kitward
supplies no standard validity: with no period entered the quote reads
as not set (``valid_until`` is ``None``), never a fixed 48 hours.
Validity is about the prices quoted, not availability: assets are
promised only at confirmation, however fresh the quote.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from kitward import pricing, selection
from kitward.errors import KitwardError, ValidationError
from kitward.quotes_availability import blocking_by_asset as _blocking_by_asset
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import reject_unknown_fields, require_code

# Named input limit, not a validity standard: an entered validity
# period runs from one hour to one year of hours.
MAX_VALIDITY_HOURS = 24 * 365


def checked_validity_hours(validity_hours: int | None) -> int | None:
    """The shop-entered quote validity in hours, or ``None`` if not set."""
    if validity_hours is None:
        return None
    if (
        isinstance(validity_hours, bool)
        or not isinstance(validity_hours, int)
        or not 1 <= validity_hours <= MAX_VALIDITY_HOURS
    ):
        raise ValidationError(
            "validity_hours must be a whole number of hours from 1 to "
            f"{MAX_VALIDITY_HOURS}, the period your shop states for the quote",
            code="bad_int",
        )
    return validity_hours


# One comparison evaluates at most this many requests. The cap keeps a
# caller from turning a price check into an unbounded scan; comparing
# more windows than this is a report, not a quote.
MAX_COMPARE_REQUESTS = 100

_REQUEST_FIELDS = frozenset(
    {
        "label",
        "customer_code",
        "starts_at",
        "ends_at",
        "asset_codes",
        "kit_codes",
        "pricing_rule",
        "validity_hours",
    }
)


def _checked_codes(codes: Sequence[str] | None, *, field: str) -> list[str]:
    """Materialise a code sequence, refusing a bare string.

    ``create_reservation`` would iterate a bare string character by
    character and fail on the first one-letter code; a quote request
    built from a mapping (see :func:`compare_quotes`) makes that mistake
    easy, so it is refused as what it is instead.
    """
    if codes is None:
        return []
    if isinstance(codes, str) or not isinstance(codes, Sequence):
        raise ValidationError(f"{field} must be a list of codes, not one code", code="bad_code")
    return [require_code(code, field=field) for code in codes]


def _checked_moment(moment: datetime, *, field: str) -> datetime:
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise ValidationError(
            f"{field} must be a timezone-aware datetime",
            code="bad_time",
        )
    if moment.microsecond:
        # Stored instants are whole seconds; truncating would move the
        # quoted-at instant the validity window is measured from.
        raise ValidationError(f"{field} must be a whole second", code="bad_time")
    return moment


def quote_reservation(
    store: Store,
    customer_code: str,
    starts_at: datetime,
    ends_at: datetime,
    asset_codes: Sequence[str] | None = None,
    kit_codes: Sequence[str] | None = None,
    pricing_rule: pricing.PricingRule | None = None,
    now: datetime | None = None,
    validity_hours: int | None = None,
) -> dict[str, Any]:
    """Price a hypothetical reservation and assess its availability.

    Writes nothing: no reservation, no lines, no audit row. The result
    carries the customer, the canonical window, billable ``days``, one
    line per asset (code, name, snapshotted daily rate and deposit, and
    the availability assessment described in the module docstring), the
    price breakdown (``base_cents``, ``weekend_uplift_cents``,
    ``discount_cents``), ``quoted_cents`` (also repeated as
    ``rental_cents``), ``deposit_cents``, ``upfront_cents``, whether
    every asset is ``available``, whether the hire is ``bookable`` as
    things stand (available and the customer not blocked), the codes of
    any unavailable assets, ``quoted_at``, and ``valid_until`` — the
    entered ``validity_hours`` after ``quoted_at``, or ``None`` (not
    set) when the shop states no validity period.

    Raises exactly what drafting the same reservation would raise:
    ``ValidationError`` for a malformed window, code, selection or
    pricing rule, ``NotFoundError`` for an unknown customer, asset or
    kit, and ``StateError`` (``asset_unavailable``) for a retired or
    lost asset. A window that merely clashes with existing bookings,
    maintenance or transfers is not an error: pricing it is the point,
    and the clash is reported per line instead.
    """
    checked_customer = require_code(customer_code, field="customer_code")
    _checked_moment(starts_at, field="starts_at")
    _checked_moment(ends_at, field="ends_at")
    starts_text, ends_text = selection.checked_window(starts_at, ends_at)
    checked_rule = pricing.checked_pricing_rule(pricing_rule)
    wanted_assets = _checked_codes(asset_codes, field="asset_code")
    wanted_kits = _checked_codes(kit_codes, field="kit_code")
    if not wanted_assets and not wanted_kits:
        raise ValidationError(
            "a reservation needs at least one asset or kit", code="empty_selection"
        )
    checked_validity = checked_validity_hours(validity_hours)
    quoted_at = utc_now() if now is None else _checked_moment(now, field="now")

    customer = selection.customer_row(store, checked_customer)
    selected = selection.expand_selection(store, wanted_assets, wanted_kits)
    quoted = pricing.quote_window(
        starts_at,
        ends_at,
        [int(asset["daily_rate_cents"]) for asset in selected],
        [int(asset["deposit_cents"]) for asset in selected],
        rule=checked_rule,
        bands=[pricing.bands_from_row(asset) for asset in selected],
    )
    blocking = _blocking_by_asset(store, selected, starts_text, ends_text)
    lines = [
        {
            key: value
            for key, value in {
                "asset_code": asset["code"],
                "name": asset["name"],
                "daily_rate_cents": asset["daily_rate_cents"],
                "hourly_rate_cents": asset["hourly_rate_cents"],
                "half_day_rate_cents": asset["half_day_rate_cents"],
                "minimum_hours": asset["minimum_hours"],
                "deposit_cents": asset["deposit_cents"],
                "available": int(asset["id"]) not in blocking,
                "blocking": blocking.get(int(asset["id"])),
            }.items()
            # Unset bands stay absent, as on reservation lines; blocking
            # keeps its explicit None.
            if value is not None or key == "blocking"
        }
        for asset in selected
    ]
    unavailable = [str(line["asset_code"]) for line in lines if not line["available"]]
    customer_blocked = bool(customer["blocked"])
    try:
        quoted_at_text = format_instant(quoted_at)
        valid_until_text = (
            None
            if checked_validity is None
            else format_instant(quoted_at + timedelta(hours=checked_validity))
        )
    except OverflowError as exc:
        raise ValidationError(
            "now is too close to the last representable instant to quote",
            code="bad_time",
        ) from exc
    return {
        "customer_code": checked_customer,
        "customer_blocked": customer_blocked,
        "starts_at": starts_text,
        "ends_at": ends_text,
        "days": quoted["days"],
        "lines": lines,
        "base_cents": quoted.get("base_cents", quoted["rental_cents"]),
        "weekend_uplift_cents": quoted.get("weekend_uplift_cents", 0),
        "weekend_definition": quoted.get("weekend_definition"),
        "discount_cents": quoted.get("discount_cents", 0),
        "quoted_cents": quoted["rental_cents"],
        "rental_cents": quoted["rental_cents"],
        "deposit_cents": quoted["deposit_cents"],
        "upfront_cents": quoted["rental_cents"] + quoted["deposit_cents"],
        "available": not unavailable,
        "bookable": not unavailable and not customer_blocked,
        "unavailable_asset_codes": unavailable,
        "quoted_at": quoted_at_text,
        "valid_until": valid_until_text,
    }


def _quote_request(
    store: Store, request: Mapping[str, Any], now: datetime | None
) -> dict[str, Any]:
    if any(not isinstance(key, str) for key in request):
        raise ValidationError("quote request fields must be named with text", code="unknown_field")
    reject_unknown_fields(dict(request), _REQUEST_FIELDS, where="quote request")
    for field in ("customer_code", "starts_at", "ends_at"):
        if field not in request:
            raise ValidationError(f"quote request needs {field}", code="missing_field")
    return quote_reservation(
        store,
        request["customer_code"],
        request["starts_at"],
        request["ends_at"],
        asset_codes=request.get("asset_codes"),
        kit_codes=request.get("kit_codes"),
        pricing_rule=request.get("pricing_rule"),
        now=now,
        validity_hours=request.get("validity_hours"),
    )


def compare_quotes(
    store: Store,
    requests: Sequence[Mapping[str, Any]],
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Evaluate several quote requests side by side, cheapest first.

    Each request is a mapping with ``customer_code``, ``starts_at`` and
    ``ends_at``, plus optional ``asset_codes``, ``kit_codes``,
    ``pricing_rule`` and a ``label`` echoed back so the caller can tell
    otherwise similar windows apart. Unknown fields are refused rather
    than ignored, so a mistyped key cannot silently quote the wrong
    hire.

    Partial semantics, deliberately: one bad request never sinks the
    comparison. Every request yields one entry carrying its input
    ``index`` (and ``label`` when given) and either ``ok`` true with the
    full ``quote``, or ``ok`` false with the typed error's ``error``
    code, ``message`` and ``exit_status``. Successful quotes sort by
    ``quoted_cents``, then ``deposit_cents``, then ``days``, then input
    order, so the cheapest hire is first and ties are stable; failed
    requests follow in input order. An empty request list compares to
    an empty result, and nothing is written however the requests fare.
    The one refusal that is not per-request is a comparison of more
    than :data:`MAX_COMPARE_REQUESTS` requests, which is a caller bug
    rather than a property of any single window.
    """
    if isinstance(requests, (str, bytes)) or not isinstance(requests, Sequence):
        raise ValidationError("requests must be a list of quote requests", code="bad_request")
    if len(requests) > MAX_COMPARE_REQUESTS:
        raise ValidationError(
            f"a comparison holds at most {MAX_COMPARE_REQUESTS} requests, got {len(requests)}",
            code="too_many_requests",
        )
    successes: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for index, request in enumerate(requests):
        label = request.get("label") if isinstance(request, Mapping) else None
        entry: dict[str, Any] = {"index": index}
        if label is not None:
            entry["label"] = label
        try:
            if not isinstance(request, Mapping):
                raise ValidationError(
                    "quote request must be an object",
                    code="bad_request",
                )
            entry["ok"] = True
            entry["quote"] = _quote_request(store, request, now)
            successes.append(entry)
        except KitwardError as error:
            entry["ok"] = False
            entry["error"] = error.code
            entry["message"] = error.message
            entry["exit_status"] = error.exit_status
            failures.append(entry)
    successes.sort(
        key=lambda entry: (
            entry["quote"]["quoted_cents"],
            entry["quote"]["deposit_cents"],
            entry["quote"]["days"],
            entry["index"],
        )
    )
    return successes + failures
