"""The commands that a program's text starts: `os.system("git push")`,
`subprocess.run(["git", "push"], cwd="x")`, one call for each of a list (US-427).

It reads calls and strings, not the language: what a program builds is not seen.
`push_guard_values.py` reads the strings, the names and the loops."""

from __future__ import annotations

import itertools
import re
import shlex
from collections.abc import Iterator

from push_guard_values import (
    LOOP,
    REACH,
    SPENT,
    STRING,
    Known,
    end_of,
    given_from,
    held,
    note_loop,
    readings,
    text_of,
)

PROGRAMS = re.compile(r"(python[\d.]*|node|perl|ruby|deno|bun|php|[gmn]?awk)")
# not a pattern's `re.exec(`, nor a database's `db.exec(`
NOT_THESE = r"".join(
    rf"(?<!{name}\.)"
    for name in (r"\bre", "/", "/[gimsuy]", "regex", "regexp", r"\bdb", "database")
    + (r"\bconn", "connection", "cursor", "sqlite", r"\bsql", r"\bpool")
)
# `name =`, `for name in`, or a call that starts another program: `run(`, `system "`
STEP = re.compile(
    LOOP + r"|(?<![\w.])(?P<name>[\w.]+)\s*"
    r"(?::\s*(?P<after>[^=\n(){}'\"]{0,80}?)\s*)?=(?![=>])"
    r"|(?<!\w)(?:system|popen|run|call|check_\w+|get(?:status)?output|capture[23]e?"
    r"|passthru|Deno\.Command"
    rf"|(?:\w+_)?(?:{NOT_THESE}exec(?!ut)|spawn|subprocess)\w*)\s*(?P<open>\()"
    r"|(?<![\w$])\$(?=`)(?P<shell>)"  # Bun's and zx's `$`
    r"|(?<!\w)(?:system|exec)\s+(?=['\"`])",
    re.IGNORECASE,
)
BARE = {"perl", "ruby"}  # they call without brackets: `system "git push"`
# Ruby, Perl and PHP run what stands between backticks; quotes hide them. Each part has
# an end, so that many open ones are read in time
TICKS = re.compile(
    r"\\.|" + STRING + r"|(?<!\w)(?:qx|%x)\s*"
    r"(?:\(([^)]{0,2000})\)|\{([^}]{0,2000})\}|\[([^\]]{0,2000})\])"
)
TICKED = BARE | {"php"}
# the first thing a call is given: `cmd`, `args=cmd`, `cmd.split()`, `shlex.split(cmd)`
VARIABLE = re.compile(
    r"\s*(?:args\s*=\s*)?(?:(?:shlex\.)?split\(\s*)?[$@]?([\w.]+?)(?:\.split\(\s*\))?"
    r"\s*[,)]"
)
AGAIN = r"\s*(?:shlex\.split\(\s*{0}\s*\)|{0}\.split\(\s*\))"  # `c = c.split()`
AFTER = re.compile(r"\)[\w.]{0,40}\s+(?=for\s)")  # `[run(c) for c in [...]]`
SEVERAL = re.compile(r"[ \t]*((?:\w+[ \t]*,[ \t]*)+)\Z")  # `r, b = "origin", "main"`
# one value of several, and what stands after the last one
WORD = re.compile(rf"\s*(?:[fFrRbBuU]{{0,2}}(?:{STRING})|[\w.]+)")
LAST = re.compile(r"[\])]?[ \t]*(?:[;\n#]|\Z)")
NEAR = 200  # characters before a name in which the other ones stand
FOLDER = re.compile(rf"\bcwd['\"]?\s*[=:]\s*({STRING}|[\w.]+)")
ENTERS = re.compile(rf"\bchdir\s*\(\s*({STRING}|[\w.]+)", re.IGNORECASE)
GIT = re.compile(r"\$\w*git(?!hub|lab)\w*", re.IGNORECASE)  # `[GIT_BIN, "push"]`
CALLS = 1000  # calls read of one program: more take too long


def started(text: str, name: str) -> Iterator[tuple[str, str]]:
    """Each command that the program `name` starts, and the folder it is given."""
    ticked = ((command, "") for command in _ticked(text)) if name in TICKED else ()
    found = _commands(text, name in BARE)
    return itertools.islice(itertools.chain(ticked, found), CALLS)


def _ticked(text: str) -> Iterator[str]:
    for part in TICKS.finditer(text):
        if part[0][0] not in "'\"\\":
            yield part[1] or part[2] or part[3] or part[0][1:-1]


def _commands(text: str, bare: bool) -> Iterator[tuple[str, str]]:
    known: Known = {SPENT: [0]}
    moves = [(m.start(), m[1]) for m in ENTERS.finditer(text)]
    for step in STEP.finditer(text):
        if step["name"]:
            _name(step, text, known)
        elif step["each"] or step["perl"]:
            note_loop(step, known)
        elif step["open"] is not None or step["shell"] is not None or bare:
            entered = [name for start, name in moves if start < step.end()][-1:]
            for given, folder in _calls(text, step, dict(known), "".join(entered)):
                yield _command(given), folder


def _name(step: re.Match, text: str, known: Known) -> None:
    """`name = ...`; of `if x: cmd = ...` both words may be the name."""
    near = max(0, step.start() - NEAR)
    line = text.rfind("\n", near, step.start()) + 1 or near
    others = SEVERAL.match(text, line, step.start())
    if others and _plain(text, step.end()):  # not `r, b = pick("a", "b")`
        names = [*re.findall(r"\w+", others[1]), step["name"]]
        words = given_from(text, step.end(), 0, known)
        if len(words) == len(names):  # not `cmd, end=""`, on a line of a call
            for name, word in zip(names, words):
                known[name] = [word]
                known.pop("for " + name, None)
            return
    for name in (step["name"], *(step["after"] or "").split()[-1:]):
        again = re.compile(AGAIN.format(re.escape(name)))
        if not again.match(text, step.end()):
            known[name] = step.end()
            known.pop("for " + name, None)


def _plain(text: str, at: int) -> bool:
    """Whether only strings and names stand there: `"a", b`. One at a time, as a pattern
    for all of them tries each string in many ways."""
    opened = re.compile(r"\s*[\[(]").match(text, at)
    word = WORD.match(text, opened.end() if opened else at)
    while word:
        comma = re.compile(r"\s*,").match(text, word.end())
        if not comma:
            return bool(LAST.match(text, word.end()))
        word = WORD.match(text, comma.end())
    return False


def _calls(
    text: str, step: re.Match, known: Known, entered: str
) -> Iterator[tuple[list[str], str]]:
    """The words the call is given, and its folder (its own, or the one `entered`
    before), for each item of the loops whose names it uses."""
    at, depth = step.end(), 1 if step["open"] else 0
    stop = end_of(text, at) if depth else min(len(text), at + REACH)
    after = AFTER.match(text, stop)
    loop = STEP.match(text, after.end()) if after else None
    ways = [known]
    if loop and loop["each"]:
        note_loop(loop, inner := dict(known))
        # on a line of its own, the loop may be the next one
        ways = [known, inner] if "\n" in after[0] else [inner]
    named = VARIABLE.match(text, at)
    used = text[at:stop] + (_line(text, known.get(named[1])) if named else "")
    used += f" {entered}"
    for now in itertools.chain(*(readings(text, used, way) for way in ways)):
        words = held(named[1], text, now) if named else []
        if len(words) == 1 and " " not in words[0]:  # the program's name alone
            words = []
        folder = FOLDER.search(text, at, stop)
        yield (
            words or given_from(text, at, depth, now),
            text_of(folder[1] if folder else entered, text, now),
        )


def _line(text: str, at: int | list | None) -> str:
    """The rest of the line on which a name got its value."""
    if not isinstance(at, int):
        return ""
    return text[at : at + REACH].lstrip("\n").partition("\n")[0]


def _command(given: list[str]) -> str:
    """One text for a shell. `execvp("git", ["git", ...])` names the program twice."""
    named = ["git" if GIT.fullmatch(word) else word for word in given[:1]] + given[1:]
    words = list(itertools.dropwhile(lambda w: not w or w[0] == "$", named))
    if words and re.search(r"\s", words[0].strip()):  # a line for a shell, not a word
        return words[0]
    if words[1:2] == words[:1]:
        words = words[1:]
    return shlex.join(words)
