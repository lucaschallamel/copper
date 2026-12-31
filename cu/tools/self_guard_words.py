"""The words of a call, as the self guard reads them (US-428)."""

from __future__ import annotations

import os
import re

from push_guard_text import _braces
from shell_state import LONGEST

SPACE, ASKS = re.compile(r"\s"), re.compile(r"\$\([^()]*\)|`[^`]*`")
SPREAD = 1000  # words that braces may add; past it a brace stays, and is read as `*`
# `u+x,go=rx`, `755`: the hook still runs
KEEPS_X = r"(?:[ugoa]*\+[rwxXst]+|[ugoa]*=[rwst]*x[rwxst]*|[go]+[-=][rwxXst]*)"
ADDS_MODE = re.compile(rf"{KEEPS_X}(?:,{KEEPS_X})*|0?[4-7]?7[0-7]{{2}}")


def has(args: list[str], letters: str, valued: str = "") -> bool:
    """One of the letters is a short option, also among others: the `n` of `-avn`. What
    follows a letter of `valued` is its value."""
    return any(re.match(rf"-[^-{valued}]*[{letters}]", arg) for arg in args)


def braced(words: list[str]) -> list[str]:
    """The words as the shell spreads them: `f{,.bak}` is `f f.bak` (S4 #1). A word with
    a space was quoted, and stays, unless the space is in a `$(date +%F)`."""
    found: list[str] = []
    for word in words:
        ways = [word]
        if (
            "{" in word
            and len(word) <= LONGEST
            and not SPACE.search(ASKS.sub("", word))
        ):
            try:
                ways = _braces(word)
            except (ValueError, RecursionError):
                pass
        found += ways if len(found) < len(words) + SPREAD else [word]
    return found


def landed(sources: list[str], to: str, here: str) -> list[str]:
    """Where a copy ends: `to`, or below it when `to` is a folder."""
    path = os.path.join(here, os.path.expanduser(to))
    if not (to.endswith("/") or os.path.isdir(path)):
        return [to]
    names = [os.path.basename(s.rstrip("/")) or "*" for s in sources]
    return [os.path.join(to, "*" if name == "." else name) for name in names]
