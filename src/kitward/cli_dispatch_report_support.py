"""Shared mechanics for paired report dispatch.

Most reports come in twins: the report action returns the full
result and its ``-rows`` twin returns the flat rows for the same
result, both with the same exit status. The dispatch modules keep
the action names, the report function and its argument spec, and
the order pairs are tried in; this module only owns the twin
selection and argument building every one of those branches
repeated. No business rules live here.

An argument spec is space-separated tokens: ``W`` passes the
window (``starts_at``, ``ends_at``) positionally, ``@name`` passes
``args.name`` positionally, ``name=attr`` passes ``args.attr`` as
keyword ``name``, and any other token ``name`` passes ``args.name``
as keyword ``name``. The common renames have one-letter tokens:
``A`` is ``as_of=args.at``, ``L`` is ``limit``, ``C`` is
``customer_code=args.customer``, ``D`` is ``depot_code=args.depot``,
``G`` is ``category_code=args.category`` and ``K`` is
``kit_code=args.kit``. A callable spec is called with the store and
the parsed arguments instead, for the rare pair whose arguments
need real code. A pair may carry a fourth item naming the result
field (dotted for nested totals) whose truthiness is the exit
status, or a callable computing it from the result.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from kitward.errors import ValidationError

Result = tuple[Any, int]
Now = Callable[[], datetime]
# One report pair: the report function, how to flatten its result
# into rows, the argument spec for the report call, and optionally
# the status field or callable.
Pair = (
    tuple[
        Callable[..., Any], Callable[[Any], Any], "str | Callable[[Any, argparse.Namespace], Any]"
    ]
    | tuple[
        Callable[..., Any],
        Callable[[Any], Any],
        "str | Callable[[Any, argparse.Namespace], Any]",
        "str | Callable[[Any], Any]",
    ]
)

_RENAMES = {
    "A": ("as_of", "at"),
    "L": ("limit", "limit"),
    "C": ("customer_code", "customer"),
    "D": ("depot_code", "depot"),
    "G": ("category_code", "category"),
    "K": ("kit_code", "kit"),
}


def same_rows(result: Any) -> Any:
    """Rows function for a report with no rows twin."""
    return result


def action_of(args: argparse.Namespace) -> str:
    """The action a dispatch namespace carries, empty when unset."""
    action: str = getattr(args, "action", "")
    return action


def report_pair(
    action: str,
    result: Any,
    rows: Callable[[Any], Any],
    status: int = 0,
    *,
    rows_action: str | None = None,
) -> Result:
    """Return ``result``, or its rows for the rows twin, with ``status``.

    The caller has already matched ``action`` against the pair, so
    the rows twin is the action ending in ``-rows`` unless the twin
    is named differently and given as ``rows_action``.
    """
    if action == rows_action or (rows_action is None and action.endswith("-rows")):
        return rows(result), status
    return result, status


def _build(
    spec: str, store: Any, args: argparse.Namespace, actor: str = ""
) -> tuple[list[Any], dict[str, Any]]:
    positional: list[Any] = [store]
    keywords: dict[str, Any] = {}
    for part in spec.split():
        if part == "*":
            positional.append(actor)
        elif part == "W":
            positional += [args.starts_at, args.ends_at]
        elif part.startswith("@"):
            positional.append(getattr(args, part[1:]))
        elif part in _RENAMES:
            name, attr = _RENAMES[part]
            keywords[name] = getattr(args, attr)
        elif "=" in part:
            name, attr = part.split("=", 1)
            keywords[name] = getattr(args, attr)
        else:
            keywords[part] = getattr(args, part)
    return positional, keywords


def _status(result: Any, field: str | Callable[[Any], Any]) -> int:
    if callable(field):
        return 1 if field(result) else 0
    negate = field.startswith("!")
    value: Any = result
    for part in field.lstrip("!").split("."):
        value = value[part]
    return 1 if bool(value) != negate else 0


def dispatch_pairs(
    store: Any, args: argparse.Namespace, pairs: Mapping[tuple[str, ...], Pair]
) -> Result | None:
    """Try each report pair in table order; None when none owns the action."""
    action = action_of(args)
    for actions, pair in pairs.items():
        if action in actions:
            call, rows, spec = pair[0], pair[1], pair[2]
            if callable(spec):
                result = spec(store, args)
            else:
                positional, keywords = _build(spec, store, args)
                result = call(*positional, **keywords)
            status = _status(result, pair[3]) if len(pair) == 4 else 0
            rows_action = actions[-1] if len(actions) == 2 else None
            return report_pair(action, result, rows, status, rows_action=rows_action)
    return None


# One command: the function, its argument spec (``*`` passes the
# actor positionally), and optionally the status field/callable.
Command = (
    tuple[Callable[..., Any], "str | Callable[[Any, argparse.Namespace], Any]"]
    | tuple[
        Callable[..., Any],
        "str | Callable[[Any, argparse.Namespace], Any]",
        "str | Callable[[Any], Any]",
    ]
)


def dispatch_commands(
    store: Any, actor: str, args: argparse.Namespace, commands: Mapping[str, Command]
) -> Result:
    """Run the command for the action; ``"*"`` is the fallback entry."""
    command = commands.get(action_of(args), commands["*"])
    call, spec = command[0], command[1]
    if callable(spec):
        result = spec(store, args)
    else:
        positional, keywords = _build(spec, store, args, actor)
        result = call(*positional, **keywords)
    return result, _status(result, command[2]) if len(command) == 3 else 0


def json_file(path: str, kind: type[list[Any]] | type[dict[str, Any]]) -> Any:
    """A JSON list/object file, refused typed when unreadable or wrong-shaped.

    The list reader keeps its historical split wording: an unreadable
    file is ``cannot read``, malformed JSON is ``is not valid JSON``.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValidationError(f"cannot read {path}: {exc}", code="bad_file") from exc
    except json.JSONDecodeError as exc:
        if kind is list:
            raise ValidationError(f"{path} is not valid JSON: {exc}", code="bad_file") from exc
        raise ValidationError(f"cannot read {path}: {exc}", code="bad_file") from exc
    if not isinstance(data, kind):
        shape = "list" if kind is list else "object"
        raise ValidationError(f"{path} must contain a JSON {shape}", code="bad_file")
    return data
