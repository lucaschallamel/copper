"""Which guarded file a `find ... -delete` or `find ... -exec rm {}` reaches (US-428).

Its expression is tried on each guarded path that exists, and on the folders above it. A
test that is not read, such as `-newer`, counts as not met, because the guard refuses
only what it recognises. It counts as met in two cases: beside a test that names the
guarded path, and for a `find` that starts in a guarded folder, as nearly all it can
meet there is guarded (S4 #6)."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterator
from fnmatch import fnmatchcase
from pathlib import Path

from push_guard_git import read_git
from self_guard_git import git_written
from self_guard_lines import Named
from self_guard_paths import GLOB, inside, names
from self_guard_search import searched
from self_guard_state import Guard
from self_guard_words import braced
from self_guard_writes import written
from shell_state import State
from shell_walker import walk
from shell_wrappers import name_of

STARTS = {"-exec", "-execdir", "-ok", "-okdir"}
BY_NAME = {"-name", "-iname"}
BY_PATH = {"-path", "-ipath", "-wholename", "-iwholename"}
BY_REGEX = {"-regex", "-iregex"}
PRINTS = {"-print", "-print0", "-ls"}
ENDED = PRINTS | {"-delete"}  # without one of them, what is met is printed
MET = PRINTS | {"-depth", "-mount", "-xdev", "-true"}
MET |= {"-prune", "-delete", "-a", "-and", "-quit"}
MET |= {"-noleaf", "-follow", "-nowarn", "-daystart"}
ONE_VALUE = {"-mindepth", "-regextype", "-printf"}
VALUED = BY_NAME | BY_PATH | BY_REGEX | ONE_VALUE | {"-type", "-maxdepth"}
# no copy: `/tmp/{}`, `{}.bak`
ITSELF = re.compile(r"(?:\$\{?PWD\}?/|\./)*\{\}(?:/.*)?")
MOST_FILES = 20_000  # tried in the plugin cache; past them the expression counts as met
MOST_NAMES = 1000  # printed of those
OR, NOT, ENDS = {"-o", "-or"}, {"!", "-not"}, {";", "+"}


def _split(args: list[str]) -> tuple[list[str], list[str]]:
    """The folders it starts in, and its expression."""
    i = 0
    while i < len(args) and re.fullmatch(r"-(?:[LHPD]|O\d?)", args[i]):
        i += 1 + (args[i] == "-D")
    start = i
    while i < len(args) and args[i][:1] not in ("-", "(", "!"):
        i += 1
    return args[start:i] or ["."], args[i:]


def _changes(program: list[str], here: str) -> bool:
    """It changes the `{}` it is given, also as the `$1` of `sh -c 'rm "$1"' _ {}`, or
    as the `$0` of `sh -c 'rm "$0"' {}`."""
    after = [*program[1:], ""]
    words = [w.replace("$0", x) if x == "{}" else w for w, x in zip(program, after)]
    for run in walk(shlex.join(words), State(".")):
        paths = run.writes + (written(run.words, ".") if run.words else [])
        if run.words and name_of(run.words[0]) == "git":
            paths += git_written(read_git(run.words, ".", {}, {}))
        for path in paths:  # the shared reader fills in `$PWD/{}`
            mine = path[len(here) + 1 :] if path.startswith(here + "/") else path
            if ITSELF.fullmatch(mine):
                return True
    return False


def _with_deletes(words: list[str], here: str) -> list[str]:
    """`-exec rm {} ;` read as `-delete`, and any other `-exec` as `-print`."""
    found, i = [], 0
    while i < len(words):
        word, i = words[i], i + 1
        if word not in STARTS:
            found.append(word)
            continue
        end = next((j for j in range(i, len(words)) if words[j] in ENDS), len(words))
        found.append("-delete" if _changes(words[i:end], here) else "-print")
        i = end + 1
    return found


def _both(a: bool | None, b: bool | None) -> bool | None:
    if a is False or b is False:
        return False
    return None if a is None or b is None else True


def _plain(at: re.Match) -> str:
    return f"[{at[1]}]" if at[1] else at[2]


class _Trial:
    """The expression on one path. `None` is the answer of a test that is not read;
    `maybe` is what it counts as."""

    def __init__(
        self, words: list[str], path: str, target: Path, depth: int, maybe: bool
    ) -> None:
        self.words, self.path, self.target, self.depth = words, path, target, depth
        self.i, self.pruned, self.deleted, self.printed = 0, False, False, False
        self.maybe = maybe
        self.named = False  # a test met its name, its path
        self.met = self._yes(self._any(True))

    def _yes(self, answer: bool | None) -> bool:
        return self.maybe if answer is None else answer

    def _next(self) -> str:
        self.i += 1
        return "".join(self.words[self.i - 1 : self.i])

    def _any(self, live: bool | None) -> bool | None:
        """`a -o b`: the second is tried when the first is not met."""
        met = self._all(live)
        while self.i < len(self.words) and self.words[self.i] in OR:
            self.i += 1
            also = self._all(False if met else live)
            met = True if met or also else None if None in (met, also) else False
        return met

    def _all(self, live: bool | None) -> bool | None:
        met: bool | None = True
        while self.i < len(self.words) and self.words[self.i] not in OR | {")"}:
            met = _both(met, self._one(_both(live, met)))
        return met

    def _one(self, live: bool | None) -> bool | None:
        word = self._next()
        if word in NOT:
            named, answer = self.named, self._one(live)
            self.named = named  # `-not -name x` names what is left alone
            return None if answer is None else not answer
        if word == "(":
            answer = self._any(live)
            self.i += 1
            return answer
        if word in VALUED:
            answer = self._is(word, self._next())
            self.named |= word in BY_NAME | BY_PATH | BY_REGEX and answer is True
            return answer
        if word == "-empty":
            return self._empty()
        # with `-depth` what a folder holds comes first: nothing is pruned
        prunes = word == "-prune" and "-depth" not in self.words
        self.pruned |= live is True and prunes
        self.deleted |= self._yes(live) and word == "-delete"
        self.printed |= self._yes(live) and word in PRINTS
        return True if word in MET else None

    def _empty(self) -> bool:
        if self.target.is_dir():
            return next(self.target.iterdir(), None) is None
        return self.target.is_file() and self.target.stat().st_size == 0

    def _is(self, test: str, value: str) -> bool | None:
        path = self.path
        if test[1] == "i":
            test, value, path = "-" + test[2:], value.lower(), path.lower()
        if test in BY_NAME | BY_PATH:  # `\.` is a dot, `\*` a star
            value = re.sub(r"\\([*?\[])|\\(.)", _plain, value).replace("[^", "[!")
        if test in BY_NAME:
            return fnmatchcase(os.path.basename(path.rstrip("/")), value)
        if test in BY_PATH:
            return fnmatchcase(path, value)
        if test in BY_REGEX:
            return searched(re.sub(r"\\([()|])", r"\1", value), path, whole=True)
        if test == "-type":
            kinds = {"d": self.target.is_dir, "f": self.target.is_file}
            return any(kinds[kind]() for kind in value.split(",") if kind in kinds)
        return test != "-maxdepth" or (value.isdecimal() and self.depth <= int(value))


def _reached(
    words: list[str], root: str, place: Path, target: Path, changes: bool, maybe: bool
) -> bool:
    """Whether it deletes, or prints, the target: no `-prune` stands on the way."""
    parts = target.relative_to(place).parts
    for depth in range(len(parts)):
        above = place.joinpath(*parts[:depth])
        path = os.path.join(root, *parts[:depth])
        if _Trial(words, path, above, depth, maybe).pruned:
            return False
    path = os.path.join(root, *parts)
    trial = _Trial(words, path, target, len(parts), maybe)
    if trial.named and not maybe:
        trial = _Trial(words, path, target, len(parts), True)
    if changes:
        return trial.deleted
    return trial.printed if PRINTS & set(words) else trial.met


def _starts(root: str, here: str, paths: list[Path]) -> Iterator[tuple[str, Path]]:
    """Each folder that a start names, as it is written and as it is. A glob is tried on
    the guarded paths and the folders above them, never on the disk."""
    full = os.path.join(here, os.path.expanduser(root))
    if not GLOB.search(root):
        yield root, Path(os.path.realpath(full))
        return
    parts = Path(os.path.normpath(os.path.join(os.path.realpath(here), full))).parts
    known = {Path(*path.parts[: len(parts)]) for path in paths}
    for place in sorted(known):
        if names(parts, {place}):
            yield str(place), place


def _in_cache(words: list[str], root: str, place: Path, most: int) -> list[str]:
    """The first `most` files among the plugins that the expression meets, `-prune` left
    aside. What Python caches there is no plugin's."""
    if place.is_file():
        return [root] if _Trial(words, root, place, 0, True).met else []
    left, met = MOST_FILES, []
    for folder, folders, files in os.walk(place):
        folders[:] = sorted(name for name in folders if name != "__pycache__")
        depth = len(Path(folder).relative_to(place).parts)
        for name in [".", *files]:
            left -= 1
            path = Path(folder, name)
            shown = os.path.join(root, *path.relative_to(place).parts)
            if left < 0 or len(met) >= most:  # the start stands for the others
                return met[:most] if most == 1 and met else [Named(root, None), *met]
            if path.suffix == ".pyc":
                continue
            trial = _Trial(words, shown, path, depth + (name != "."), True)
            if trial.deleted or trial.printed or trial.met and not ENDED & set(words):
                met.append(shown)
    return met


def _as_printed(shown: str, place: Path, target: Path) -> str:
    parts = target.relative_to(place).parts
    return os.path.join(os.path.expanduser(shown), *parts)


def found(words: list[str], here: str, guard: Guard, changes: bool = True) -> list[str]:
    """The guarded paths that this `find` removes or changes, or else prints."""
    roots, expression = _split(words[1:])
    expression = _with_deletes(expression, here)
    if changes != ("-delete" in expression):
        return []
    folders = guard.homes | guard.cache | guard.folders
    paths = guard.settings | guard.files | folders | guard.plugin_files()
    paths |= guard.plugin_folders()
    targets = [path for path in sorted(paths) if path.exists()]
    reached = []
    for root in braced(roots):
        for shown, place in _starts(root, here, targets):
            if inside(place.parts, guard.cache) and place.exists():
                most = 1 if changes else MOST_NAMES
                met = _in_cache(expression, shown, place, most)  # (S4 #2)
                reached += [str(place)] * bool(met) if changes else met
                continue
            maybe = inside(place.parts, folders | guard.runner)
            reached += [
                str(target) if changes else _as_printed(shown, place, target)
                for target in targets
                if (target == place or place in target.parents)
                and _reached(expression, shown, place, target, changes, maybe)
            ]
    return reached
