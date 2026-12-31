"""The guarded files that exist below a place, and how a program prints them (US-428).

A listing prints each name as its start was written: `./.claude/x` for `find .`,
`.claude/x` for `git ls-files`. A filter that follows is tried on that text."""

from __future__ import annotations

import os
import re
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path

from self_guard_paths import GLOB, inside, names, real
from self_guard_state import Guard
from shell_expand import top_of

# git's own signs before a path: `:/x` from the top folder, `:!x` without it
MAGIC = re.compile(r":(?:\(([^)]*)\)|([/!^]+))")


def at(word: str, here: str) -> Path:
    return Path(os.path.normpath(os.path.join(here, os.path.expanduser(word))))


@lru_cache(maxsize=64)  # a call may ask for each of its words; `forget` clears it
def files(guard: Guard) -> list[Path]:
    """What exists of the files that a change must not reach."""
    some = guard.settings | guard.files | guard.configs | guard.plugin_files()
    return sorted(path for path in some if path.is_file())


@lru_cache(maxsize=64)
def folders(guard: Guard) -> list[Path]:
    some = guard.homes | guard.cache | guard.folders | guard.runner
    return sorted(path for path in some if path.is_dir())


def shown(path: Path, word: str, here: str) -> str:
    """The path as a program prints it that was given `word`; "": no place."""
    start = os.path.expanduser(word)
    rest = os.path.relpath(path, at(word or ".", here))
    return start if rest == "." else os.path.join(start, rest)


def below(words: list[str], here: str, guard: Guard) -> list[tuple[str, Path]]:
    """The guarded files in the folders or files that the words name, as printed; a
    place among the plugins stands for all in it (S4 #2)."""
    found = []
    for word in words:
        place = at(word or ".", here)
        some = [place] if inside(place.parts, guard.cache) else []
        top = os.path.join(place, "")
        some += [p for p in files(guard) if p == place or str(p).startswith(top)]
        found += [(shown(path, word, here), path) for path in some]
        behind = Path(real(str(place)))
        if not some and behind != place:  # the start is a link, or lies behind one
            start = os.path.expanduser(word)
            top = os.path.join(behind, "")
            some = [p for p in files(guard) if str(p).startswith(top)]
            found += [(os.path.join(start, p.relative_to(behind)), p) for p in some]
    return found


def spread(words: list[str], here: str, guard: Guard) -> list[str]:
    """The words, with each one that holds a wildcard as the guarded files and the
    folders above them that it names; the disk is not read."""
    found = []
    for word in words:
        parts = at(word, here).parts
        if not GLOB.search(word) or inside(parts, guard.cache):
            found.append(word)
            continue
        starts = {Path(*path.parts[: len(parts)]) for path in files(guard)}
        full = os.path.isabs(os.path.expanduser(word))
        named = sorted(start for start in starts if names(parts, {start}))
        found += [str(p) if full else os.path.relpath(p, here) for p in named]
        found.append(word)  # the other names it may give: more than one place
    return found


def picked(specs: list[str], here: str, paths: list[Path]) -> list[Path]:
    """The paths that git's pathspecs name; without one that takes, all below `here`.
    In a pattern of git `*` crosses folders: `*.json` is each JSON file."""
    takes, drops = [], []
    top = os.path.realpath(top_of(here) or here)
    for spec in specs:
        magic = MAGIC.match(spec)
        signs = (magic[1] or magic[2]) if magic else ""
        word = spec[magic.end() :] if magic else spec
        start = top if "/" in signs or "top" in signs else os.path.realpath(here)
        full = os.path.normpath(os.path.join(start, os.path.expanduser(word)))
        away = "exclude" in signs or set(signs) & {"!", "^"}
        (drops if away else takes).append(full)
    takes = takes or [os.path.realpath(here)]
    return [
        path
        for path in paths
        if any(_met(path, full) for full in takes)
        and not any(_met(path, full) for full in drops)
    ]


def _met(path: Path, full: str) -> bool:
    if str(path) == full or Path(full) in path.parents:
        return True
    return GLOB.search(full) is not None and fnmatchcase(str(path), full)


def special(spec: str) -> bool:
    """A pathspec that no shell path says; one for the whole tree is read as `.`, and
    one that only leaves files out names none."""
    magic = MAGIC.match(spec)
    signs = (magic[1] or magic[2] or "") if magic else ""
    if "exclude" in signs or "!" in signs or "^" in signs:
        return False
    word = MAGIC.sub("", spec, count=1)
    return word not in ("", "*", ".") and (word != spec or bool(GLOB.search(word)))
