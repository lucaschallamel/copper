"""A pattern of the judged call, tried on a text in bounded time (US-428 S4 #3).

`grep` answers any pattern fast; Python's `re` may need hours for `([a-z ]+)*;`. A
pattern that may be slow is not tried, and the others stop after a while."""

from __future__ import annotations

import re
import time
from functools import lru_cache

LOOPS = "*+?{"
CLASS = re.compile(r"\[:(\w+):\]")  # `[[:alpha:]]`
CLASSES = {
    "alpha": "a-zA-Z",
    "digit": "0-9",
    "alnum": "a-zA-Z0-9",
    "upper": "A-Z",
    "lower": "a-z",
    "xdigit": "0-9a-fA-F",
    "space": r"\s",
    "blank": r" \t",
    "punct": r"!-/:-@\[-`{-~",
}
SIGNS = "(){}|+?"  # that a plain `grep` reads as signs behind a backslash
# the characters read of a line, by the number of repeats in the pattern: each repeat
# may try every length again. More repeats than these are not tried
WIDTHS = (100_000, 2_000, 500, 200)
WAYS = 64  # that groups such as `(a|b)(c|d)` may make together
SECONDS = 1.0  # for all the searches of one call
_spent = [0.0]


def forget() -> None:
    _spent[0] = 0.0


@lru_cache(maxsize=256)
def _repeats(pattern: str) -> int | None:
    """How many repeats it holds; None: one of a group that repeats or chooses itself,
    which may take a time that doubles with each character, or too many choices."""
    count, opened, i, ways, bars = 0, [False], 0, 1, [1]
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            i += 1
        elif c == "[":  # a class: up to its `]`, which may come first
            end = pattern.find("]", i + 2 + pattern.startswith("[^", i))
            i = len(pattern) if end < 0 else end
        elif c == "(":
            opened.append(False)
            bars.append(1)
            i += pattern.startswith("(?", i)
        elif c == ")" and len(opened) > 1:
            inner = opened.pop()
            ways *= bars.pop()
            if inner and pattern[i + 1 : i + 2] in tuple("*+{"):
                return None
            opened[-1] |= inner
        elif c in LOOPS:
            count, opened[-1] = count + 1, True
            i += pattern[i + 1 : i + 2] == "?"  # `.*?` is one
        elif c == "|":
            opened[-1], bars[-1] = True, bars[-1] + 1
        i += 1
    return count if ways << count <= WAYS else None


def _posix(pattern: str, basic: bool) -> str:
    """`\\<a[[:digit:]]\\>` as Python writes it. In a basic pattern, of a plain `grep`,
    `a\\|b` is `a|b`, and `a|b` is that text."""

    def turned(at: re.Match) -> str:
        if at[2]:
            return CLASS.sub(lambda c: CLASSES.get(c[1], c[0]), at[0])
        if at[1] and at[1] in "<>":
            return r"\b"
        if not basic:
            return at[0]
        if at[1]:
            return at[1] if at[1] in SIGNS else at[0]
        return "\\" + at[0]

    each = r"\\(.)|(\[\^?\]?(?:\[:\w+:\]|[^\]])*\])|[(){}|+?]"
    return re.sub(each, turned, pattern)


def as_python(patterns: list[str], name: str, args: list[str]) -> str:
    """The patterns of `grep`, `git grep` or ripgrep, read as its options say."""
    given = "".join(a[1:] for a in args if re.fullmatch("-[a-zA-Z]+", a))
    if name == "fgrep" or "F" in given or "--fixed-strings" in args:
        patterns = list(map(re.escape, patterns))
    elif "P" not in given and "--perl-regexp" not in args:
        basic = name in ("grep", "git") and "E" not in given
        basic = basic and "--extended-regexp" not in args
        patterns = [_posix(pattern, basic) for pattern in patterns]
    case = "(?i)" if "i" in given or "--ignore-case" in args else ""
    return case + "|".join(patterns)


def searched(pattern: str, text: str, whole: bool = False) -> bool | None:
    """Whether a line of the text holds the pattern, or is it when `whole`; None: it
    was not tried to the end."""
    repeats = _repeats(pattern)
    if repeats is None or repeats >= len(WIDTHS):
        return None
    try:
        tried = re.compile(pattern)
    except (re.error, OverflowError, RecursionError):
        return None
    find, width = tried.fullmatch if whole else tried.search, WIDTHS[repeats]
    for line in text.split("\n"):
        start = time.perf_counter()
        if _spent[0] > SECONDS:
            return None
        met = find(line[:width]) is not None
        _spent[0] += time.perf_counter() - start
        if met:
            return True
    return False
