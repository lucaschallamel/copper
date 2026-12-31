"""Whose guards a path belongs to: those of the repository of the session, and those of
the one that the path lies in (US-428)."""

from __future__ import annotations

import glob
import itertools
import os
import re
from functools import lru_cache
from pathlib import Path

from self_guard_paths import BRACES, GLOB
from self_guard_state import Guard

GUARDS = 20  # repositories judged in one call: each one asks git several times
MARKS = re.compile(
    r"claude|git|husky|hook|pre-push|commit-msg|plugin|settings", re.IGNORECASE
)


@lru_cache(maxsize=64)
def guard_of(home: str) -> Guard:
    """One per repository and call: each starts several git processes (S4 #5)."""
    return Guard(home)


@lru_cache(maxsize=4096)
def repository(path: str) -> str:
    """The repository that a path lies in, else its nearest folder. Read down from the
    root: a path may name thousands of folders that are not there."""
    home, last = "", ""
    for part in Path(path).parts:
        last, before = os.path.join(last, part), last
        if part == ".git" or not os.path.isdir(last):
            last = before
            break
        home = last if os.path.exists(os.path.join(last, ".git")) else home
    return home or last


def _repositories(place: str) -> list[str]:
    """The one that the place lies in; each one that `*/.git/hooks` names."""
    place = BRACES.sub("*", place.replace("\0", "")).replace("[^", "[!")
    above, *below = re.split(r"/\.(?:git|husky)\b", place, maxsplit=1)
    if below and GLOB.search(above):
        found = itertools.islice(glob.iglob(f"{above}/.git"), GUARDS)
        return [os.path.dirname(path) for path in found]
    return [repository(place)]


def owners_of(places: list[str], guard: Guard) -> list[Guard]:
    """The session's guard, and those of the repositories that the places lie in."""
    owners = [guard]
    for place in places:
        if not MARKS.search(place) and not GLOB.search(place):
            continue
        for home in _repositories(place):
            if home != guard.cwd and guard_of.cache_info().currsize < GUARDS:
                owners.append(guard_of(home))
    return owners
