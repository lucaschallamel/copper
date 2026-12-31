"""The guarded files that a listing program prints (US-428): `find`, `ls`, `grep -l`,
`git ls-files`, `git rev-parse`. The shared reader hands them to what follows: `xargs`,
`rm $(...)`, `while read f`. Names of other files are left out."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from push_guard_git import read_git
from push_guard_words import read_options
from self_guard_asks import GREPS
from self_guard_fd import fd
from self_guard_finds import found
from self_guard_greps import filtered, git_grep, grep, ls_files
from self_guard_lines import Named, names_in, printed
from self_guard_owners import owners_of
from self_guard_paths import GLOB, TEMPORARY, inside, names, real
from self_guard_paths import options as shell_options
from self_guard_places import at, files, folders
from self_guard_state import Guard, run_git
from self_guard_words import braced, has
from shell_starts import Run, handed
from shell_state import LONGEST, State
from shell_wrappers import name_of

FILTERS = {"sort", "uniq", "head", "tail", "tac", "shuf", "nl"}  # they pass them on
EDITS = {"awk", "gawk", "mawk", "sed", "gsed"}  # so do these, for all that is known
SCRIPTS = {"perl", "jq"}  # these only as they are read below
LINE_ENDS = re.compile(r"\\n|\\0|\\r|\n|\r|[\"' ]\Z")  # `tr '\n' '\0'`: the names stay
AWK_LINE = re.compile(r"(!?)\s*/([^/]+)/")
SED_LINE = re.compile(r"/([^/]+)/([pd])")
PERL_LINE = re.compile(r"\s*print\s+(if|unless)\s+/([^/]+)/;?\s*")
# `awk '{print ".git/hooks/" $NF}'`: a folder before each name
AWK_BEFORE = re.compile(r"\s*\{\s*print\s+\"([^\"]*)\"\s*\$\w+\s*;?\s*\}\s*")
STARTERS = {"xargs", "gxargs", "parallel"}
GETS = ("get", "--get")
PLACES = ("--local", "--worktree", "--global", "--path", "--type=path")
RESOLVED = re.compile(r"-[a-z]*[fem][a-z]*|--canonicalize[\w-]*")
ASKED = ("--git-path", "--git-dir", "--git-common-dir", "--absolute-git-dir")


def _ls(args: list[str], here: str, guard: Guard) -> list[str]:
    said, flags = [], "".join(a[1:] for a in args if re.fullmatch("-[a-zA-Z]+", a))
    for word in [a for a in args if a[:1] != "-"] or ["."]:
        asked = at(word, here)
        if inside(asked.parts, guard.cache):  # all in it is the plugins' (S4 #2)
            said += _of_plugins(asked, word, "d" in flags, guard)
            continue
        for path in files(guard) + folders(guard):
            hidden = path.name[:1] == "." and not {"a", "A"} & set(flags)
            if names(asked.parts, {path}) and (path.is_file() or "d" in flags):
                full = os.path.isabs(os.path.expanduser(word))
                said.append(str(path) if full else os.path.relpath(path, here))
            elif not hidden and names(asked.parts, {path.parent}) and "d" not in flags:
                said.append(path.name)  # a folder: the names in it
    if "l" not in flags:
        return said
    places = [at(word, here) for word in args if word[:1] != "-"] or [Path(here)]
    return [_long(name, here, places) for name in said]


def _of_plugins(asked: Path, word: str, alone: bool, guard: Guard) -> list[str]:
    if GLOB.search(word):
        some = guard.plugin_files() | guard.plugin_folders()
        named = [str(path) for path in sorted(some) if names(asked.parts, {path})]
        return named or [Named(str(asked), None)]
    return [str(asked)] if alone or not asked.is_dir() else sorted(os.listdir(asked))


def _long(name: str, here: str, places: list[Path]) -> str:
    """The name with the line that `ls -l` prints: its mode comes first."""
    ways = [at(name, here), *(place / name for place in places)]
    path = next((way for way in ways if way.exists()), None)
    line = f"{stat.filemode(path.lstat().st_mode)} 1 {name}" if path else None
    return Named(name, line)


def _git(words: list[str], here: str, guard: Guard) -> list[str]:
    git = read_git(words, here, {}, {})
    if git.sub == "config" and git.args[-1:] == ["core.hooksPath"]:
        if not set(git.args[:-1]) <= {*GETS, *PLACES}:
            return []
        said = run_git(["config", "--get", "core.hooksPath"], git.here)
        return [said] if said else []
    if git.args[:1] == ["--path-format=absolute"]:
        git = replace(git, args=git.args[1:])
    if git.sub == "rev-parse" and git.args[:1] and git.args[0] in ASKED:
        # no second word but a path: git may fetch an object that the call names
        asked = git.args[: 1 + (git.args[0] == "--git-path")]
        said = run_git(["rev-parse", *asked], git.here)
        return [str(at(said, git.here))] if said else []
    if git.sub == "ls-files":
        return ls_files(git, guard)
    return git_grep(git, guard) if git.sub == "grep" else []


def _passed(words: list[str], fed: str) -> str | None:
    """What a filter lets through. An `awk` or `sed` that is not read passes all on."""
    name = name_of(words[0])
    if name in FILTERS or (name == "tr" and any(map(LINE_ENDS.search, words[1:]))):
        return fed
    if name == "cut":
        return str(fed)
    if name not in EDITS | SCRIPTS:
        return None
    script = "".join(w for w in words[1:] if w[:1] != "-")
    if name == "jq":  # `jq -Rr .`
        return str(fed) if script == "." and has(words[1:], "R") else None
    if name == "perl":
        line = PERL_LINE.fullmatch(script) if has(words[1:], "n") else None
        drops = ["-v"] if line and line[1] == "unless" else []
        return filtered(["egrep", *drops, line[2]], fed) if line else None
    before = AWK_BEFORE.fullmatch(script)
    if before:
        return "\n".join(before[1] + name for name in fed.split("\n"))
    if name.endswith("sed"):
        line = SED_LINE.fullmatch(script)
        reader = "egrep" if has(words[1:], "Er") else "grep"
        asked = [reader, *(["-v"] if line[2] == "d" else []), line[1]] if line else []
    else:
        line = AWK_LINE.fullmatch(script)
        asked = ["egrep", *(["-v"] if line[1] else []), line[2]] if line else []
    if asked:
        return filtered(asked, fed)
    return str(fed) if "print" in script else fed


def _listed(name: str, words: list[str], here: str, guard: Guard) -> list[str]:
    """The guarded files that a listing program prints."""
    args = words[1:]
    if name == "find":
        return found(words, here, guard, changes=False)
    if name == "ls":
        return _ls(braced(args), here, guard)
    if name == "stat" and args[:2] == ["-c", "%n"]:
        return _ls(["-d", *braced(args[2:])], here, guard)
    if name == "fd":
        return fd(args, here, guard)
    if name in GREPS:
        return grep(name, args, here, guard)
    return _git(words, here, guard) if name == "git" else []


LISTERS = {"find", "ls", "stat", "fd", "git", *GREPS}


def _of_paths(name: str, words: list[str]) -> str | None:
    """`dirname a b`: each one's folder; `basename a .txt` has one path, and what
    its name loses; `basename -s .txt a b` has more."""
    given = read_options(words[1:], "s", {"--suffix": "s"})
    paths, several = given[""], "s" in given or has(words[1:], "a", "s")
    ends = given.get("s", [] if several else paths[1:2])
    if not paths or any("$" in path for path in paths):
        return None
    if name == "dirname":
        return "\n".join(os.path.dirname(path) or "." for path in paths)
    said = [os.path.basename(path) for path in (paths if several else paths[:1])]
    for end in filter(None, ends):
        said = [s[: -len(end)] if s != end and s.endswith(end) else s for s in said]
    return "\n".join(said)


def _resolved(name: str, words: list[str], here: str) -> str | None:
    """`realpath f`, `readlink -f f`."""
    paths = [word for word in words[1:] if word[:1] != "-"]
    flags = [word for word in words[1:] if word[:1] == "-"]
    if any("$" in path for path in paths):
        return None
    starts = [f.partition("=")[2] for f in flags if f.startswith("--relative-to=")]
    if name == "readlink" and not any(map(RESOLVED.fullmatch, flags)):
        return None
    said = [real(str(at(path, here))) for path in paths]
    if starts:
        said = [os.path.relpath(path, real(str(at(starts[-1], here)))) for path in said]
    return "\n".join(said) or None


def printer(guard: Guard) -> Callable[[State, list[str], str | None], str | None]:
    """The answer for `State.prints`: what a program prints, given what it reads."""

    def prints(state: State, words: list[str], fed: str | None) -> str | None:
        if not words:
            return None
        shell_options(state)
        name = name_of(words[0])
        if fed is not None and name in STARTERS:
            started = handed(Run(words, [], fed, state, state.env))
            said = [prints(state, run.words, None) for run in started]
            return printed(n for text in said if text for n in names_in(text))
        if name in ("dirname", "basename"):
            return _of_paths(name, words)
        if name in ("realpath", "readlink"):
            return _resolved(name, words, state.here)
        if name == "mktemp":
            return TEMPORARY
        if fed is not None and name in GREPS:
            return filtered([name, *words[1:]], fed)
        kept = _passed(words, fed) if fed is not None else None
        if kept is not None or (fed is not None and name in EDITS):
            return kept
        if name not in LISTERS:
            return None
        places = [w for w in words[1:] if w[:1] != "-" and len(w) <= LONGEST]
        places = [str(at(place, state.here)) for place in [*places, ".git"]]
        owners = owners_of(places, guard)
        lists = (_listed(name, words, state.here, owner) for owner in owners)
        return printed(dict.fromkeys(line for some in lists for line in some))

    return prints
