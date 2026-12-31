"""What the cu self guard protects in one place (TD-208): the settings files, the
plugin cache, the cu `pre-push` and `commit-msg` hooks and git's config that move them.
Split by job from `self_guard.py` at S5. Standard library only.
"""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import commit_guard  # noqa: E402  (siblings in tools/, shipped beside this file)
import guard_install  # noqa: E402
from self_guard_rules import (  # noqa: E402
    CU_KEY,
    SETTINGS_NAMES,
    config_lines,
    load_json,
    read_text,
)

MOST_FILES = 1000  # of the installed cu plugin, all its versions together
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

    _installed: set[Path] | None = None
    _between: set[Path] | None = None

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        roots = {Path(cwd)}
        top = run_git(["rev-parse", "--show-toplevel"], cwd)
        if top:
            roots.add(Path(top))
        config = os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
        found = {r / ".claude" / n for r in roots for n in SETTINGS_NAMES}
        found.add(Path(config) / "settings.json")
        self.settings = found | {p.resolve() for p in found}  # a link, and its file
        self.homes = {p.parent for p in self.settings}  # `rm -rf .claude` (lead 4)
        self.homes.add((Path.home() / ".claude").resolve())
        above = (Path(cwd).resolve(), *Path(cwd).resolve().parents)  # a non-git project
        self.homes |= {p / ".claude" for p in above if (p / ".claude").is_dir()}
        self.cache = {(Path(config) / "plugins").resolve()}  # the installed guard
        self.kind, self.files, self.configs = "", set(), set()  # `kind`: of `pre-push`
        self.second: set[Path] = set()  # what the `commit-msg` hook needs (US-433)
        self.calls: dict[Path, set[str]] = {}  # a user's own hook, our scripts in it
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
        own = guard_install.delegating_hook
        user = own(link, strict=False) or own(stub, strict=False)
        if guard_install.MARKER in (read_text(stub) or ""):
            self.kind, self.files = "own", {stub, link}
        elif user is not None:
            self.kind = "delegated"
            self.files = {stub, link} | self._through(user, guard_install.DELEGATE)
        second = self._commit_hook(link.with_name(commit_guard.NAME))
        self.second -= self.files  # one file may serve both hooks
        self.files |= self.second
        if not self.files:
            return
        xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        if "delegated" in (self.kind, second) and stub.parent.name == "_":
            self._husky(stub.parent, Path(xdg, "husky", "init.sh"))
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

    def _husky(self, runner: Path, start: Path) -> None:
        """What husky v9 runs before a hook: its generated folder, its start file, and
        the programs that `node_modules/.bin` can put in the way."""
        self.runner = {runner}
        bins = runner.parent.parent / "node_modules" / ".bin"  # run-6 #18
        self.files |= {start} | {bins / t for t in ("sh", "git", "tr", "dirname")}
        if self.second:
            self.second |= {bins / tool for tool in ("grep", "sed")}
            self.files |= self.second

    def _through(self, hook: Path, script: str) -> set[Path]:
        """The files of a user's own hook that calls our script, saved beside it."""
        real = hook.resolve()  # a link: git opens its file (US-426 S5)
        self.calls.setdefault(real, set()).add(script)
        return {hook, real, hook.parent / script, real.parent / script}

    def _commit_hook(self, link: Path) -> str:
        """The cu `commit-msg` hook, also one that somebody edited: how it is there."""
        stub = link.resolve()
        if commit_guard.MARKER in (read_text(stub) or ""):
            self.second = {stub, link}
            return "own"
        own = commit_guard.delegating_hook  # our script may lie beside the link
        user = own(link) or own(stub)
        if user is None:
            return ""
        self.second = {stub, link} | self._through(user, commit_guard.DELEGATE)
        return "delegated"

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

    def plugin_files(self) -> set[Path]:
        """The installed files of the cu plugin that its guards run from (S4 #2)."""
        if self._installed is None:
            found = (
                path
                for cache in self.cache
                for folder in ("tools", "hooks", "bin")
                for path in cache.glob(f"cache/*/cu/*/{folder}/*")
                if path.suffix != ".pyc" and path.is_file()
            )
            self._installed = set(itertools.islice(found, MOST_FILES))
        return self._installed

    def plugin_folders(self) -> set[Path]:
        """Those between the cache and its files: `rm -rf` of one takes them."""
        if self._between is None:
            above = {folder for path in self.plugin_files() for folder in path.parents}
            self._between = {
                f for f in above if any(c in f.parents for c in self.cache)
            }
        return self._between

    def enables(self, path: Path) -> bool:
        """This settings file switches cu on."""
        plugins = self._plugins(path).items()
        return any(CU_KEY.match(key) and value is True for key, value in plugins)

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
