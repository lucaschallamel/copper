"""What the cu self guard protects in one place (TD-208): the settings files, the
plugin cache, the cu `pre-push` guard and git's config that move it. Split by job
from `self_guard.py` at S5. Standard library only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard_install  # noqa: E402  (siblings in tools/, shipped beside this file)
from self_guard_rules import (  # noqa: E402
    SETTINGS_NAMES,
    config_lines,
    load_json,
    read_text,
)
from self_guard_shell import CU_KEY  # noqa: E402

GIT_TIMEOUT = 5  # seconds per git call; the hook entry allows 15


def git_program() -> str | None:
    """The full path of git. A bare name would let Windows take a `git.exe` that lies in
    the repository (US-426 S5); an entry of PATH that is no full path is skipped too."""
    name = "git.exe" if os.name == "nt" else "git"  # which() adds .exe from 3.12 only
    for folder in os.environ.get("PATH", os.defpath).split(os.pathsep):
        found = os.path.isabs(folder) and shutil.which(os.path.join(folder, name))
        if found:
            return found
    return None


def run_git(args: list[str], cwd: str) -> str | None:
    git = git_program()
    if not git:
        return None
    try:
        done = subprocess.run(
            [git, *args], cwd=cwd, capture_output=True, text=True, timeout=GIT_TIMEOUT
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def home_of(where: str) -> Path:
    """The folder a call in `where` belongs to, outside any `.git` (run-5 lead 6)."""
    parts = Path(os.path.expanduser(where)).parts
    path = Path(*parts[: parts.index(".git")]) if ".git" in parts else Path(*parts)
    while not path.is_dir() and path != path.parent:
        path = path.parent
    return path


class Guard:
    """What this repository and user have that a call may switch off."""

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        roots = {Path(cwd)}
        top = run_git(["rev-parse", "--show-toplevel"], cwd)
        if top:
            roots.add(Path(top))
        config = os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
        found = {r / ".claude" / n for r in roots for n in SETTINGS_NAMES}
        self.settings = {p.resolve() for p in found | {Path(config) / "settings.json"}}
        self.homes = {p.parent for p in self.settings}  # `rm -rf .claude` (lead 4)
        self.homes.add((Path.home() / ".claude").resolve())
        above = (Path(cwd).resolve(), *Path(cwd).resolve().parents)  # a non-git project
        self.homes |= {p / ".claude" for p in above if (p / ".claude").is_dir()}
        self.cache = {(Path(config) / "plugins").resolve()}  # the installed guard
        self.kind, self.hook, self.files, self.configs = "", None, set(), set()
        self.runner: set[Path] = set()  # a hook manager's generated folder (husky's _)
        self.folders: set[Path] = set()  # removing or disarming one disarms the hook
        rel = run_git(["rev-parse", "--git-path", "hooks/pre-push"], cwd)
        common = run_git(["rev-parse", "--git-common-dir"], cwd)
        if rel is None or common is None:
            rel, common = self._broken_git(cwd)  # run-5 lead 5: git cannot answer
            if rel is None:
                return
        link = Path(os.path.abspath(Path(cwd, rel)))  # a symlinked hook keeps its place
        stub = link.resolve()
        user = guard_install.delegating_hook(stub, strict=False)
        if guard_install.MARKER in (read_text(stub) or ""):
            self.kind, self.hook, self.files = "own", stub, {stub, link}
        elif user is not None:
            opened, user = user, user.resolve()  # a link: git opens it (US-426 S5)
            saved = {p.parent / guard_install.DELEGATE for p in (opened, user)}
            self.kind, self.hook = "delegated", user
            self.files = {stub, opened, user} | saved
        else:
            return
        xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        if self.kind == "delegated" and stub.parent.name == "_":
            self.runner = {stub.parent}  # husky v9's generated runner folder
            bins = stub.parent.parent.parent / "node_modules" / ".bin"  # run-6 #18
            self.files |= {Path(xdg, "husky", "init.sh")}
            self.files |= {bins / tool for tool in ("sh", "git", "tr", "dirname")}
        gitdir = Path(cwd, common).resolve()
        here = Path(cwd, run_git(["rev-parse", "--git-dir"], cwd) or common).resolve()
        pointers = {here / "commondir", here / "gitdir", gitdir / "commondir"}  # #16
        pointers |= (
            {Path(top, ".git")} if top and Path(top, ".git").is_file() else set()
        )
        self.files |= {gitdir / "HEAD", here / "HEAD"} | pointers
        pointer = {Path(top, ".git")} if top else set()  # a worktree's `.git` file
        self.folders = (  # BUG-419: its folder is the project root, not a guard folder
            {p.parent for p in self.files - pointer}
            | self.runner
            | {gitdir, link.parent}
        )
        self.folders -= {Path(xdg), Path(xdg, "husky").parent}
        places = [Path(xdg, "git", "config"), Path.home() / ".gitconfig"]
        trees = [gitdir, here, *gitdir.glob("worktrees/*")]  # config.worktree (S5)
        trees = [p / "config.worktree" for p in trees]
        self.configs = _included(
            {p.resolve() for p in [*places, gitdir / "config", *trees]}
        )

    @staticmethod
    def _broken_git(cwd: str) -> tuple[str | None, str | None]:
        """Where the hook is when git cannot read the repository: the nearest
        `.git` folder above `cwd`, judged from its files alone, its own
        `core.hooksPath` included (run-6 disputed lead: a husky set-up)."""
        for folder in (Path(cwd).resolve(), *Path(cwd).resolve().parents):
            if (folder / ".git").is_dir():
                gitdir = folder / ".git"
                moved = dict(
                    ((s, k), v)
                    for s, k, v in config_lines(read_text(gitdir / "config"))
                )
                hooks = moved.get(("core", "hookspath"))
                base = (
                    Path(folder, os.path.expanduser(hooks))
                    if hooks
                    else gitdir / "hooks"
                )
                return str(base / "pre-push"), str(gitdir)
        return None, None

    def markets(self) -> set[str]:
        """The marketplaces cu is enabled from: removing one removes cu with it."""
        keys = [k for p in self.settings for k in self._plugins(p) if CU_KEY.match(k)]
        return {k.partition("@")[2] for k in keys} - {""}

    @staticmethod
    def _plugins(path: Path) -> dict:
        value = load_json(read_text(path)).get("enabledPlugins")
        return value if isinstance(value, dict) else {}


def _included(configs: set[Path], depth: int = 3) -> set[Path]:
    """Git config files and the files they include (run-6 #17), a few levels deep."""
    found, todo = set(configs), set(configs)
    for _ in range(depth):
        nxt = set()
        for config in todo:
            for section, key, value in config_lines(read_text(config)):
                if section.startswith("include") and key == "path" and value:
                    target = Path(config.parent, os.path.expanduser(value.strip('"')))
                    nxt.add(target.resolve())
        todo = nxt - found
        found |= todo
    return found
