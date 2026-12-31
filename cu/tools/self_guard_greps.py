"""The guarded files whose names a `grep`, ripgrep, `git grep` or `git ls-files` prints,
and what a `grep` of a pipe lets through (US-428)."""

from __future__ import annotations

import os
import re
from pathlib import Path

from push_guard_git import Git
from push_guard_words import read_options
from self_guard_asks import RIPGREP, Asked
from self_guard_lines import Named, Printed, sieved
from self_guard_places import at, below, files, picked, spread
from self_guard_search import searched
from self_guard_state import Guard

# `git ls-files` with one of these lists other files than all the tracked ones
STATES = {"-o", "--others", "-d", "--deleted", "-m", "--modified", "-u", "--unmerged"}
MORE_STATES = STATES | {"-i", "--ignored", "--exclude-standard", "-c", "--cached"}
BIGGEST = 1_000_000  # characters of a file that is searched
LINES = 1000  # of one file, printed


def _found(path: Path, asked: Asked) -> list[tuple[int, str]] | None:
    """The lines of the file that hold the pattern, by number; None: not known, as for
    a place among the plugins."""
    if not path.is_file() or asked.pattern is None:
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")[:BIGGEST]
    except OSError:
        return []
    pattern = asked.pattern
    lines = enumerate(text.split("\n"), 1)
    held = [(n, x) for n, x in lines if pattern in x or searched(pattern, x) is True]
    return held[:LINES]


def _printed(said: str, path: Path, asked: Asked) -> list[str]:
    """The name in each line that the program prints for this file."""
    if "--files" in asked.long:
        return [said]
    found = _found(path, asked)
    if found is None:
        return [Named(said, None)]
    counts = asked.says("c", "--count") and not asked.only_names
    if counts:
        return [Named(said, f"{said}:{len(found)}")]
    if bool(found) == asked.lacks:
        return []
    if asked.only_names:
        return [said]
    numbered = asked.says("n", "--line-number")
    return [Named(said, f"{said}:{f'{n}:' if numbered else ''}{x}") for n, x in found]


def _names_files(asked: Asked, places: list[str], here: str) -> bool:
    """It prints the name of each file, alone or before what it found there."""
    if asked.nameless:
        return False
    if len(places) > 1 or asked.only_names or asked.says("H", "--with-filename"):
        return True
    if asked.name == RIPGREP:  # without a place it may read a pipe not known here
        folder = any(at(word, here).is_dir() for word in places)
        return folder or (not places and asked.hidden)
    return asked.recursive


def grep(name: str, args: list[str], here: str, guard: Guard) -> list[str]:
    asked = Asked(name, args)
    places = spread(asked.places, here, guard)
    if not _names_files(asked, places, here):
        return []
    found = []
    for word in places or [""] * asked.recursive:
        start = at(word or ".", here)
        for said, path in below([word], here, guard):
            rest = os.path.relpath(at(said or ".", here), start)
            if rest != "." and not asked.recursive:
                continue
            # ripgrep skips a hidden folder, unless it starts in it
            seen = asked.hidden or not re.search(r"(?:\A|/)\.[^./]", rest)
            if seen and (path.is_dir() or asked.takes(rest)):
                found += _printed(said, path, asked)
    return found


def _tracked(specs: list[str], git: Git, guard: Guard) -> list[Path]:
    """The guarded files of git's folder that the pathspecs name."""
    some = [path for path in files(guard) if ".git" not in path.parts]
    return picked(specs, git.here, some)


def git_grep(git: Git, guard: Guard) -> list[str]:
    asked = Asked("git", git.args)
    if asked.nameless:
        return []
    found = _tracked(asked.places, git, guard)
    said = [(os.path.relpath(path, git.here), path) for path in found]
    return [line for name, path in said for line in _printed(name, path, asked)]


def ls_files(git: Git, guard: Guard) -> list[str]:
    found = _tracked(read_options(git.args, "xX", {})[""], git, guard)
    states = [arg for arg in git.args if arg in MORE_STATES]
    if found and STATES & set(states):  # git knows which ones: `-o`, `-d`
        listed = git.ask("ls-files", *states, "--", *map(str, found)).split("\n")
        found = [at(line, git.here) for line in listed if line]
    return [os.path.relpath(path, git.here) for path in found]


def filtered(words: list[str], text: str) -> Printed | None:
    """What a `grep` of a pipe lets through."""
    asked = Asked(words[0], words[1:])
    drops = asked.says("v", "--invert-match")
    whole = asked.says("x", "--line-regexp")

    def keeps(line: str) -> bool:
        if asked.pattern is None:
            return True
        held = searched(asked.pattern, line, whole=whole)
        return held is None or held != drops

    return sieved(text, keeps)
