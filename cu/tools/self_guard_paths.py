"""The self guard on paths: a word that names a guarded one, and a copy over one."""

from __future__ import annotations

import os
import re
from fnmatch import fnmatch
from pathlib import Path

from push_guard_words import globs
from self_guard_shell import launched

GLOB = re.compile(r"[*?\[]")
VALUE = re.compile(r"^(?:of|--output)=")  # `dd of=./.git/hooks/*`: a path of its own
BRACES = re.compile(r"\{[^{}]*(,|\.\.)[^{}]*\}")  # `{a,b}`, `{1..3}`; never `{}`


def _forms(paths: set[Path], cwd: str) -> set[str]:
    """How a command may name each path: absolute, relative, and every tail of two
    parts or more (`hooks/pre-push`); never a bare one-part tail (S4 re #10)."""
    forms = set()
    for path in paths:
        parts = path.parts
        tails = {"/".join(parts[i:]) for i in range(1, len(parts) - 1)}
        forms |= {str(path), os.path.relpath(path, cwd)} | tails
    return forms


def names_path(word: str, paths: set[Path], cwd: str, deep: bool = True) -> bool:
    """`deep`: the path itself, or text holding it (`sed -i x .git/hooks/pre-push`);
    otherwise only the path itself (a folder: `rm -rf .husky`, not `.husky/x`)."""
    word = VALUE.sub("", word)
    forms, bare = _forms(paths, cwd), os.path.expanduser(word.rstrip("/"))  # run-6 #13
    if bare in forms or (deep and any(f in word for f in forms if "/" in f)):
        return True
    # braces as a glob (S4 re #9), `{}` is text; `./` and `x/..` dropped (BUG-428 S4)
    pattern = os.path.normpath(BRACES.sub("*", bare))
    if GLOB.search(pattern) and re.sub(r"[*?/\[\]]", "", pattern):  # never bare `*`
        ways = globs(pattern)
        if any(fnmatch(f, p) for p in ways for f in forms):
            return True
        full = {os.path.normpath(os.path.join(cwd, p)) for p in ways}
        return any(_part_by_part(path, p) for p in full for path in paths)
    try:
        return same(Path(cwd, os.path.expanduser(bare)).resolve(), paths)
    except (OSError, ValueError):
        return False


def _part_by_part(path: Path, pattern: str) -> bool:
    """`../repo/.git/hooks/*` holds `path`: here `*` stays within its folder."""
    parts = Path(pattern).parts
    return len(parts) == len(path.parts) and all(map(fnmatch, path.parts, parts))


def same(path: Path, paths: set[Path]) -> bool:
    """`path` is one of `paths`, in any case where the file system may (run-5 #8)."""
    if path in paths:
        return True
    if os.name == "nt" or os.uname().sysname == "Darwin":
        return str(path).casefold() in {str(p).casefold() for p in paths}
    return False


COPIERS = {"cp", "mv", "rsync", "ln", "install", "ditto", "rclone"}


def copies_over(words: list[str], homes: set[Path], cwd: str) -> bool:
    """A copy or move of a `.claude` folder (also through a glob or braces) onto a
    settings home or the folder that holds one (S7 delta #6: `cp -r x/.claude ~`;
    `cp -r templates/.claude out/` passes)."""
    rest = launched(words)
    if not rest or Path(rest[0]).name not in COPIERS:
        return False
    args = [w for w in rest[1:] if not w.startswith("-")]
    target = next((rest[i + 1] for i, w in enumerate(rest[:-1]) if w == "-t"), None)
    sources, dest = (args, target) if target else (args[:-1], args[-1] if args else "")

    def named(w: str) -> bool:
        base = BRACES.sub("*", os.path.basename(w.rstrip("/")))
        return (
            any(fnmatch(".claude", p) for p in globs(base.casefold()))
            if GLOB.search(base)
            else base.casefold() == ".claude"
        )

    if not any(named(w) for w in sources):
        return False
    place = Path(cwd, os.path.expanduser(dest)).resolve()
    return place in homes or place in {h.parent for h in homes}
