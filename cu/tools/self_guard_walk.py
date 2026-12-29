"""The self guard's second look at a call that names a git hook, through the reader that
the push guard uses (US-427 AC11).

It runs after the older reading and only adds refusals: what it cannot read passes here.
US-428 moves the rest of the self guard onto that reader."""

from __future__ import annotations

import os
import re
from fnmatch import fnmatch
from pathlib import Path

from self_guard_judge import _judge_hook, _owners
from self_guard_rules import Refused
from self_guard_state import Guard
from shell_starts import SHELLS, Run
from shell_state import State
from shell_walker import walk
from shell_wrappers import name_of

MAKEFILES = {"makefile", "gnumakefile"}
TESTS = ("test_*.py", "*_test.py", "conftest.py")  # what a bare `pytest` collects
INTERPRETER = re.compile(r"python[\d.]*|node|perl|ruby")
CHANGERS = {
    "rm",
    "unlink",
    "mv",
    "cp",
    "ln",
    "tee",
    "install",
    "truncate",
    "chmod",
    "dd",
}
FOLDERS = 200  # past it, finding each folder's repository takes too long
INTERACTIVE = re.compile(r"-[a-z]*i[a-z]*")


NAMES_HOOK = re.compile(r"hook|husky|pre-push", re.IGNORECASE)
# a recipe's line in a Makefile: `@`, `-` and `+` stand before the command
RECIPE = re.compile(r"^(\t\s*)[@+-]+\s*", re.MULTILINE)
REMOVES = re.compile(r"\$(?:\(RM\)|\{RM\})")  # make's own `rm -f`


def judge_walk(command: str, guard: Guard) -> None:
    if not NAMES_HOOK.search(command):
        return
    try:
        placed = _placed(command, str(guard.cwd))
        for owner in {guard, *_owners(placed, guard)}:
            if owner.kind:
                _judge_hook(command, placed, owner)
    except Refused:
        raise
    except Exception:  # the older reading has judged the call: this adds nothing
        return


def _placed(text: str, here: str, script: bool = False) -> list[tuple[list[str], str]]:
    """Each program start with its folder, a file it writes as `tee` writes one. A
    script may be no shell text: there only the programs that change files count."""
    placed, folders = [], set()
    for run in walk(text, State(here)):
        folders.add(run.state_here)
        if len(folders) > FOLDERS:
            raise ValueError("too many folders")  # the older reading decides
        placed += [(["tee", path], run.state_here) for path in run.writes]
        if not run.words:
            continue
        if not script or name_of(run.words[0]) in CHANGERS:
            words = [w for w in run.words if not re.search(r"\s", w)]  # no text
            placed.append((words, run.state_here))
        for found in [] if script else _scripts(run):
            placed += _placed(found, run.state_here, script=True)
    return placed


def _scripts(run: Run) -> list[str]:
    """Texts this program runs that its words do not name, as the walker needs."""
    name, options = name_of(run.words[0]), run.words[1:]
    if name in ("zsh", "$shell") and any(map(INTERACTIVE.fullmatch, options)):
        return [(run.fed or "").replace("#", "_")]  # there `#` starts no comment
    here, files = Path(run.state_here), run.state.files
    if name in ("make", "gmake"):
        for word, folder in zip(options, options[1:]):
            here = here / folder if word == "-C" else here
        here = Path(os.path.normpath(here))
        return [
            RECIPE.sub(r"\1", REMOVES.sub("rm -f", text))
            for path, text in files.items()
            if Path(path).parent == here and Path(path).name.lower() in MAKEFILES
        ]
    if name == "pytest" and all(w.startswith("-") for w in options):
        return [
            text
            for path, text in files.items()
            if here in Path(path).parents
            and any(fnmatch(Path(path).name, test) for test in TESTS)
        ]
    if name not in SHELLS and not INTERPRETER.fullmatch(name):
        return []
    globs = [run.state.path(w) for w in options if re.search(r"[*?\[]", w)]
    return [
        text for path, text in files.items() if any(fnmatch(path, g) for g in globs)
    ]
