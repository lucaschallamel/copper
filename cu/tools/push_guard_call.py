"""The push guard's judgement of one program start: git, an alias, an inline program."""

from __future__ import annotations

import difflib
import os
import re
import shlex

from push_guard_branches import brings
from push_guard_git import Git, builtins, read_git
from push_guard_notes import FOLLOWED, follow
from push_guard_programs import PROGRAMS, started
from push_guard_push import judge_push, judge_subtree
from push_guard_skip import VALUES, judge_skip
from push_guard_words import read_options
from shell_follow import arguments
from shell_starts import Run, language
from shell_state import EXPORTED, State
from shell_walker import walk
from shell_wrappers import name_of

DASHED = re.compile(r"git-([a-z-]+)")  # git-core's `git-push`
PUSHES = {"push", "send-pack", "http-push"}
DEEP = 4  # aliases of aliases, texts of texts
IMPORTS = re.compile(r"\bimport\s+(\w+)")
AUTOCORRECT_OFF = {"", "0", "false", "no", "off", "never", "show"}
ALIKE = 0.75  # `psuh` is as near to `push`; `publish` is not


def judge_run(run: Run, depth: int = 0) -> None:
    """Raise `Refused` for a push to a protected branch or a hook skip."""
    if not run.words or depth > DEEP:
        return
    name = name_of(run.words[0])
    dashed = DASHED.fullmatch(name)
    if name == "git":
        _judge_git(run.words, run, depth)
    elif dashed:
        _judge_git(["git", dashed[1], *run.words[1:]], run, depth)
    else:
        brings(name, run)
        name = language(run) or name  # `./r.py`, written earlier in the call
        if PROGRAMS.fullmatch(name):
            _judge_program(name, run, depth)


def _judge_program(name: str, run: Run, depth: int) -> None:
    """An inline program, or one written earlier in the call, that starts git."""
    names = [*run.words, *(f"{m}.py" for m in IMPORTS.findall(" ".join(run.words)))]
    files = (run.state.files.get(run.state.path(name), "") for name in names)
    for text in (*run.words[1:], run.fed or "", *files):
        for command, folder, _ in started(text, name):
            for here in run.folders:
                here = os.path.normpath(os.path.join(here, os.path.expanduser(folder)))
                _judge_text(command, here, run, depth)


def _judge_git(words: list[str], run: Run, depth: int) -> None:
    """In each folder and each reading of what the call did before; what a git command
    starts, once for each folder."""
    failed = []
    for here in run.folders:
        for notes in list(run.state.notes):
            git = read_git(words, here, run.env, notes)
            judge_skip(git, run.env)
            if git.sub in PUSHES:
                judge_push(git, notes.get(git.place()))
            elif git.sub == "subtree" and "push" in git.args:
                judge_subtree(git)
            elif git.sub in FOLLOWED:
                before = State.copied([notes])
                failed.append(follow(git, notes))
                run.undone += before if failed[-1] else []
        brings(git.sub, run, git)
        _judge_started(git, run, depth)
    run.failed = all(failed) if failed else run.failed


def _judge_started(git: Git, run: Run, depth: int) -> None:
    if git.sub in ("rebase", "submodule", "bisect"):
        for text in _texts(git):
            _judge_text(text, git.here, run, depth, git)
    elif git.sub and git.sub not in builtins():
        _judge_alias(git, run, depth)


def _judge_text(
    text: str, here: str, run: Run, depth: int, git: Git | None = None
) -> None:
    """`git`: the call that starts the text. It gets the `-c` settings, and an alias the
    words of the call as `$1`."""
    state = run.state.inside(run.env)
    state.folders = [here]
    if git:
        arguments(git.args, state)
        pairs = [setting.partition("=") for setting in git.settings]
        given = {"GIT_CONFIG_COUNT": str(len(pairs))} if pairs else {}
        for i, (key, _, value) in enumerate(pairs):
            given.update({f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": value})
        state.env.update({name: [value] for name, value in given.items()})
        state.env.update({EXPORTED + name: [] for name in given})
    for inner in walk(text, state):
        judge_run(inner, depth + 1)


def _judge_alias(git: Git, run: Run, depth: int) -> None:
    value = git.config(f"alias.{git.sub}")
    value = value or git.config(f"alias.{git.sub}.command")  # git 2.48's form
    if value.startswith("!"):  # a shell runs it with the call's words appended
        text = f"{value[1:]} {shlex.join(git.args)}"
        _judge_text(text, git.here, run, depth, git)
    elif value and depth < DEEP:
        words = [*git.before, *shlex.split(value), *git.args]
        _judge_git(words, run, depth + 1)
    elif git.config("help.autocorrect") not in AUTOCORRECT_OFF:
        meant = difflib.get_close_matches(git.sub, VALUES, 1, ALIKE)
        if meant:  # git runs a misspelt command as the nearest one
            _judge_git([*git.before, *meant, *git.args], run, depth + 1)


def _texts(git: Git) -> list[str]:
    """What `rebase --exec`, `submodule foreach` and `bisect run` run."""
    if git.sub == "rebase":
        short, valued = VALUES["rebase"]
        names = {**{name: name for name in valued}, "--exec": "x"}
        return read_options(git.args, short, names).get("x", [])
    verb = "foreach" if git.sub == "submodule" else "run"
    if verb not in git.args:
        return []
    rest = git.args[git.args.index(verb) + 1 :]
    while rest and rest[0].startswith("-"):  # `--recursive`
        rest = rest[1:]
    return [rest[0] if len(rest) == 1 else shlex.join(rest)] if rest else []
