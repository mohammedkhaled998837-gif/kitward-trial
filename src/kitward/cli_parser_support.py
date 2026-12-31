"""Shared argument shapes for the CLI parsers."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from datetime import datetime
from functools import partial
from typing import Any, Protocol, TypeAlias

SubParsers: TypeAlias = "argparse._SubParsersAction[argparse.ArgumentParser]"

# One argument spec: a token string, or a tuple whose second item
# names the shape (see add_options).
Option = (
    str
    | tuple[str, int | str | None]
    | tuple[str, int | None, str]
    | tuple[str, str, int]
    | tuple[str, str, None]
    | tuple[str, str, Sequence[str]]
    | tuple[str, str, Sequence[str], str | None]
)


def add_window(parser: argparse.ArgumentParser, instant: Callable[[str], datetime]) -> None:
    """The required ``--from``/``--to`` window every trend report takes."""
    parser.add_argument("--from", required=True, dest="starts_at", type=instant)
    parser.add_argument("--to", required=True, dest="ends_at", type=instant)


def add_options(
    parser: argparse.ArgumentParser,
    instant: Callable[[str], datetime],
    *options: Option,
    money: Callable[[str], int] | None = None,
) -> None:
    """Add arguments described by compact specs, in the caller's order.

    Tokens: ``"window"``/``"window?"`` the required/optional
    ``--from``/``--to`` pair; ``"at"``, ``"as-of"`` and
    ``"instant:name"`` optional instants, ``"instant!:name"`` a
    required one; ``"limit"`` the row limit; ``"@name"`` a
    positional, with ``:int``, ``:int+``, ``+``, ``*`` or ``?``
    suffixes for its type and count; ``"flag:name"`` a store-true
    flag; a plain name an optional filter, ``"name!"`` a required
    one, ``"name="`` one defaulting to empty, and
    ``"name[]:dest"`` a repeatable option collecting into ``dest``.

    Tuples: ``(name, default)`` an integer option, with a third
    item its help; ``(name, "required")`` a required option,
    ``"required-int"``/``"required-money"`` its typed forms;
    ``(name, "money", default)`` a money option; ``(name, "help",
    text)`` an optional option with help, ``"required-help"`` the
    required form, ``"flag-help"`` the
    store-true form; and ``(name, "choices", choices)`` or with a
    fourth item its default, a choice option (required when no
    default item is given).

    Any name may carry ``>dest`` (``"action>action_filter"``) to
    store the value under another attribute. A dest of ``action``
    or ``command`` is refused: those attributes carry the chosen
    subcommand, and an option writing over them (the report
    ``--action`` filter did) loses the command being run.
    """
    for option in options:
        _guard_dest(option)
        if not isinstance(option, str):
            _add_tuple_option(parser, option, money)
        elif option == "window":
            add_window(parser, instant)
        elif option == "window?":
            parser.add_argument("--from", dest="starts_at", type=instant, default=None)
            parser.add_argument("--to", dest="ends_at", type=instant, default=None)
        elif option in {"at", "as-of"}:
            parser.add_argument(f"--{option}", type=instant, default=None)
        elif option == "limit":
            parser.add_argument("--limit", type=int, default=None)
        elif isinstance(option, str) and option.startswith("instant!:"):
            name, _, dest = option[9:].partition(">")
            parser.add_argument(f"--{name}", required=True, dest=dest or None, type=instant)
        elif isinstance(option, str) and option.startswith("instant:"):
            name, _, dest = option[8:].partition(">")
            parser.add_argument(f"--{name}", dest=dest or None, type=instant, default=None)
        elif isinstance(option, str) and option.startswith("@"):
            _add_positional(parser, option[1:])
        elif isinstance(option, str) and option.startswith("flag:"):
            name, _, dest = option[5:].partition(">")
            parser.add_argument(f"--{name}", action="store_true", dest=dest or None)
        elif isinstance(option, str) and option.endswith("+!"):
            name, _, dest = option[:-2].partition(">")
            parser.add_argument(f"--{name}", nargs="+", required=True, dest=dest or None)
        elif isinstance(option, str) and "[]!:" in option:
            name, dest = option.split("[]!:", 1)
            parser.add_argument(f"--{name}", action="append", required=True, dest=dest)
        elif isinstance(option, str) and "[]?:" in option:
            name, dest = option.split("[]?:", 1)
            parser.add_argument(f"--{name}", action="append", dest=dest)
        elif isinstance(option, str) and "[]:" in option:
            name, dest = option.split("[]:", 1)
            parser.add_argument(f"--{name}", action="append", default=[], dest=dest)
        elif isinstance(option, str) and option.endswith("!"):
            name, _, dest = option[:-1].partition(">")
            parser.add_argument(f"--{name}", required=True, dest=dest or None)
        elif isinstance(option, str) and option.endswith("="):
            name, _, dest = option[:-1].partition(">")
            parser.add_argument(f"--{name}", default="", dest=dest or None)
        else:
            name, _, dest = option.partition(">")
            parser.add_argument(f"--{name}", dest=dest or None)


def _add_positional(parser: argparse.ArgumentParser, spec: str) -> None:
    kwargs: dict[str, Any] = {}
    if spec.endswith(":int+"):
        spec, kwargs = spec[:-5], {"nargs": "+", "type": int}
    elif spec.endswith(":int"):
        spec, kwargs = spec[:-4], {"type": int}
    elif spec[-1:] in {"+", "*", "?"}:
        spec, kwargs = spec[:-1], {"nargs": spec[-1]}
    parser.add_argument(spec, **kwargs)


def _add_tuple_option(
    parser: argparse.ArgumentParser, option: tuple[Any, ...], money: Callable[[str], int] | None
) -> None:
    name, shape = option[0], option[1]
    name, _, dest = name.partition(">")
    where: dict[str, Any] = {"dest": dest} if dest else {}
    if shape == "required":
        parser.add_argument(f"--{name}", required=True, **where)
    elif shape == "required-int":
        parser.add_argument(f"--{name}", required=True, type=int, **where)
    elif shape == "required-money":
        assert money is not None  # money specs are only passed with a parser
        parser.add_argument(f"--{name}", required=True, type=money, **where)
    elif shape == "money":
        assert money is not None  # money specs are only passed with a parser
        parser.add_argument(f"--{name}", type=money, default=option[2], **where)
    elif shape == "help":
        parser.add_argument(f"--{name}", default=None, help=option[2], **where)
    elif shape == "required-help":
        parser.add_argument(f"--{name}", required=True, help=option[2], **where)
    elif shape == "flag-help":
        parser.add_argument(f"--{name}", action="store_true", help=option[2], **where)
    elif shape == "choices":
        if name.startswith("@"):
            parser.add_argument(dest or name[1:], choices=option[2])
        elif len(option) == 4:
            parser.add_argument(f"--{name}", choices=option[2], default=option[3], **where)
        else:
            parser.add_argument(f"--{name}", required=True, choices=option[2], **where)
    elif len(option) == 3:
        parser.add_argument(f"--{name}", type=int, default=option[1], help=option[2], **where)
    else:
        parser.add_argument(f"--{name}", type=int, default=option[1], **where)


# Attributes carrying the chosen subcommand; no option may write
# over them.
_RESERVED_DESTS = frozenset({"action", "command"})


def _option_dest(option: Option) -> str | None:
    """The attribute an option spec stores into, when it names one."""
    if not isinstance(option, str):
        name = str(option[0]).lstrip("@")
        base, _, dest = name.partition(">")
        return dest or base.replace("-", "_")
    if option in {"window", "window?", "at", "as-of", "limit"}:
        return None
    if option.startswith(("instant!:", "instant:")):
        name, _, dest = option.split(":", 1)[1].partition(">")
        return dest or name.replace("-", "_")
    if option.startswith("@"):
        spec = option[1:]
        for suffix in (":int+", ":int", "+", "*", "?"):
            if spec.endswith(suffix):
                spec = spec[: -len(suffix)]
                break
        return spec
    if option.startswith("flag:"):
        name, _, dest = option[5:].partition(">")
        return dest or name.replace("-", "_")
    for marker in ("[]!:", "[]?:", "[]:"):
        if marker in option:
            return option.split(marker, 1)[1]
    base = option[:-2] if option.endswith("+!") else option.rstrip("!=")
    name, _, dest = base.partition(">")
    return dest or name.replace("-", "_")


def _guard_dest(option: Option) -> None:
    dest = _option_dest(option)
    if dest in _RESERVED_DESTS:
        raise ValueError(
            f"option {option!r} would overwrite the {dest} dest; store it elsewhere with name>dest"
        )


def add_group(sub: SubParsers, name: str, help_text: str) -> SubParsers:
    """One command group whose actions are required."""
    return sub.add_parser(name, help=help_text).add_subparsers(dest="action", required=True)


def add_command(
    actions: SubParsers,
    name: str,
    *options: Option,
    instant: Callable[[str], datetime],
    money: Callable[[str], int] | None = None,
) -> argparse.ArgumentParser:
    """Register one command in a group with its argument specs."""
    parser = actions.add_parser(name)
    add_options(parser, instant, *options, money=money)
    return parser


class GroupFn(Protocol):
    """Register one command group under a subparsers action."""

    def __call__(self, name: str, help_text: str) -> SubParsers: ...


class AddFn(Protocol):
    """Register one command in a group with its argument specs."""

    def __call__(
        self, actions: SubParsers, name: str, *options: Option
    ) -> argparse.ArgumentParser: ...


def register_helpers(
    sub: SubParsers, *, money: Callable[[str], int], instant: Callable[[str], datetime]
) -> tuple[GroupFn, AddFn]:
    """The group/command registrars every parser module binds once."""
    return partial(add_group, sub), partial(add_command, instant=instant, money=money)


def add_report_pair(
    report: SubParsers, names: tuple[str, ...], instant: Callable[[str], datetime], *options: Option
) -> None:
    """Register report commands sharing one argument shape."""
    for command in names:
        add_options(report.add_parser(command), instant, *options)
