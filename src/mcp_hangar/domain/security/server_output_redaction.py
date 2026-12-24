"""Redacting what a server prints, knowing what that server was given (#2482).

The shared redactor knows what a credential looks like. A server's own arguments
and `env` values can be credentials that look like nothing, and a program that
rejects its command line prints them back. So the log of one server also knows
the values of that server: each is replaced by `[REDACTED:<name>]`, and the
option or variable name beside it stays.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from urllib.parse import unquote, urlsplit

from ...redactor import get_default_redactor

#: A shorter value says too little, and replacing it would garble the log.
_MIN_LENGTH = 4
#: From this length on, a value is also replaced inside a longer word.
_MIN_LENGTH_INSIDE_A_WORD = 8

#: `--name=value`, `NAME=value`.
_ASSIGNMENT = re.compile(r"-{0,2}([\w.-]+)=(.+)", re.DOTALL)


def server_output_redactor(arguments: Iterable[str], env: Mapping[str, str]) -> Callable[[str], str]:
    """A redactor for one line printed by a server started with *arguments* and *env*.

    *arguments* are those after the program. Known values first, longest first,
    then the shared redactor's shapes.
    """
    by_shape = get_default_redactor().redact
    known: dict[str, str] = {}
    for name, value in env.items():
        _learn(known, name, str(value))
    for name, value in _argument_values([str(argument) for argument in arguments]):
        _learn(known, name, value)
    if not known:
        return by_shape
    pattern = re.compile("|".join(_as_pattern(value) for value in sorted(known, key=len, reverse=True)))
    return lambda text: by_shape(pattern.sub(lambda match: f"[REDACTED:{known[match.group(0)]}]", text))


def _as_pattern(value: str) -> str:
    escaped = re.escape(value)
    return escaped if len(value) >= _MIN_LENGTH_INSIDE_A_WORD else rf"(?<!\w){escaped}(?!\w)"


def _learn(known: dict[str, str], name: str, value: str) -> None:
    """Add *value*, each line of it, and the password of a URL, as a server may print any of them."""
    candidates = [value, *value.splitlines()]
    if "://" in value:
        try:
            password = urlsplit(value).password
        except ValueError:
            password = None
        if password:
            candidates += [password, unquote(password)]
    for candidate in candidates:
        candidate = candidate.strip()
        if len(candidate) >= _MIN_LENGTH:
            known.setdefault(candidate, name)


def _argument_values(arguments: list[str]) -> Iterable[tuple[str, str]]:
    """The values in a command line, each with the name its option gives it.

    An option's own name is not a value, so `error: unknown option --verbose`
    stays readable. An argument holding spaces is a command line of its own, as
    in `sh -c "server --token x"`: the whole of it is a value, and so is what
    its options are given.
    """
    option = ""
    for argument in arguments:
        name, option = option or "argument", ""
        assignment = _ASSIGNMENT.fullmatch(argument)
        if assignment:
            yield assignment.group(1), assignment.group(2)
        elif argument.startswith("--"):
            option = argument.lstrip("-")
        elif argument.startswith("-"):
            option = argument.lstrip("-")[:1]
            yield option or "argument", argument[2:]  # `-pvalue`
        else:
            yield name, argument
        words = argument.split()
        if len(words) > 1:
            yield from ((name, value) for name, value in _argument_values(words) if name != "argument")
