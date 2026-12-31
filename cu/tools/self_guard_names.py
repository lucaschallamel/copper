"""The self guard's rules for the file tools: `Write`, `Edit`, `NotebookEdit`."""

from __future__ import annotations

import json
import os
from pathlib import Path

from self_guard_paths import same
from self_guard_rules import (
    TARGET,
    Refused,
    claude_settings,
    config_lines,
    edit_result,
    judge_settings,
    read_text,
)
from self_guard_state import Guard, home_of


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


def _first_call(lines: list[str], script: str) -> int:
    """Run-7 #4: the line that runs the guard, not a comment naming it."""
    calls = [i for i, ln in enumerate(lines) if script in ln.split("#", 1)[0]]
    return (calls or [i for i, ln in enumerate(lines) if script in ln])[0]


def _judge_guard_file(path: Path, after: str, before: str | None, guard: Guard) -> None:
    """Git's config, the user's delegating hook, or one of cu's own hook files."""
    if path in guard.configs:
        if config_lines(after) != config_lines(before):
            raise Refused(
                "it changes git config that moves or hides the cu pre-push and "
                "commit-msg hooks"
            )
    elif path in guard.calls:
        lines = (before or "").split("\n")  # sh ends a line at \n only (S7 delta #1)
        # one file may serve both hooks: up to the last of its first calls
        upto = max(_first_call(lines, script) for script in guard.calls[path])
        if after.split("\n")[: upto + 1] != lines[: upto + 1]:  # S4 #9, whole lines
            called = " and ".join(sorted(guard.calls[path]))
            raise Refused(f"it changes your hook up to its call to {called}")
    else:
        raise Refused("it changes a file that a cu git hook depends on")
