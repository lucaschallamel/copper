"""The guarded files and folders that `fd` prints (US-428): `fd -H settings .claude`."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import Path

from push_guard_words import read_options
from self_guard_asks import _letters
from self_guard_paths import inside
from self_guard_places import at, below, folders, shown, spread
from self_guard_search import searched
from self_guard_state import Guard
from self_guard_words import braced

SHORT = "etdxXjEcoS"
LONG = {"--type": "t", "--extension": "e", "--exclude": "E", "--max-depth": "d"}
OTHERS = "--exec --exec-batch --threads --color --ignore-file --min-depth --exact-depth"
OTHERS += " --changed-within --changed-before --owner --size --format --max-results"
LONG.update(dict.fromkeys(OTHERS.split(), "other"))
LONG.update({"--search-path": "place", "--base-directory": "base"})
KINDS = {"f": "f", "file": "f", "d": "d", "dir": "d", "directory": "d"}


class _Fd:
    def __init__(self, args: list[str]) -> None:
        self.given = read_options(args, SHORT, LONG)
        self.pattern, *places = self.given[""] or [""]
        self.places = braced(places) + self.given.get("place", [])
        letters = "".join(_letters(arg, SHORT) for arg in args)
        self.hidden = bool(set("Hu") & set(letters)) or "--hidden" in args
        self.whole = "p" in letters or "--full-path" in args
        self.globs = "g" in letters or "--glob" in args
        if "F" in letters or "--fixed-strings" in args:
            self.pattern = re.escape(self.pattern)
        exact = "s" in letters or "--case-sensitive" in args
        self.folds = not exact and (
            "i" in letters or "--ignore-case" in args or self.pattern.islower()
        )
        self.kinds = {KINDS[kind] for kind in self.given.get("t", []) if kind in KINDS}

    def met(self, path: Path) -> bool:
        text = str(path) if self.whole else path.name
        if self.globs:
            return any(fnmatchcase(text, way) for way in braced([self.pattern]))
        pattern = ("(?i)" if self.folds else "") + self.pattern
        return searched(pattern, text) is True

    def takes(self, path: Path, start: Path) -> bool:
        """The options let it through: `-t f`, `-e json`, `-d 2`, `-E node_modules`."""
        given, parts = self.given, path.relative_to(start).parts
        if self.kinds and ("d" if path.is_dir() else "f") not in self.kinds:
            return False
        ends = given.get("e", [])
        if ends and path.suffix.lstrip(".") not in {end.lstrip(".") for end in ends}:
            return False
        deepest = "".join(given.get("d", [])[-1:])
        if deepest.isdecimal() and len(parts) > int(deepest):
            return False
        drops = [glob.strip("/") for glob in given.get("E", [])]
        return not any(fnmatchcase(part, glob) for part in parts for glob in drops)


def fd(args: list[str], here: str, guard: Guard) -> list[str]:
    """Hidden files and folders with `-H`, also below a start that is hidden itself."""
    asked = _Fd(args)
    said = []
    for word in spread(asked.places, here, guard) or [""]:
        start = at(word or ".", here)
        some = below([word], here, guard)
        above = [*guard.plugin_folders(), *folders(guard)]
        some += [(shown(p, word, here), p) for p in above if start in p.parents]
        for name, path in some:
            if path == start:  # a place among the plugins stands for all in it
                said += [name] if inside(path.parts, guard.cache) else []
                continue
            if start not in path.parents:  # behind a link
                continue
            rest = path.relative_to(start).parts
            seen = asked.hidden or all(part[:1] != "." for part in rest)
            if seen and asked.met(path) and asked.takes(path, start):
                said.append(name)
    return said
