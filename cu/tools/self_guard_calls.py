"""What a call in an inline program gives back: a function of the program, `os.listdir`,
`open("l").read()`, one key of a dictionary (US-428).

`self_guard_values.py` reads the expressions around them."""

from __future__ import annotations

import itertools
import os
import re
from collections.abc import Iterator

from self_guard_known import Names, split

EVERY = ("iterdir", "listdir", "readdirSync", "scandir", "children")  # what it holds
LISTED = ("listdir", "readdirSync", "scandir", "children")  # of the folder given to it
READS = (".read", ".readline", ".read_text")
STDIN = ("input", "sys.stdin", "sys.stdin.read", "sys.stdin.readline", "STDIN.read")
HERE = ("cwd", "getcwd", "pwd")
TEMPORARY = ("mkdtemp", "mkdtempSync", "gettempdir", "TemporaryDirectory", "tmpdir")
REACH = 2000  # characters read of one expression
WAYS = 32  # values one expression may have
PARAMETER = re.compile(r"\$?\{(\w+)\}|\$(\w+)")  # what is left of an unknown name


class Calls(Names):
    """`Values` adds `_read`, `_part` and `_named`."""

    def _default(self, token: re.Match, deep: int) -> tuple[list[str], int]:
        """`environ.get("CFG", ".claude/x")`: what the call sets, else the default."""
        values, at, sign = self._read(token.end() + 1, deep + 1)
        while sign == ",":
            _, at, sign = self._read(at, deep + 1)
        said = self._part(token, [""], deep)
        known = token["home"] or not said[0].startswith("$")
        return said if known or values == [""] else values, at

    def _returned(self, name: str, at: int, deep: int) -> list[str]:
        """What a function of the program gives back for the words at `at`."""
        hidden, now = self.hidden, self.now
        told = self.tells(name, at, deep + 1)
        self.hidden = hidden | told.keys()
        found = [v for place in self.returns[name] for v in self.at(place, deep + 1)]
        self.hidden, self.now = hidden, now
        return [w for v in found[:WAYS] for w in named_ways(v, told)][:WAYS]

    def _entry(self, base: str, key: str, deep: int) -> list[str] | None:
        """The value of one key of `{"settings": ".claude/x"}`, or of a list."""
        held = self.known.get(base)
        if not isinstance(held, int) or base in self.hidden:
            return None
        if key.isdecimal():
            items = self.items(held, deep + 1)
            return items[int(key) :][:1] or None
        near = self.text[held : held + REACH]
        if near[:1] != "{":
            return None
        plain = re.escape(key)
        found = re.search(rf"(?<![\w$])['\"]?{plain}['\"]?\s*(?::|=>)\s*", near)
        return self.at(held + found.end(), deep + 1) if found else None

    def _listed(self, token: re.Match, deep: int) -> tuple[list[str], int] | None:
        """`os.listdir(d)`: each name in `d`, not `d`; and where the call ends."""
        last = token["call"].rpartition(".")[2]
        if last not in LISTED:
            return None
        values, at, sign = self._read(token.end(), deep + 1)
        if values == [""]:  # `d.children()`
            return None
        while sign == ",":  # `readdirSync(d, {withFileTypes: true})`
            _, at, sign = self._read(at, deep + 1)
        names = [f"{value}/*" for value in values] if last == "scandir" else ["*"]
        return names, at

    def _called(self, call: str, ways: list[str], deep: int) -> list[str] | None:
        last = call.rpartition(".")[2]
        if call in STDIN:
            return self._fed()
        if call in READS:  # `open("l").read()`
            ways[:] = [(self.held(way) or way).strip() for way in ways]
            return None
        if last == "with_name":  # `p.with_name("x")`: beside `p`
            held = self._method(call, None, deep) or ways
            ways[:] = [os.path.join(os.path.dirname(way), "") for way in held]
            return None
        if last in TEMPORARY:
            return ["$" + last]
        if last in HERE:
            return ["."]
        return self._method(call, ["*"] if last in EVERY else None, deep)

    def _fed(self) -> list[str]:
        """The lines that the program reads."""
        return (self.place.fed or "").split("\n")[:WAYS] if self.place.fed else ["$in"]

    def _method(self, call: str, adds: list[str] | None, deep: int):
        """`p.joinpath(`: the value of `p` comes first."""
        base, rest = split(call)
        if not rest or not (base in self.known or base in self.hidden):
            return adds
        held = self._named(call.lstrip("$@").rpartition(".")[0], deep)
        return [f"{h}/*" for h in held] if adds else held


def named_ways(path: str, known: dict[str, list[str]]) -> Iterator[str]:
    """The path with each value of the names left in it."""
    names = [name for name, values in known.items() if values]
    ways = itertools.product(*(known[name] for name in names))
    for way in itertools.islice(ways, WAYS):
        held = dict(zip(names, way))
        yield PARAMETER.sub(lambda m: held.get(m[1] or m[2], m[0]), path)
