"""The self guard on paths: what a change of one takes from the guards (US-428)."""

from __future__ import annotations

import math
import os
import re
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path

from push_guard_words import globs
from self_guard_rules import claude_settings
from self_guard_state import Guard
from shell_state import SHOPT, State

GLOB = re.compile(r"[*?\[]")
BRACES = re.compile(r"\{[^{}]*(,|\.\.)[^{}]*\}")  # `{a,b}`, `{1..3}`; never `{}`
UNSEEN = re.compile(r"[$`]")  # a part of the path that the text does not explain
# `$TMPDIR/commit-msg` is a message in a file, not a hook (US-433 S5)
SCRATCH = re.compile(r"\$\{?\w*(TE?MP|SCRATCH)", re.IGNORECASE)
SETTINGS = "a Claude settings file"
PLUGINS = "the plugin files that hold the cu guards"
HOOK = "the cu pre-push guard"
COMMIT = "the cu commit-msg guard"
TEMPORARY = "/cu-new-temporary-place"  # what `mktemp` prints, to the guard: a new one
CONFIG = "git's config, which can move the cu pre-push and commit-msg hooks"
EXTENDED = re.compile(r"([?*+@!])\(([^()]*)\)")  # bash with `extglob`: `!(*.sample)`
HIDDEN_TOO = [False]  # after `shopt -s dotglob` a `*` names hidden files
MOST = 64  # names that the extended globs of one word may stand for


def options(state: State) -> None:
    """The options of the shell that now asks count for the names it gives."""
    HIDDEN_TOO[0] = "1" in state.env.get(SHOPT + "dotglob", ())


FOLDS = os.name == "nt" or os.uname().sysname == "Darwin"  # `.GIT` is `.git` there


def same(path: Path, paths: set[Path]) -> bool:
    """`path` is one of `paths`, in any case where the file system may (run-5 #8)."""
    if path in paths:
        return True
    return FOLDS and str(path).casefold() in {str(p).casefold() for p in paths}


def _fits(part: str, pattern: str) -> bool:
    """One folder's name against one part of a glob: `*` names no hidden file."""
    if FOLDS:
        part, pattern = part.casefold(), pattern.casefold()
    if part == pattern:
        return True
    if part[:1] == "." and pattern[:1] != "." and not HIDDEN_TOO[0]:
        return False
    extended = EXTENDED.search(pattern)
    if extended:
        ways = math.prod(
            m[2].count("|") + (1 if m[1] == "@" else 2)
            for m in EXTENDED.finditer(pattern)
        )
        if ways > MOST:  # too many to try: each may be anything
            return _fits(part, EXTENDED.sub("*", pattern))
        return _fits_extended(part, pattern, extended)
    if not GLOB.search(pattern):
        return False
    return any(fnmatchcase(part, way) for way in globs(pattern))


def _fits_extended(part: str, pattern: str, at: re.Match) -> bool:
    """`!(a|b)` is each name but those; `@(a|b)` is one of them; the others are read as
    `*`."""
    before, after = pattern[: at.start()], pattern[at.end() :]
    ways = [f"{before}{way}{after}" for way in at[2].split("|")]
    if at[1] == "@":
        return any(_fits(part, way) for way in ways)
    kept = at[1] == "!" and any(_fits(part, way) for way in ways)
    return not kept and _fits(part, f"{before}*{after}")


def names(pattern: tuple, paths: set[Path]) -> bool:
    """The pattern, by its parts, gives one of the paths."""
    return any(
        len(path.parts) == len(pattern) and all(map(_fits, path.parts, pattern))
        for path in paths
    )


def inside(pattern: tuple, folders: set[Path]) -> bool:
    """It is one of the folders, or lies in one."""
    return any(names(pattern[: len(f.parts)], {f}) for f in folders)


def _unseen(word: str, guard: Guard) -> str | None:
    """`$X/pre-push`: only what stands after the unexplained part is known."""
    parts = Path(word).parts
    last = max(i for i, part in enumerate(parts) if UNSEEN.search(part))
    known = Path(*parts[last + 1 :])
    if claude_settings(known):
        return SETTINGS
    if known.parts[:2] == (".claude", "plugins"):
        return PLUGINS
    folder = known.parts == (".git", "hooks")
    if guard.kind and (folder or known.name == "pre-push"):
        return HOOK
    if known.parts == ("commit-msg",) and SCRATCH.match(parts[last]):
        return None
    return COMMIT if guard.second and (folder or known.name == "commit-msg") else None


@lru_cache(maxsize=4096)
def real(path: str) -> str:
    """`realpath`, which asks the disk for each folder, also below one that is not
    there: a call may name thousands of those."""
    there, parts = "", Path(path).parts
    for i, part in enumerate(parts):
        there = os.path.join(there, part)
        if not os.path.lexists(there):
            return os.path.join(os.path.realpath(there), *parts[i + 1 :])
    return os.path.realpath(path)


def guarded(word: str, here: str, guard: Guard) -> str | None:
    """What a change of the path `word` takes from the guards; None: nothing."""
    word = os.path.expanduser(BRACES.sub("*", word.replace("\0", "")))
    if not word:
        return None
    if UNSEEN.search(word):
        return _unseen(word, guard)
    full = os.path.normpath(os.path.join(here, word))
    if full.startswith(TEMPORARY):
        return None
    ways = {full} if GLOB.search(full) else {full, real(full)}
    if ".." in word and not GLOB.search(full):  # `<link>/../x`
        ways.add(os.path.realpath(os.path.join(here, word)))
    for way in map(Path, ways):
        parts = way.parts
        if claude_settings(way) or names(parts, guard.settings | guard.homes):
            return SETTINGS
        if inside(parts, guard.cache):
            return PLUGINS
        if names(parts, guard.configs):
            return CONFIG
        if names(parts, guard.second):
            return COMMIT
        if names(parts, guard.files | guard.folders) or inside(parts, guard.runner):
            return HOOK if guard.kind else COMMIT
    return None
