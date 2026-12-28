"""The self guard's rules for the paths a call names, and for the file tools."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

import guard_install
from self_guard_calls import TARGET
from self_guard_paths import names_path, same
from self_guard_rules import (
    Refused,
    claude_settings,
    config_lines,
    edit_result,
    judge_settings,
    read_text,
)
from self_guard_state import Guard, home_of


@lru_cache(maxsize=1 << 16)
def _names(word: str, kind: str, here: str, guard: Guard, deep: bool = True) -> bool:
    """`names_path` once per word: one call repeats a word thousands of times (BUG-421).
    Each call has its own `Guard`, so no answer outlives the call it was given for."""
    paths = guard.files | guard.runner if kind == "deep" else getattr(guard, kind)
    return names_path(word, paths, here, deep)


@lru_cache(maxsize=1 << 16)
def _named_settings(word: str, here: str, guard: Guard) -> bool:
    # a look-up that raises is not caught: `_judge_named` then refuses the call
    return (
        _names(word, "settings", here, guard)
        or _names(word, "homes", here, guard, deep=False)
        or claude_settings(Path(here, os.path.expanduser(word)).resolve())
    )


# --- the file tools ------------------------------------------------------------------


def _judge_file(tool: str, data: dict, guard: Guard) -> None:
    name = data.get("file_path") or data.get("notebook_path")
    if not isinstance(name, str):  # run-6 deferred: no path to judge
        if TARGET.search(json.dumps(data)):
            raise Refused("the guard cannot tell which file this call writes")
        return
    path = Path(guard.cwd, os.path.expanduser(name)).resolve()  # run-5 lead 9: `~`
    home = home_of(str(path))  # a path below cwd may be another repository (#5)
    same_place = home == Path(guard.cwd).resolve()
    for owner in (guard,) if same_place else (guard, Guard(str(home))):
        _judge_file_for(tool, data, path, owner)  # run-6 #2: both places


def _judge_file_for(tool: str, data: dict, path: Path, owner: Guard) -> None:
    for place in owner.runner | owner.cache:
        if path == place or place in path.parents:  # S4 re #6; the cache (run-5)
            raise Refused("it changes a file that runs the cu guard")
    settings = same(path, owner.settings) or claude_settings(path)
    if not (settings or same(path, owner.files | owner.configs)):
        return
    if tool == "NotebookEdit":
        raise Refused(f"a notebook edit of {path.name}, a file a guard depends on")
    before = read_text(path)
    after = edit_result(tool, data, before)
    if after is None:  # AC2: what cannot be computed is refused (S4 re #5)
        raise Refused(f"the guard cannot compute this edit of {path.name}")
    if settings:
        judge_settings(path, after, before, frozenset(owner.markets()))
    else:
        _judge_guard_file(path, after, before, owner)


def _judge_guard_file(path: Path, after: str, before: str | None, guard: Guard) -> None:
    """Git's config, the user's delegating hook, or one of cu's own hook files."""
    if path in guard.configs:
        if config_lines(after) != config_lines(before):
            raise Refused(
                "it changes git config that moves or hides the cu pre-push guard"
            )
    elif path == guard.hook and guard.kind == "delegated":
        lines = (before or "").split("\n")  # sh ends a line at \n only (S7 delta #1)
        calls = [  # run-7 #4: the line that runs the guard, not a comment naming it
            i
            for i, ln in enumerate(lines)
            if guard_install.DELEGATE in ln.split("#", 1)[0]
        ] or [i for i, ln in enumerate(lines) if guard_install.DELEGATE in ln]
        upto = calls[0]
        if after.split("\n")[: upto + 1] != lines[: upto + 1]:  # S4 #9, whole lines
            raise Refused(
                "it changes your hook up to its call to the cu pre-push guard"
            )
    else:
        raise Refused("it changes a file the cu pre-push guard depends on")


def _holds_settings(folder: Path, guard: Guard) -> bool:
    return folder.name == ".claude" or same(folder, guard.homes)
