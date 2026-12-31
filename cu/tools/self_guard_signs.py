"""The signs by which the self guard reads an inline program, and where in it a name is
really set (US-428). `self_guard_values.py` says what an expression stands for."""

from __future__ import annotations

import bisect
import itertools
import re
from collections.abc import Callable
from typing import NamedTuple

from push_guard_values import LOOP, STRING
from self_guard_comments import STRING as QUOTED

OF = r"(?:\w{1,40}\.){0,3}"  # `pathlib.Path.home()`
OF_OS = rf"(?:{OF}|require\(\s*['\"](?:node:)?os['\"]\s*\)\.)"


def _reads(variable: str) -> str:
    """`environ["X"]`, `environ.get("X", "y")`, `ENV.fetch("X")`."""
    return (
        rf"{OF}(?:environ|env|ENV|getenv)(?:\.(?:get|fetch))?"
        rf"[(\[]\s*['\"]{variable}['\"]\s*(?:[\])]|(?=,))"  # a default is read apart
    )


HOME = (
    _reads("HOME")
    + rf"|{OF}env\.HOME\b|\$ENV\{{HOME\}}|{OF}Path\.home\(\)|Dir\.home\b(?:\(\))?"
    rf"|{OF_OS}(?:homedir\(\)|userInfo\(\)\.homedir\b)"
)
VARIABLE = (  # also `process.env.X`, `$ENV{X}`
    _reads(r"(?P<variable>\w+)")
    + rf"|{OF}env\.(?P<dotted>[A-Z_]\w*)\b|\$ENV\{{(?P<braced>\w+)\}}"
)
# in a string: `{Path.home()}`, `${os.homedir()}`, `#{Dir.home}`; Perl's `$ENV{HOME}`
HOME_HOLE = re.compile(rf"[$#]?\{{\s*(?:{HOME})\s*\}}|\$ENV\{{HOME\}}")
TOKEN = re.compile(
    rf"(?P<home>{HOME})|(?P<env>{VARIABLE})|(?:sys|process)\.argv\[(?P<argument>\d)\]"
    rf"|[fFrRbBuU]{{0,2}}(?P<string>{STRING})"
    r"|(?P<call>[$@]?\.?[A-Za-z_][\w.]*)[ \t]*\(|(?P<name>[$@]?\.?[A-Za-z_][\w.]*)"
    r"|(?P<sign>\|\||\?\??|[\[\](){},;+/\n:])"
)
ASSIGNED = re.compile(
    r"(?<![\w.])[$@]?(?P<name>(?:(?:self|cls|this)\.)?[A-Za-z_]\w*)[ \t]*"
    # `p: str = `; in `p: str, d=` the comma ends what belongs to `p`
    r"(?::(?:[^=\n(){}'\",\[]|\[[^=\n(){}'\"\]]{0,80}\]){0,80})?"
    r"(?P<more>\+|/|\.|\|\||\?\?)?=(?![=>~])[ \t]*"
)
# `files.append(p)`, `files.push(p)`: one more item
ADDED = r"(?<![\w.])(?P<list>[A-Za-z_]\w*)\.(?:append|push|add|extend)\([ \t]*"
STEP = re.compile(f"{LOOP}|{ASSIGNED.pattern}", re.IGNORECASE)
LISTS = re.compile(r"\s*(?:(?:sorted|list|tuple|set|reversed|qw)\s*)?([\[(])")
# a word of a call by its name: `rmtree(path="x", ignore_errors=True)`
KEYED = re.compile(r"\s*=(?![=>~])\s*")
KEYS = {"path", "src", "dst", "file", "filename", "target", "name", "top"}
# `import shutil as sh`, `f = require("fs")`: another name for a module of files
RENAMED = re.compile(
    r"\bimport\s+(?:os|shutil|io|codecs)\s+as\s+(\w+)"
    r"|\b(\w+)\s*=\s*require\(\s*['\"](?:node:)?(?:graceful-)?fs(?:-extra|/promises)?['\"]"
    r"|\bpromises\s*(?::|as)\s*(\w+)\s*[,}]"
    r"|\bimport\s+(?:\*\s+as\s+)?(\w+)\s+from\s+['\"](?:node:)?fs(?:-extra|/promises)?['\"]"
)
ENTRY = re.compile(rf"\[\s*({STRING}|\d)\s*\]")  # `paths["settings"]`
# `const path = require('path')`: a module, no path
MODULE = re.compile(
    r"(?:await\s+)?(?:require|import)\([^()\n]*\)[.\w]*\s*(?:[;,\n]|\Z)"
)
SEVERAL = re.compile(r"(?:\A|[;\n])[ \t]*((?:\w+[ \t]*,[ \t]*)+)\Z")  # `p, text = `
BRACKET = re.compile(r"[()\[\]{}]")
LINE = re.compile(r"\n([ \t]*)(?=[^\s)}\]])")
SIGN = re.compile(r"[(\[{)\]},;\n]")
INDENT = re.compile(r"[ \t]*")
ONE_LINE = re.compile(r"[ \t}]*(?:if|elif|else|for|while|try|except)\b.*\S")
WITH = re.compile(r"[ \t]*(?:async\s+)?with\b")  # its block always runs
LINES = 2000  # read of one block
NEAR = 200  # characters before a name in which the other ones stand


class Place(NamedTuple):
    """Where a program runs, and what the call hands to it."""

    here: str = "."
    file: str = ""  # its own name; "": it has none
    fed: str | None = None  # what it reads
    env: dict = {}  # noqa: RUF012  (never changed)
    asks: Callable[[str, str], str | None] = lambda flag, path: None  # git rev-parse


# what goes on in the next line: `a +`, `a \\`, and `? b`, `+ b` there
GOES_ON = re.compile(r"[+\\?&|/][ \t]*\Z")
STARTS_ON = re.compile(r"\s*(?:[?+.&]|\|\|)")
AFTER = re.compile(r"\s*:")  # `? a` and then `: b`
# `$p = "x" if $dry;`: it may not run
LATER = re.compile(r"[^;\n]*?[ \t](?:if|unless)\b(?![^;\n]*\belse\b)[^;\n]*")


def goes_on(text: str, at: int, asked: bool) -> bool:
    """The line end at `at` does not end the expression that stands before it."""
    if GOES_ON.search(text, max(0, at - NEAR), at) or STARTS_ON.match(text, at):
        return True
    return asked and AFTER.match(text, at) is not None


class Plain:
    """The text, already without comments, its strings blanked at equal length."""

    def __init__(self, text: str) -> None:
        self.source = text
        self.text = QUOTED.sub(lambda at: "x" * len(at[0]), text)
        self.places, self.inner = [0], [""]  # from each place on, the open bracket
        self.deep = [0]  # and how many are open
        opened: list[str] = []
        for at in BRACKET.finditer(self.text):
            if at[0] in "([{":
                opened.append(at[0])
            elif opened:
                opened.pop()
            self.places.append(at.end())
            self.inner.append(opened[-1] if opened else "")
            self.deep.append(len(opened))

    def says(self, at: int) -> bool:
        """What stands at `at` is the program's own, not a string's."""
        return self.text[at] == self.source[at]

    def closed(self, at: int) -> int:
        """Where the bracket closes that is open at `at`."""
        i = bisect.bisect_right(self.places, at) - 1
        after = range(i + 1, min(len(self.places), i + LINES))
        ends = (self.places[j] for j in after if self.deep[j] < self.deep[i])
        return next(ends, len(self.text)) if self.deep[i] else len(self.text)

    def ends(self, at: int) -> int:
        """Where the expression at `at` ends."""
        depth = 0
        for sign in itertools.islice(SIGN.finditer(self.text, at), LINES):
            depth += (sign[0] in "([{") - (sign[0] in ")]}")
            if depth < 0:
                return sign.start()
            if depth or sign[0] not in ",;\n":
                continue
            if sign[0] != "\n" or not goes_on(self.text, sign.start(), True):
                return sign.start()
        return len(self.text)

    def loop(self, at: int) -> int:
        """Where the loop ends whose `for` stands at `at`: there its name ends too."""
        first = self.text.rfind("\n", 0, at) + 1
        before = self.text[first:at].rstrip()
        if before and before[-1] not in ";{}:":  # `[f(x) for x in d]`
            return self.closed(at)
        head = re.compile(r"for(?:each)?\s*(?:my\s+\$\w+\s*)?\(").match(self.text, at)
        if head:  # `for (const x of d) { ... }`
            block = re.compile(r"\s*\{").match(self.text, self.closed(head.end()))
            if block:
                return self.closed(block.end())
        indent = len(INDENT.match(self.text, first)[0])
        for line in itertools.islice(LINE.finditer(self.text, at), LINES):
            if len(line[1]) <= indent:
                return line.start()
        return len(self.text)

    def sets(self, step: re.Match) -> bool:
        """`name =` sets a name: it is no text, no comment, no `f(name=x)`."""
        start, end = step.span("name")
        if self.text[start:end] != self.source[start:end]:
            return False
        inner = self.inner[bisect.bisect_right(self.places, start) - 1]
        return inner != "(" or ":=" in step[0]

    def several(self, start: int) -> list[str]:
        """The names before the last one of `p, text = `."""
        near = self.text[max(0, start - NEAR) : start]
        found = SEVERAL.search(near)
        return re.findall(r"\w+", found[1]) if found else []

    def block(self, at: int) -> int:
        """Where the block ends that holds the line at `at`: a value set in it may not
        hold past that. The end of the text for a line that always runs."""
        first = self.text.rfind("\n", 0, at) + 1
        later = LATER.match(self.text, at)
        if later:
            return later.end()
        if self.inner[bisect.bisect_right(self.places, at) - 1] == "{":
            return self.closed(at)
        if ONE_LINE.match(self.text, first, at):  # `if x: p = "y"`
            end = self.text.find("\n", at)
            return len(self.text) if end < 0 else end
        indent = len(INDENT.match(self.text, first)[0])
        while indent and (outer := self._with(first, indent)):
            first, indent = outer
        if indent:
            lines = LINE.finditer(self.text, at)
            for line in itertools.islice(lines, LINES):
                if len(line[1]) < indent:
                    return line.start()
        return len(self.text)

    def _with(self, first: int, indent: int) -> tuple[int, int] | None:
        """The `with` whose block holds the line at `first`, and its own indent."""
        for _ in range(NEAR):
            if not first:
                return None
            first = self.text.rfind("\n", 0, first - 1) + 1
            own = len(INDENT.match(self.text, first)[0])
            if own < indent and self.text[first + own] != "\n":
                return (first, own) if WITH.match(self.text, first) else None
        return None
