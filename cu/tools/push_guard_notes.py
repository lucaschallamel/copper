"""What git commands of a call change for the pushes after them: the branch, its
upstream, the config. The guard asks git before any of them has run."""

from __future__ import annotations

import itertools
import os
import re

from push_guard_branches import BRINGS, heads, made_or_deleted, refused
from push_guard_git import (
    EVERYWHERE,
    HOOKS,
    ROUTES,
    TOLD,
    Git,
    branch_name,
    current_branch,
    read_git,
)
from push_guard_skip import VALUES
from push_guard_words import read_options
from shell_state import State

MOVES = {"-m", "-M", "--move"}
TRACKS = re.compile(r"-[a-zA-Z]*t[a-zA-Z]*|--track(?:=direct)?")
UPSTREAM = ("-u", "--set-upstream-to")
NO_WRITE = {"--get", "--get-all", "--get-regexp", "get", "--list", "-l", "list"}
UNSETS = {"--unset", "--unset-all", "unset"}
# their options that take a value, short and long; "made" names a branch
MADE = {"--orphan": "made", "--create": "made", "--force-create": "forced"}
SWITCH = {**MADE, "--conflict": "conflict", "--pathspec-from-file": "pathspec"}
CONFIG = {name: name for name in ("--type", "--default", "--blob")}
CONFIG["--file"] = "f"
CONFIG.update({name: name for name in ("--comment", "--value")})
INIT = {name: name for name in ("--template", "--separate-git-dir", "--object-format")}
INIT.update({"--initial-branch": "b", "--ref-format": "--ref-format"})


def follow(git: Git, notes: dict) -> bool:
    """`notes` holds each repository's branch, by its place, and the config written.
    Returns whether git refuses the command; the notes are those of a success."""
    return bool(FOLLOWED[git.sub](git, notes))


def branches(state: State, folder: str) -> list[str]:
    """What `$(git branch --show-current)` prints now, in each reading of the text."""
    ways = itertools.product(state.folders, state.notes)
    gits = [read_git(["git"], here, state.env, notes) for here, notes in ways]
    told = [g.notes.get(g.place(folder)) or current_branch(g, folder) for g in gits]
    TOLD.update(told)
    return told


def _config(git: Git, notes: dict) -> None:
    given, flags = read_options(git.args, "f", CONFIG), set(git.args)
    words = given[""]
    words = words[words[:1] in (["set"], ["unset"]) :]
    unsets = bool(UNSETS & flags)
    if len(words) != 2 - unsets or NO_WRITE & flags or {"f", "--blob"} & given.keys():
        return
    if words[0].lower() == HOOKS:
        _hooks(git, notes, words[1:], "--global" in flags)
    elif words[0].lower().startswith(ROUTES):  # no other key changes a push
        before = git.configs(words[0]) if {"--add", "--append"} & flags else []
        git.say(words[0], [*before, *words[1:]], "--global" in flags)


def _hooks(git: Git, notes: dict, values: list[str], everywhere: bool) -> None:
    """Noted only when the hooks move: a call may write what holds already."""
    place = EVERYWHERE if everywhere else git.place()
    notes.pop((place, HOOKS), None)
    if values != git.configs(HOOKS)[-1:]:
        git.say(HOOKS, values, everywhere)


def _track(git: Git, branch: str, upstream: str) -> None:
    if "/" in upstream:  # `origin/main`: a remote's branch
        git.say(f"branch.{branch}.merge", [upstream.partition("/")[2]])


def _branch(git: Git, notes: dict) -> bool:
    branch = notes.get(git.place()) or current_branch(git)
    names = [a for a in git.args if not a.startswith("-")]
    options = {a for a in git.args if a.startswith("-")}
    if MOVES & options and names:
        return _renamed(git, notes, branch, names, options)
    failed = made_or_deleted(git, notes, names, options)
    for at, arg in enumerate(git.args):
        name, joined, value = arg.partition("=")
        if name in UPSTREAM:
            upstream = value if joined else "".join(git.args[at + 1 : at + 2])
            others = [n for n in names if n != upstream]
            _track(git, (others or [branch])[0], upstream)
    return failed


def _renamed(
    git: Git, notes: dict, branch: str, names: list[str], options: set[str]
) -> bool:
    """`git branch -m [<old>] <new>`."""
    new, old = names[-1], names[0] if names[1:] else branch
    forced = bool({"-M", "-f", "--force"} & options)
    failed = new != old and refused(git, notes, new, True, forced)
    heads(git, notes).update({old: False, new: True})
    if old == branch:
        notes[git.place()] = new
    return failed


def _switch(git: Git, notes: dict) -> bool:
    args = git.args[:-1] if git.args[-1:] == ["--"] else git.args
    letters = "bB" if git.sub == "checkout" else "cC"
    given = read_options(args, letters, SWITCH)
    names = given[""]
    way = next((k for k in (*letters, "made", "forced") if k in given), "")
    made = given[way][-1] if way else None
    start = names[-1] if made and names else ""
    if not made and names and any(map(TRACKS.fullmatch, args)):
        made, start = names[0].partition("/")[2], names[0]  # `-t origin/main`
    if not made and (len(names) != 1 or "--" in args):
        return False  # it restores files: `git checkout main -- x`
    name = made or names[0]
    if name == "-":
        name = notes.get((git.place(), "-")) or branch_name(git.full("@{-1}"))
    if not made and _restores(git, name):
        return False
    failed = refused(git, notes, name, bool(made), way in ("B", "C", "forced"))
    if made:
        heads(git, notes)[name] = True
    if start and "--no-track" not in args:
        _track(git, name, start)
    _moved(git, notes, name)
    return failed


def _moved(git: Git, notes: dict, name: str) -> None:
    place = git.place()
    notes[place, "-"] = notes.get(place) or current_branch(git)
    notes[place] = name


def _restores(git: Git, name: str) -> bool:
    """`git checkout docs`: a file or folder, there or deleted, and no branch. A name
    that is neither may be a branch that the call fetches."""
    if name in ("HEAD", "@") or "*" in name:
        return True
    if git.full(f"refs/heads/{name}"):
        return False
    is_file = os.path.exists(os.path.join(git.here, name))
    return is_file or bool(git.ask("ls-files", "--", name))


def _rebase(git: Git, notes: dict) -> bool:
    """`git rebase <upstream> <branch>` switches to the branch first."""
    short, valued = VALUES["rebase"]
    names = read_options(git.args, short, {name: name for name in valued})[""]
    at = 0 if "--root" in git.args else 1
    if not names[at:]:
        return False
    failed = refused(git, notes, names[at], False, False)
    _moved(git, notes, names[at])
    return failed


def _symbolic(git: Git, notes: dict) -> None:
    words = [a for a in git.args if not a.startswith("-")]
    if len(words) == 2 and words[0] == "HEAD":
        _moved(git, notes, branch_name(words[1]))


def _remote(git: Git, notes: dict) -> None:
    words = read_options(git.args, "tm", {})[""]
    fetches = words[:1] == ["add"] and {"-f", "--fetch"} & set(git.args)
    if words[:1] == ["update"] or fetches:
        notes[BRINGS] = True
    if words[:1] == ["add"] and {"--mirror", "--mirror=push"} & set(git.args):
        git.say(f"remote.{''.join(words[1:2])}.mirror", ["true"])


def _init(git: Git, notes: dict) -> None:
    """The first branch of a new repository; an old one keeps its own."""
    given = read_options(git.args, "b", INIT)
    here = "".join(given[""][:1])
    if not git.ask_in(here, "symbolic-ref", "HEAD"):
        named = given.get("b", [""])[-1] or git.config("init.defaultBranch")
        notes[git.place(here)] = named or "master"


def _worktree(git: Git, notes: dict) -> None:
    """`git worktree add [-b <branch>] <folder> [<branch>]`."""
    given = read_options(git.args, "bB", {"--reason": "reason"})
    verb, folder, start = [*given[""], "", "", ""][:3]
    if verb == "add" and folder:
        made = [*given.get("b", []), *given.get("B", [])]
        name = "".join(made[-1:]) or start or os.path.basename(folder.rstrip("/"))
        heads(git, notes)[name] = True
        notes[git.place(folder)] = name


FOLLOWED = {
    "config": _config,
    "branch": _branch,
    "checkout": _switch,
    "switch": _switch,
    "rebase": _rebase,
    "symbolic-ref": _symbolic,
    "remote": _remote,
    "init": _init,
    "worktree": _worktree,
}
