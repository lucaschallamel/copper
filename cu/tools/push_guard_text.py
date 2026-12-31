"""The push guard's refusal, and bash brace expansion of one word."""

from __future__ import annotations

import re


class Refused(Exception):
    """The command may push to a protected branch; the message says why."""


BRACE_SEQUENCE = re.compile(r"(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.(-?\d+))?")
BRACE_MAX = 256  # words one brace word may become; more is refused unread


def _braces(word: str) -> list[str]:
    """Bash brace expansion of one raw word: quoted braces and `${...}` stay."""
    if "{" not in word:
        return [word]
    start, depth, quote, commas, k = None, 0, None, [], 0
    while k < len(word):
        c = word[k]
        if quote:
            quote = None if c == quote else quote
        elif c == "\\":
            k += 1
        elif c in "'\"":
            quote = c
        elif c == "{" and k and word[k - 1] == "$" and start is None:
            k = word.find("}", k)  # a parameter, not a brace
            if k < 0:
                return [word]
        elif c == "{":
            start = k if depth == 0 else start
            depth += 1
            commas = [] if depth == 1 else commas
        elif c == "," and depth == 1:
            commas.append(k)
        elif c == "}" and depth:
            depth -= 1
            if depth == 0:
                return _brace_parts(word, start, commas, k)
        k += 1
    return [word]


def _brace_parts(word: str, start: int, commas: list[int], end: int) -> list[str]:
    head, body, tail = word[:start], word[start + 1 : end], word[end + 1 :]
    if commas:
        cuts = [start, *commas, end]
        parts = [word[a + 1 : b] for a, b in zip(cuts, cuts[1:])]
    elif BRACE_SEQUENCE.fullmatch(body):
        parts = _sequence(*BRACE_SEQUENCE.fullmatch(body).groups())
    else:  # `{x}` is not a brace expansion: expand what follows it
        return [head + "{" + body + "}" + w for w in _braces(tail)]
    words = [w for part in parts for w in _braces(head + part + tail)]
    if len(words) > BRACE_MAX:
        raise ValueError(f"a brace expansion of over {BRACE_MAX} words")
    return words


def _sequence(first: str, last: str, step: str | None) -> list[str]:
    by = abs(int(step or 1)) or 1
    if first.lstrip("-").isdigit() and last.lstrip("-").isdigit():
        a, b = int(first), int(last)
        if abs(b - a) // by >= BRACE_MAX:
            raise ValueError(f"a brace expansion of over {BRACE_MAX} words")
        return [
            str(n) for n in range(a, b + (1 if b >= a else -1), by if b >= a else -by)
        ]
    if first.isalpha() and last.isalpha():
        a, b = ord(first), ord(last)
        return [
            chr(n) for n in range(a, b + (1 if b >= a else -1), by if b >= a else -by)
        ]
    return ["{" + first + ".." + last + "}"]
