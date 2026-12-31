"""What a function of an inline program is given at its calls (US-428 S4 #5).

`def save(path, data): open(path, "w")`, then `save(".claude/settings.json", "{}")`: the
`$path` of the first stands for the string of the second. What a call gives is read at
the call, with the names known there: a script often sets them below its functions."""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from typing import NamedTuple

from self_guard_calls import PARAMETER, named_ways
from self_guard_values import Values

PARAMETERS = r"\((?P<{}>[^()]*(?:\([^()]*\)[^()]*)*)\)"
FUNCTION = re.compile(
    r"\b(?:def|function|sub)\s+(?P<name>[A-Za-z_]\w*)\s*"
    + PARAMETERS.format("given")
    # `const save = (path, data) =>`, `const save = path =>`, `save = lambda path:`
    + r"|\b(?P<arrow>[A-Za-z_]\w*)\s*=\s*(?:async\s*)?(?:function\s*)?(?:"
    + PARAMETERS.format("list")
    + r"\s*(?:=>|\{)|(?P<one>\w+)\s*=>|lambda\s+(?P<few>[\w\s,*]+):)"
)
SAID = ("given", "list", "one", "few")
CALL = re.compile(r"(?P<of>[\w)\]]\.)?\b(?P<name>[A-Za-z_]\w*)\s*\(")
OWN = re.compile(r"\b(?:self|cls|this)\.\Z")
BUILT_IN = {"open", "write", "remove", "copy", "move", "replace", "unlink", "delete"}
LINE = re.compile(r"\n([ \t]*)(?=[^\s)}\]])")
INDENT = re.compile(r"[ \t]*")
# `def f(p): os.remove(p)`; Ruby's `def f(p); File.delete(p); end`
ONE_LINE = re.compile(r"\s*(?:->[^:\n]*)?:[ \t]*[^\s][^\n]*|[^\n]*?\bend\b")
SIGN = re.compile(r"[(\[{)\]},;\n]")
CLASS = re.compile(r"\bclass\s+(\w+)")
RETURN = re.compile(r"\breturn\b[ \t]*(?=[^\s;}])")
SIGNS = 2000  # brackets, commas and line ends read of one function
FUNCTIONS = 1000  # read of one program
LINES = 2000  # of one function
CALLS = 32  # places read that call one function
DEEP = 3  # functions that hand the path on
WORK = 1000  # paths filled in for one program
REST = -2  # in `Function.defaults`


class Function(NamedTuple):
    signed: int  # where its signature starts
    start: int  # where its body starts
    end: int
    name: str
    defaults: dict[str, int]  # each parameter, and where its default stands, or -1


def _expression(plain: str, start: int) -> int | None:
    """Where the braces, or the expression, that start there end; None: not found."""
    ahead = plain[start : start + SIGNS]
    start += len(ahead) - len(ahead.lstrip())
    braces, depth = plain[start : start + 1] == "{", 0
    for sign in itertools.islice(SIGN.finditer(plain, start), SIGNS):
        if sign[0] in "([{":
            depth += 1
        elif sign[0] in ")]}":
            depth -= 1
            if depth < 0 or (braces and not depth):
                return sign.start() + braces
        elif not depth:
            return sign.start()
    return None


def _end(plain: str, at: re.Match) -> int:
    """Where the function ends (`plain`: the text, its strings and comments blanked)."""
    if at[0].startswith("def"):
        same_line = ONE_LINE.match(plain, at.end())
        if same_line:
            return same_line.end()
    else:
        body = at.end() - at[0].endswith("{")
        end = _expression(plain, body)
        if end is not None:
            return end
    # the first line after it that is not indented deeper
    first = plain.rfind("\n", 0, at.start()) + 1
    indent = len(INDENT.match(plain, first)[0])
    for line in itertools.islice(LINE.finditer(plain, at.end()), LINES):
        if len(line[1]) <= indent:
            return line.start()
    return len(plain)


def _function(plain: str, at: re.Match) -> Function:
    group = next((g for g in SAID if at[g] is not None), "given")
    defaults, start = {}, at.start(group)
    for part in at[group].split(","):
        name = re.search(r"\w+", part)  # `path: str = "x"`, `*paths`
        if name:
            equals = part.find("=")
            defaults[name[0]] = start + equals + 1 if equals >= 0 else -1
            if part.strip()[:1] in "*.":  # `*paths`, `...paths`: all that is left
                defaults[name[0]] = REST
        start += len(part) + 1
    if next(iter(defaults), "") in ("self", "cls"):
        del defaults[next(iter(defaults))]
    name = at["name"] or at["arrow"]
    if name == "__init__":  # `Settings()` calls it
        name = (CLASS.findall(plain, 0, at.start()) or [name])[-1]
    return Function(at.start(), at.end(), _end(plain, at), name, defaults)


class Helpers:
    """The functions of one program. `reach` goes through the text with `Values`, then
    `filled` answers."""

    def __init__(self, values: Values) -> None:
        self.values, self.work, self.filling = values, 0, 0
        found = itertools.islice(FUNCTION.finditer(values.text), FUNCTIONS)
        plain = values.plain.text
        self.functions = [_function(plain, at) for at in found]
        self.classes = set(CLASS.findall(plain)) if "class" in plain else set()
        self._returns(plain)
        by_name = {function.name: function for function in self.functions}
        values.tells = lambda name, at, deep: self._told(by_name[name], at, deep)
        self.around: list[Function] = []
        self.left = iter(self.functions)
        self.coming = next(self.left, None)
        self.given: dict[str, list[tuple[int, dict[str, list[str]]]]] = {}
        self.calls = self._calls() if self.functions else iter(())
        self.called = next(self.calls, None)

    def _returns(self, plain: str) -> None:
        """Where each function writes what it gives back."""
        for at in RETURN.finditer(plain):
            around = [f for f in self.functions if f.start <= at.start() < f.end]
            if around:
                self.values.returns.setdefault(around[-1].name, []).append(at.end())
        for f in self.functions:  # `const file = () => ".x"`
            if plain[f.signed : f.start].endswith(("=>", ":")):  # a lambda's
                if plain[f.start : f.end].lstrip()[:1] != "{":
                    self.values.returns.setdefault(f.name, []).append(f.start)

    def _calls(self) -> Iterator[tuple[int, Function]]:
        """Where the words start of each call of a function."""
        by_name = {function.name: function for function in self.functions}
        text = self.values.text
        for at in CALL.finditer(text):
            function = by_name.get(at["name"])
            if function is None or self.signs(at.start("name")):
                continue
            # `f.write(text)` is a file's own, not the program's `write`
            near = text[max(0, at.start("name") - len(" self.")) : at.start("name")]
            other = at["of"] and not OWN.search(near)
            if not (other and at["name"] in BUILT_IN):
                yield at.end(), function

    def signs(self, at: int) -> bool:
        """`at` stands in a signature: `path="x"` there sets no name."""
        near = [f for f in (*self.around[-1:], self.coming) if f]
        return any(f.signed <= at < f.start for f in near)

    def reach(self, at: int) -> None:
        """Read the calls up to `at`, each with the names known there."""
        while self.called and self.called[0] <= at:
            start, function = self.called
            self._enter(start)
            told = self.given.setdefault(function.name, [])
            if len(told) < CALLS:
                told.append((start, self._told(function, start)))
            self.called = next(self.calls, None)
        self._enter(at)

    def _enter(self, at: int) -> None:
        """Hide the names that the function around `at` is given."""
        around = [f for f in self.around if at < f.end]
        while self.coming and self.coming.signed <= at:
            around += [self.coming] if at < self.coming.end else []
            self.coming = next(self.left, None)
        if around != self.around:
            self.around = around
            self.values.hidden = {n for f in around for n in f.defaults}

    def _told(
        self, function: Function, start: int, deep: int = 0
    ) -> dict[str, list[str]]:
        """What this call gives, by parameter."""
        values, told = self.values, {}
        values.work, self.work = self.work, values.work  # its own limit
        values.now = start
        words = values.words(start, deep, lists=True)
        keyed = "=" in values.text[start : values.text.find(")", start) + 1]
        for i, (name, default) in enumerate(function.defaults.items()):
            key = re.compile(rf"[^()]*?\b{name}\s*=(?!=)\s*") if keyed else None
            at = key.match(values.text, start) if key else None  # `save(path="x")`
            if default == REST:
                told[name] = [value for word in words[i:] for value in word]
            elif at or i >= len(words):
                place = at.end() if at else default
                told[name] = values.at(place, deep) if place >= 0 else []
            else:
                told[name] = words[i]
        values.work, self.work = self.work, values.work
        return told

    def filled(self, path: str, at: int, deep: int = 0) -> Iterator[str]:
        """The path, written at `at`, with what each call gives for its names."""
        self.filling += 1
        names = {m[1] or m[2] for m in PARAMETER.finditer(path)}
        if not names or deep >= DEEP or self.filling > WORK:
            yield path
            return
        calls = self._given(names, at)
        if calls is None:  # a name of the program that is set further down
            known = {n: self.values.name(n) for n in names & self.values.known.keys()}
            yield from named_ways(path, known) if known else [path]
        elif not calls:
            yield path
        for start, told in calls or []:
            for whole in named_ways(path, {n: told[n] for n in names if n in told}):
                yield from self.filled(whole, start, deep + 1)

    def _given(self, names: set[str], at: int) -> list | None:
        """The calls of the function around `at` that is given one of the names."""
        around = [f for f in self.functions if f.start <= at < f.end]
        for function in reversed(around):
            if names & function.defaults.keys():
                return self.given.get(function.name, [])
        for function in self.functions:  # `self.file = path`, used by a method
            if function.name in self.classes and names & function.defaults.keys():
                return self.given.get(function.name, [])
        return None

    def command(self, text: str, at: int) -> list[str]:
        """A command that the program starts at `at`, with what its names stand for."""
        known: dict[str, list[str]] = {}
        for name in {m[1] or m[2] for m in PARAMETER.finditer(text)}:
            if name in self.values.known:
                known[name] = self.values.name(name, at)
                continue
            told = [
                t
                for f in self.functions
                if name in f.defaults
                for _, t in self.given.get(f.name, [])
            ]
            known[name] = [v for t in told for v in t.get(name, [])]
        return list(named_ways(text, known))
