"""The path that an expression of an inline program stands for (US-428).

`Path(".claude") / "settings.json"`, `os.path.join(d, name)`, `f"{d}/x"`, a name that
got one of these before, each item of a loop. It reads tokens, not the language: what
is not explained stays as `$name`."""

from __future__ import annotations

import itertools
import os
import re
from collections.abc import Iterator

from push_guard_values import HOLE, _value, end_of
from self_guard_calls import REACH, STDIN, WAYS, Calls
from self_guard_known import split
from self_guard_signs import ENTRY, HOME_HOLE, KEYED, KEYS, LISTS, TOKEN, goes_on

OWN_FILE = ("__file__", "__filename")
OR = {"or", "if", "else", "||", "??", "?"}
# a call that asks git where the repository, or the hook, is
ASKS = re.compile(r"rev-parse['\",\s]+(--[\w-]+)(?:['\",\s]+([\w./-]+))?")
EXPRESSION = re.compile(r"[$#]?\{\s*([A-Za-z_@$][\w$@]*[.(\[][^{}]{0,200})\}")
DEEP = 4  # names for names
WORK = 20_000  # tokens read for one program: more take too long


class Values(Calls):
    """What the names and the expressions of one program stand for."""

    def name(self, name: str, at: int = 0) -> list[str]:
        """What the name stands for at the end of the program, and what it stood for
        at `at`: a function may run at either time."""
        self.hidden, self.now = set(), len(self.text)
        found, last = self._named(name, 0), self.known.get(name)
        for value in [v for start, v in self.past.get(name, []) if start < at][-1:]:
            if value is not last:
                self.known[name] = value
                found = [*self._named(name, 0), *found]
                self.known[name] = last
        return found

    def items(self, at: int, deep: int = 0) -> list[str]:
        """Each item of the list at `at`, or the one value that stands there."""
        opened = LISTS.match(self.text, at)
        name = re.compile(r"\s*[$@]?(\w+)\s*(?=[:)\]\n]|\Z)").match(self.text, at)
        held = self.known.get(name[1]) if name else None
        if isinstance(held, int) and deep < DEEP:
            return self.items(held, deep + 1)
        if not opened:
            return self._read(at, deep, loop=True)[0]
        return [v for some in self.words(opened.end(), deep) for v in some][:WAYS]

    def words(self, at: int, deep: int = 0, lists: bool = False) -> list[list[str]]:
        """What a call or a list is given, from after its bracket to its end. `lists`:
        a word that is a list stands for each of its items."""
        found, stop = [], at + REACH
        while at < stop:
            start = at
            values, at, sign = self._read(at, deep)
            if lists and LISTS.match(self.text, start):
                values = self.items(start, deep + 1)
            if values != [""] or sign == "," or self.text[start : at - 1].strip():
                found.append(values)
            if sign != ",":
                break
        return found

    def at(self, at: int, deep: int = 0, end: int | None = None) -> list[str]:
        """The values of the expression at `at`, read up to `end`."""
        return self._read(at, deep, end, value=True)[0]

    def _read(
        self,
        at: int,
        deep: int,
        end: int | None = None,
        loop: bool = False,
        value: bool = False,
    ) -> tuple[list[str], int, str]:
        """The values, where they end, and the sign there. `loop`: a `:` ends them;
        `value`: `b =` in it is no word of a call, as in `a = b = "x"`."""
        ways, depth, glue, past = [""], 0, "", at
        others: list[str] = []  # `a or b`, `a if c else b`: each may be it
        asked = False
        for token in TOKEN.finditer(self.text, at, end or at + REACH):
            self.work += 1
            sign = token["sign"]
            if self.work > WORK:
                break
            if token.start() < past:  # what a call was given, already read
                continue
            word = sign or token["name"]
            choice = word in OR or (word == ":" and asked)
            ends = ",;)]}\n:" if loop and not choice else ",;)]}\n"
            if sign and depth <= 0 and sign in ends:
                goes = ways == [""] or goes_on(self.text, token.start(), asked)
                if sign != "\n" or not goes:
                    return _each(others, ways), token.end(), sign
                continue
            if depth <= 0 and choice:
                # what stands before `?` or `else` is the condition
                others += [] if word in ("?", "else") else ways
                ways, glue, asked = [""], "", asked or word == "?"
                continue
            if sign:
                depth += (sign in "([{") - (sign in ")]}")
                glue = {"+": "", "/": "/", ",": "/"}.get(sign, glue)
                continue
            keyed = KEYED.match(self.text, token.end()) if token["name"] else None
            if keyed and value and depth <= 0:
                continue
            if keyed:
                if token["name"] not in KEYS and deep < DEEP:
                    _, past, ends = self._read(keyed.end(), deep + 1)
                    past -= len(ends)
                continue
            whole = self._whole(token, deep)
            depth += token["call"] is not None and not whole
            parts, past = whole or (self._part(token, ways, deep), past)
            if parts is not None:
                ways = _joined(ways, glue, parts)
                glue = "/"
        return _each(others, ways), at + REACH, ""

    def _whole(self, token: re.Match, deep: int) -> tuple[list[str], int] | None:
        """A call, or `paths["x"]`, that is read as one; and where it ends."""
        if deep >= DEEP:
            return None
        if (token["env"] or token["home"]) and token[0].rstrip()[-1] in "'\"":
            return self._default(token, deep)
        call, name = token["call"] or "", token["name"] or ""
        entry = ENTRY.match(self.text, token.end()) if name else None
        if entry:
            values = self._entry(split(name)[0], str(_value(entry[1])), deep)
            return (values, entry.end()) if values is not None else None
        if not call:
            return None
        end = end_of(self.text, token.end()) + 1
        asks = ASKS.search(self.text, token.end(), end)
        if asks:
            said = self.place.asks(asks[1], asks[2] or "")
            return ([said], end) if said else None
        last = call.rpartition(".")[2]
        if last in ("basename", "dirname"):
            values, at, sign = self._read(token.end(), deep + 1)
            while sign == ",":  # `basename(p, '.txt')`
                _, at, sign = self._read(at, deep + 1)
            return [getattr(os.path, last)(v) for v in values], at
        name = re.sub(r"\A(?:self|this|cls)\.", "", call)
        if name in self.returns:
            found = self._returned(name, token.end(), deep)
            if not any("$" in value for value in found):
                return found, end
        return self._listed(token, deep)

    def _part(self, token: re.Match, ways: list[str], deep: int) -> list[str] | None:
        """What one token adds; None: nothing."""
        if token["home"]:
            return ["~"]
        if token["env"]:
            name = token["variable"] or token["dotted"] or token["braced"]
            return self.place.env.get(name) or ["$" + name]
        if token["argument"]:
            return self.given[int(token["argument"]) :][:1] or ["$argv"]
        if token["string"]:
            return self._filled(_value(token["string"]), token.start(), deep)
        if token["call"]:
            return self._called(token["call"], ways, deep)
        name = token["name"]
        if name and name[0] == ".":
            if name == ".parent":
                ways[:] = [os.path.dirname(way) for way in ways]
            return None
        return self._named(name, deep) if name else None

    def _named(self, name: str, deep: int) -> list[str]:
        base, rest = split(name)
        if name in ("sys.argv", "process.argv"):
            return self.given[1:] or ["$argv"]
        if name in STDIN:
            return self._fed()
        if base in OWN_FILE or base == "__dirname":
            file = os.path.join(self.place.here, self.place.file)
            values = [os.path.dirname(file) if base == "__dirname" else file]
        else:
            values = self._ways(base, rest, deep)
        ups = rest.split(".").count("parent")
        for _ in range(ups):
            values = [os.path.dirname(value) for value in values]
        if rest.endswith("name"):  # `p.name`, `entry.name`
            return [os.path.basename(value) for value in values]
        return values

    def _ways(self, base: str, rest: str, deep: int) -> list[str]:
        """What the name holds, or held before a block that may not have run."""
        key = rest.partition(".")[0]
        if base in self.hidden or deep >= DEEP or self.work > WORK:
            return ["$" + base.rpartition(".")[2]]
        if key and base not in self.known and isinstance(self.known.get(key), int):
            base, key = key, ""  # `Config.SETTINGS`, set in the class
        entry = self._entry(base, key, deep) if key and key != "parent" else None
        if entry is not None:  # `files.settings`
            return entry
        if base not in self.known:
            return ["$" + base.rpartition(".")[2]]
        before = [old for end, old in self.earlier.get(base, ()) if self.now >= end]
        ways: list[str] = []
        for held in [self.known[base], *before]:
            if isinstance(held, list):
                ways += held
            elif isinstance(held, tuple):
                ways += self.items(held[0], deep + 1)
            else:
                ways += self.at(held, deep + 1)
        return list(dict.fromkeys(ways))[:WAYS]

    def _holes(self, string: str, at: int, deep: int) -> str:
        """`{os.getcwd()}/x`, `${c.dir}/x`: the first value of each expression."""

        def fill(hole: re.Match) -> str:
            start = self.text.find(hole[0], at)
            if start < 0 or deep >= DEEP:
                return hole[0]
            start += hole.start(1) - hole.start()
            said = self._read(start, deep + 1, start + len(hole[1]))[0]
            return hole[0] if not said[0] or "$" in said[0] else said[0]

        return EXPRESSION.sub(fill, string)

    def _filled(self, string: str, at: int, deep: int) -> list[str]:
        """`{d}/settings.json` with each value of `d`."""
        string = self._holes(HOME_HOLE.sub("~", string), at, deep)
        parts = []
        last = 0
        for hole in HOLE.finditer(string):
            name = hole[1] or hole[2]
            parts.append([string[last : hole.start()]])
            unknown = ["~" if name == "HOME" else hole[0]]  # `expandvars("$HOME/x")`
            parts.append(self._named(name, deep) if name in self.known else unknown)
            last = hole.end()
        parts.append([string[last:]])
        ways = itertools.islice(itertools.product(*parts), WAYS)
        return ["".join(way)[:REACH] for way in ways]


def _each(others: list[str], ways: list[str]) -> list[str]:
    if not others:
        return ways
    return list(dict.fromkeys(filter(None, others + ways)))[:WAYS] or [""]


def _joined(ways: list[str], glue: str, parts: list[str]) -> list[str]:
    pairs: Iterator = itertools.islice(itertools.product(ways, parts), WAYS)
    return [(a + glue + b if a else b)[:REACH] for a, b in pairs]
