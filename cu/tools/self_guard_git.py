"""The files that a git command changes, and where it works (US-428)."""

from __future__ import annotations

import os
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import Path

from push_guard_git import Git
from push_guard_words import read_options
from self_guard_paths import GLOB, inside
from self_guard_places import picked, special
from self_guard_state import Guard
from self_guard_words import braced, has
from self_guard_writes import moved

GIT_VALUES = {"rm": "", "mv": "", "checkout": "bB", "restore": "s", "clean": "e"}
STAGED, WORKTREE = {"--staged", "-S"}, {"--worktree", "-W"}


def dry(git: Git) -> bool:
    """`git clean -nd`, `git rm -rn`: it only shows what it would do."""
    return has(git.args, "n", GIT_VALUES[git.sub]) or "--dry-run" in git.args


def git_written(git: Git) -> list[str]:
    """The files that a git command removes, moves or takes from another commit."""
    git = replace(git, args=braced(git.args))
    given = set(git.args)
    if git.sub in ("diff", "log", "show"):
        return read_options(git.args, "", {"--output": "output"}).get("output", [])
    if git.sub == "stash":  # `git stash -- f` is `git stash push -- f`
        pushes = git.args[:1] == ["push"]
        if not pushes and git.args[0:1] and git.args[0][:1] != "-":
            return []
        return read_options(git.args[pushes:], "m", {"--message": "m"})[""]
    if git.sub not in GIT_VALUES or dry(git) or "--cached" in given:
        return []
    if git.sub == "restore" and STAGED & given and not WORKTREE & given:
        return []  # only the index changes
    found = read_options(git.args, GIT_VALUES[git.sub], {"--source": "s"})
    if git.sub == "mv":
        return moved(git.args, found, git.here)
    return found[""]


def pathspecs(git: Git, words: list[str], guard: Guard) -> list[str]:
    """The guarded files that git's own patterns name: `git rm '*.json'`."""
    if git.sub not in {*GIT_VALUES, "stash"} - {"mv", "clean"}:
        return []
    if not any(map(special, words)):
        return []
    some = [p for p in guard.settings | guard.files if p.is_file()]
    some = [path for path in some if ".git" not in path.parts]
    return [str(path) for path in picked(words, git.here, some)]


def placed(git: Git) -> tuple[Git, str]:
    """Git in the folder where it works, and its repository: `--git-dir`, `GIT_DIR` and
    `--work-tree` name them from another folder."""
    given = dict(option.split("=", 1) for option in git.options if option[:2] == "--")
    folder, tree = given.get("--git-dir", ".git"), given.get("--work-tree")
    store = os.path.join(git.here, os.path.expanduser(folder))
    if tree:
        top = os.path.normpath(os.path.join(git.here, os.path.expanduser(tree)))
        outside = not f"{git.here}/".startswith(f"{top}/")
        if outside and os.path.isdir(top):  # git refuses one that is not there
            git = replace(git, here=top)
    return git, os.path.normpath(store)


def cleans(git: Git, runner: Path) -> bool:
    """`git clean -x` reaches the hook manager's folder, which git ignores."""
    if dry(git) or not has(git.args, "xX", "e"):
        return False
    given = read_options(git.args, "e", {"--exclude": "e"})
    kept = {pattern.strip("/") for pattern in given.get("e", [])}
    if has(git.args, "x", "e") and kept & {".husky", ".husky/_"}:
        return False
    for path in given[""] or ["."]:
        full = os.path.realpath(os.path.join(git.here, path))
        if fnmatchcase(str(runner), full) or inside(runner.parts, {Path(full)}):
            return True
    return False


def cleans_settings(git: Git, guard: Guard) -> bool:
    """`git clean` removes the settings file that switches cu on: git does not track
    it, or its folder. Git itself says so, with the call's own `-x` and `-e`."""
    if dry(git):
        return False
    given = read_options(git.args, "e", {"--exclude": "e"})
    some = [path for path in guard.settings if path.is_file() and guard.enables(path)]
    some = picked(given[""], git.here, some)
    if not some:
        return False
    asked = ["--others", *(f"--exclude={pattern}" for pattern in given.get("e", []))]
    asked += [] if has(git.args, "x", "e") else ["--exclude-standard"]
    asked += ["--ignored"] if has(git.args, "X", "e") else []
    if not git.ask("ls-files", *asked, "--", *map(str, some)):
        return False
    if any(map(GLOB.search, given[""])):  # for a pattern git enters every folder
        return True
    # without `-d` it enters no folder that holds no tracked file
    folders = {str(path.parent) for path in some}
    return has(git.args, "d", "e") or bool(git.ask("ls-files", "--", *folders))
