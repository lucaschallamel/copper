"""What a command changes for the ones after it: folder, variables, aliases, the
numbered arguments (US-427). `shell_walker.py` calls `follow` once for each command."""

from __future__ import annotations

import os
import re
import shlex

from shell_reader import Command
from shell_state import (
    EXPORTED,
    GAP,
    LONGEST,
    SHOPT,
    WAYS,
    State,
    items,
    joined,
    splitter,
)
from shell_wrappers import ASSIGNED, KEYWORDS, options

LOOPS = {"while", "until", "for", "select"}
OPENED = LOOPS | {"done"}
DECLARES = {"export", "local", "declare", "readonly", "typeset"}
LOCAL = {"local", "declare", "typeset"}  # in a function, they end with it
READ_VALUE = {"-p", "-d", "-n", "-N", "-t", "-u", "-i"}
MAP_VALUE = {"-d", "-n", "-O", "-s", "-u", "-C", "-c"}  # `mapfile -t`: no value
ARRAY_OPTION = re.compile(r"-[a-z]*a")
ARGUMENTS = [*map(str, range(1, 10)), "@"]
STACK = "pushd "  # in `State.env`, as `OLDPWD`: where `popd` goes back to


def arguments(words: list[str], state: State) -> None:
    """The words that `$1`, `$2` and `$@` stand for from now on."""
    for name in ARGUMENTS:
        state.env.pop(name, None)
    state.env.update({str(i): [word] for i, word in enumerate(words[:9], 1)})
    state.env["@"] = [joined(words)]


def _assign(ways: list[list[str]], state: State) -> None:
    """Each reading of the command may give the name another value."""
    now: dict[str, dict[str, None]] = {}
    for way in ways:
        for given in filter(None, map(ASSIGNED.fullmatch, way)):
            name, value = given[1], given[2]
            if value[:1] == GAP:
                value = joined(items(value))
            adds = given[0][len(name)] == "+"  # `ARGS+=" main"`, `ARGS+=(main)`
            for before in state.env.get(name, [""]) if adds else [""]:
                if value[:1] == GAP and before and before[:1] != GAP:
                    before = GAP + before
                if len(now.setdefault(name, {})) < WAYS:
                    now[name][before + value] = None
    state.env.update({name: state.kept(list(now[name])) for name in now})


def _declare(ways: list[list[str]], state: State) -> None:
    words = ways[-1]
    names = [w.partition("=")[0] for w in words[1:]]
    if words[0] in LOCAL and state.locals:
        for name in names:
            state.locals[-1].setdefault(name, state.env.get(name))
    _assign([way[1:] for way in ways], state)
    if words[0] == "export" or "-x" in words:
        state.env.update({EXPORTED + name: [] for name in names})


def _unset(words: list[str], fed: str | None, state: State) -> None:
    for name in words[1:]:
        state.env.pop(name, None)
        state.env.pop(EXPORTED + name, None)


def _alias(words: list[str], fed: str | None, state: State) -> None:
    pairs = (w.partition("=") for w in words[1:])
    state.alias.update({name: to for name, eq, to in pairs if eq})


def _for(words: list[str], fed: str | None, state: State) -> None:
    if words[2:3] == ["in"]:
        state.env[words[1]] = words[3 : 3 + WAYS]
    elif len(words) == 2 and "@" in state.env:  # `for b; do`
        state.env[words[1]] = items(state.env["@"][0])[:WAYS]


def _cd(ways: list[list[str]], state: State) -> None:
    """Each reading may end in another folder: `for d in a b; do cd $d`."""
    before, found = state.folders, []
    last = [place for place in state.env.get("OLDPWD", []) if place[:1] != "$"]
    for words in reversed(ways):  # the last one first: it is `state.here`
        kept = [w for w in words[1:] if w == "-" or not w.startswith("-")]
        to = "".join(kept[:1]) or "~"
        if words[0] == "popd":
            found += state.env.get(STACK) or before
        elif to == "-":
            found += last or before
        elif "$" in to or (words[0] == "pushd" and not kept):
            found += before
        else:
            to = os.path.expanduser(to.replace("\0", ""))
            found += [  # a folder past the longest path is not there: it stays
                os.path.normpath(os.path.join(here, to))
                if len(here) + len(to) < LONGEST
                else here
                for here in before
            ]
    if ways[-1][0] == "pushd":  # shortcut: one folder deep, until a call needs two
        state.env[STACK] = before
    state.env["OLDPWD"] = before
    state.folders = found


def _set(words: list[str], fed: str | None, state: State) -> None:
    if "--" in words:
        arguments(words[words.index("--") + 1 :], state)


def _shift(words: list[str], fed: str | None, state: State) -> None:
    by = int(words[1]) if re.fullmatch(r"[0-9]{1,6}", "".join(words[1:2])) else 1
    if "@" in state.env:
        arguments(items(state.env["@"][0])[by:], state)


def _parts(line: str, cut: re.Pattern | None, most: int = 0) -> list[str]:
    """A line as `read` splits it, in at most `most` parts."""
    line = line.strip()
    return cut.split(line, maxsplit=max(0, most - 1)) if cut and most != 1 else [line]


def _read(words: list[str], fed: str | None, state: State, cut) -> None:
    """`read`: each line is one reading, as in `... | while read b`."""
    values = READ_VALUE if words[0] == "read" else MAP_VALUE
    names = words[options(words, 1, values) :]
    if fed is None:
        return
    names = names or ["REPLY" if words[0] == "read" else "MAPFILE"]
    lines = fed.splitlines()[:WAYS] or [""]
    if words[0] != "read":  # `mapfile`, `readarray`
        state.env[names[-1]] = [joined(lines)]
    elif any(map(ARRAY_OPTION.fullmatch, words[1:])):
        state.env[names[0]] = [joined(_parts(line, cut)) for line in lines]
    else:
        parts = [_parts(line, cut, len(names)) for line in lines]
        for at, name in enumerate(names):
            state.env[name] = ["".join(p[at : at + 1]).rstrip() for p in parts]


def _shopt(words: list[str], _: str | None, state: State) -> None:
    """`shopt -s dotglob`: kept beside the variables, so it ends with them."""
    if words[1:2] in (["-s"], ["-u"]):
        for name in words[2:]:
            state.env[SHOPT + name] = ["1" if words[1] == "-s" else "0"]


CHANGES = {
    "shopt": _shopt,
    "unset": _unset,
    "alias": _alias,
    "for": _for,
    "set": _set,
    "shift": _shift,
}
READS = {"read", "mapfile", "readarray"}
MOVES = {"cd", "pushd", "popd"}


def follow(
    read: list[tuple[list[str], list[str]]], fed: str | None, state: State
) -> None:
    """`read`: each reading of the command, as what stands before the program, and the
    program with its words."""
    before, words = read[-1]
    ways = [way for _, way in read if way]
    if not words:
        _assign([prefix for prefix, _ in read], state)
    elif words[0] in DECLARES:
        _declare(ways, state)
    elif words[0] in MOVES:
        _cd(ways, state)
    elif words[0] in READS:  # `IFS=, read a b`
        own = [word[4:] for word in before if word.startswith("IFS=")]
        _read(words, fed, state, splitter(own[-1:] or state.env.get("IFS")))
    elif words[0] in CHANGES:
        CHANGES[words[0]](words, fed, state)


def looped(found: list[Command]) -> None:
    """`while read f; do ...; done < l`: the `read` gets what stands after `done`."""
    opened: list[Command] = []
    for command in found:
        words = command.words  # `then while read f`, `do for i in`
        first = next(([w] for w in words if w not in KEYWORDS - OPENED), [])
        if first and first[0] in LOOPS:
            opened.append(command)
        elif first == ["done"] and opened:
            start = opened.pop()
            given = command.reads is not None or command.fed is not None
            if given and "while" in start.words[:3] and not start.inner:
                start.reads, start.fed = command.reads, command.fed
                start.inner = command.inner


def aliased(words: list[str], state: State) -> list[str]:
    value = state.alias.get(words[0]) if words else None
    if value is None:
        return words
    try:
        return [*shlex.split(value), *words[1:]]
    except ValueError:
        return words
