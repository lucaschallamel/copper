#!/usr/bin/env python3
"""What guards this repository now, as JSON (US-426): the `cu` module
`hooks/guard_watch.mjs` runs it at the start of a session and after a watched file
changed, and compares two answers. It only reads. Standard library only.

    cu-rules guard-state

- `hook.on`: git would run a `pre-push` hook that calls the cu guard; `hook.files`:
  a digest of each file that decides it (null when missing).
- `cu`: the names under which the settings enable it; `hooks`: they leave hooks on.
- `watch`: every file whose change can alter this answer.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import self_guard_state  # noqa: E402
from self_guard_rules import (  # noqa: E402
    CU_KEY,
    SETTINGS_NAMES,
    _reject,
    _wrong_type,
)
from self_guard_state import GIT_TIMEOUT, Guard, git_program  # noqa: E402

# git's own files: they can break the repository, but their text is no hook's
POINTERS = {"HEAD", "commondir", "gitdir", ".git"}


def run_git(args: list[str], cwd: str) -> str | None:
    """git's answer, or None when it finds no repository it can read (exit 128). A git
    that hangs, is missing or fails otherwise says nothing about the guard: the check
    then ends in an error, not in "no guard here"."""
    git = git_program()
    if not git:
        here = Path(cwd).resolve()
        if not any((p / ".git").exists() for p in (here, *here.parents)):
            return None  # no git and no repository: nothing to guard
        sys.exit("git was not found")
    try:
        done = subprocess.run(
            [git, *args],
            cwd=cwd,
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",  # a name in a config need not be UTF-8
            timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as error:
        sys.exit(f"git could not run: {type(error).__name__}")
    if done.returncode not in (0, 128):
        sys.exit(f"git failed with exit code {done.returncode}")
    return done.stdout.strip() if done.returncode == 0 else None


self_guard_state.run_git = run_git  # the self guard's own reads a failure as an answer


def digest(path: Path) -> str | None:
    try:
        if not path.is_file():  # never a FIFO or a device
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def main_checkout(cwd: Path) -> Path | None:
    """The folder whose local settings also count: the main checkout, for a submodule
    its own top folder, none for a bare repository's worktree (measured on 2.1.358)."""
    common = run_git(["rev-parse", "--git-common-dir"], str(cwd))
    if not common:
        return None
    shared = Path(cwd, common).resolve()
    if shared.name == ".git":
        return shared.parent
    own = run_git(["rev-parse", "--git-dir"], str(cwd))
    top = run_git(["rev-parse", "--show-toplevel"], str(cwd))
    linked = not own or Path(cwd, own).resolve() != shared
    return None if linked or not top else Path(top)


def settings_files(cwd: Path) -> list[Path]:
    """The settings Claude Code reads for a session started here, the weakest first
    (measured on 2.1.358): the user's, this folder's two, then the local file of the
    main checkout, which also beats a linked worktree's own. It does not read the
    project file of a folder above."""
    config = os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    found = [Path(config, SETTINGS_NAMES[0])]
    found += [cwd / ".claude" / name for name in SETTINGS_NAMES]
    main = main_checkout(cwd)
    if main:
        found.append(main / ".claude" / SETTINGS_NAMES[1])
    return list(dict.fromkeys(reversed(found)))[::-1]  # a file named twice: its last


def _texts(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(x, str) for x in value)


def read_settings(path: Path) -> dict:
    """One settings file, or {} for one Claude Code ignores: not JSON (NaN and Infinity
    are not), or a wrong type. It does apply one with a byte order mark, UTF-16 with its
    mark, bytes that are not UTF-8, a number of any length and a list as the value of a
    plugin (ADR-053 D14)."""
    try:
        data = path.read_bytes()
        code = "utf-16" if data.startswith(codecs.BOM_UTF16_LE) else "utf-8-sig"
        text = data.decode(code, errors="replace")
        value = json.loads(text, parse_constant=_reject, parse_int=float)
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    judged, plugins = value, value.get("enabledPlugins")
    if isinstance(plugins, dict):
        # a list of texts is a value Claude Code takes, though it enables nothing here
        plugins = {k: _texts(v) or v for k, v in plugins.items()}
        judged = {**value, "enabledPlugins": plugins}
    return {} if _wrong_type(judged, {}) else value


def settings_state(files: list[Path]) -> dict:
    plugins: dict = {}
    off = False
    for value in map(read_settings, files):
        plugins.update(value.get("enabledPlugins") or {})
        off = value.get("disableAllHooks", off)
    names = sorted(k for k, on in plugins.items() if CU_KEY.match(k) and on is True)
    return {"cu": names, "hooks": not off}


def hook_state(cwd: Path, guard: Guard) -> tuple[dict, set[Path]]:
    """Whether git runs the guard, the files that decide it, and what else to watch."""
    needed = guard.files - guard.second  # not the `commit-msg` hook's (US-433 AC11)
    others = needed | guard.configs
    rel = run_git(["rev-parse", "--git-path", "hooks/pre-push"], str(cwd))
    if rel is None:  # no repository, or one git cannot read: it pushes nothing
        above = {folder / ".git" for folder in (cwd, *cwd.parents)}  # one may come
        return {"on": False, "files": {}}, others | above
    link = Path(os.path.abspath(Path(cwd, rel)))
    texts = {p for p in needed if p.name not in POINTERS} | {link}
    texts |= {folder / "h" for folder in guard.runner}  # what husky's stub reads
    runs = bool(guard.kind) and os.access(link, os.X_OK)  # git skips it otherwise
    files = {str(p): digest(p) for p in sorted(texts)}
    return {"on": runs, "files": files}, others | texts


def listed_configs(cwd: Path) -> set[Path]:
    """Every config file git reads here and every one those include, also one that does
    not exist yet: by git's own account, as it alone knows its comments, quotes, links
    and depth (US-426 S5)."""
    said = run_git(["config", "--list", "--show-origin", "-z"], str(cwd)) or ""
    top = Path(run_git(["rev-parse", "--show-toplevel"], str(cwd)) or cwd)
    parts = said.split("\0")
    found = set()
    for origin, entry in zip(parts[::2], parts[1::2]):
        kind, _, name = origin.partition(":")
        if kind != "file":  # a variable or the command line
            continue
        file = Path(os.path.abspath(top / name))
        found.add(file)
        key, _, value = entry.partition("\n")
        if key.startswith("include") and key.endswith(".path") and value:
            target = file.parent / os.path.expanduser(value)
            found.add(Path(os.path.abspath(target)))
    return found


def git_configs(cwd: Path) -> set[Path]:
    """The configs that can move the hook, also where no guard is installed yet."""
    common = run_git(["rev-parse", "--git-common-dir"], str(cwd))
    xdg = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    mine = {Path.home() / ".gitconfig", Path(xdg, "git", "config")}
    own = os.environ.get("GIT_CONFIG_GLOBAL")  # read in place of the user's two
    mine |= {Path(cwd, own)} if own else set()
    mine |= {Path(cwd, common).resolve() / "config"} if common else set()
    return mine | listed_configs(cwd)


def state(cwd: Path) -> dict:
    files = settings_files(cwd)
    hook, watch = hook_state(cwd, Guard(str(cwd)))
    return {
        "cwd": str(cwd),
        "hook": hook,
        **settings_state(files),
        "settings": [str(p) for p in files],
        "watch": sorted({str(p) for p in {*files, *watch, *git_configs(cwd)}}),
    }


if __name__ == "__main__":
    print(json.dumps(state(Path.cwd())))
