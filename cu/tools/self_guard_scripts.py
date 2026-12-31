"""Which file a script for `sed`, `awk` or `vim` writes, by its text (US-428)."""

from __future__ import annotations

import re

SED_WRITES = re.compile(  # a `w` elsewhere is text: `/w x/p`
    r"(?:^|[;{\n])[ \t]*"
    r"(?:[\d,$]*|s([^\w\s])(?:(?!\1).)*\1(?:(?!\1).)*\1[gpI\d]*)w\s+([^\n;]+)"
)
# `w`, `write`, `wall`, `x`, `xit`, `exit`, `normal ZZ`, also as `silent write`
EX_WRITES = re.compile(
    r"(?:^|[|\s%+:])(?:w|wri?t?e?|wal?l?|wqa?l?l?|xi?t?|xal?l?|exit?|up(?:date)?|ZZ)!?"
    r"(?:$|[|\s])"
)
DEEP = 4  # brackets in brackets of an `awk` program
TEXT = r"\"(?:\\.|[^\"\\])*\""


def _bracketed(depth: int) -> str:
    """What stands in round brackets: there a `>` compares."""
    inner = "|" + _bracketed(depth - 1) if depth else ""
    return rf"\((?:{TEXT}|[^()\"\n]{inner})*\)"


PRINTED = re.compile(
    rf"print(?:{TEXT}|{_bracketed(DEEP)}|(?!print)[^\n;}}\">(])*>{{1,2}}\s*\"([^\"]+)\""
)
