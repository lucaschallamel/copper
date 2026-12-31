"""The names that a listing program prints, each with the line it stands in (US-428).

The next program gets the names. A filter between them reads the line: `ls -l` prints
the mode before the name, `grep -n` the text behind it."""

from __future__ import annotations

from collections.abc import Callable, Iterable


class Named(str):
    """A name in a line that holds more. `line`: that line; None: it is not known, or
    the name stands for many, so no filter drops it."""

    line: str | None = None

    def __new__(cls, name: str, line: str | None) -> Named:
        named = super().__new__(cls, name)
        named.line = line
        return named


class Printed(str):
    """The names, one in each line, and what they were made of."""

    names: tuple[str, ...] = ()


def printed(names: Iterable[str]) -> Printed | None:
    """The text for the next program; None: nothing is printed."""
    kept = tuple(names)
    text = Printed("\n".join(dict.fromkeys(map(str, kept))))
    text.names = kept
    return text if kept else None


def names_in(text: str) -> tuple[str, ...]:
    return text.names if isinstance(text, Printed) else tuple(text.split("\n"))


def sieved(text: str, keeps: Callable[[str], bool]) -> Printed | None:
    """What a filter lets through that keeps these lines."""
    some = names_in(text)
    lines = ((name, name.line if isinstance(name, Named) else name) for name in some)
    return printed(name for name, line in lines if line is None or keeps(line))
