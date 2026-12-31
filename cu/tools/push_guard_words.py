"""How the guards read words: globs, and the options of a program as git reads them."""

from __future__ import annotations

import re

CLASSED = re.compile(r"\[[!^]?\]?[^\[\]]*(?:\[([:.=])[^\]]+\1\][^\[\]]*)+\]")


def globs(pattern: str) -> set[str]:
    """The pattern as Python reads it, and as a shell does: `[^x]` is `[!x]`, and a
    bracket that holds a class such as `[:alpha:]` may be any one (BUG-428 G10)."""
    return {pattern, CLASSED.sub("?", pattern).replace("[^", "[!")}


def _long(name: str, options: set[str]) -> bool:
    """`name` is one of `options` or an abbreviation git accepts (`--al`)."""
    return (
        len(name) > 2
        and name.startswith("--")
        and any(o.startswith(name) for o in options)
    )


def read_options(
    args: list[str], short: str, long: dict[str, str]
) -> dict[str, list[str]]:
    """The arguments as git reads them. Under "": those that are no option. Under each
    option that takes a value, its values: a letter of `short` by itself, one of `long`
    by the name it has there."""
    found: dict[str, list[str]] = {"": []}
    i = 0
    while i < len(args):
        arg, i = args[i], i + 1
        if arg == "--":
            found[""] += args[i:]
            break
        if arg == "-" or not arg.startswith("-"):
            found[""].append(arg)
            continue
        key, value = _option(arg, short, long)
        if key and value is None:
            value, i = "".join(args[i : i + 1]), i + 1
        if key:
            found.setdefault(key, []).append(value)
    return found


def _option(arg: str, short: str, long: dict[str, str]) -> tuple[str, str | None]:
    """The option of `arg` that takes a value, and that value; None: the next word."""
    if arg.startswith("--"):
        name, joined, value = arg.partition("=")
        full = next((o for o in sorted(long) if _long(name, {o})), "")
        return long.get(full, ""), value if joined else None
    for at, letter in enumerate(arg):
        if at and letter in short:
            return letter, arg[at + 1 :] or None
    return "", None
