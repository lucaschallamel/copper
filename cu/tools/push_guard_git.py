"""What the push guard asks git and git's own words: options, folders, remotes."""

from __future__ import annotations

import functools
import re
import subprocess
from pathlib import Path

from push_guard_text import MAY_PUSH, Refused

PROTECTED = ("main", "master")
GIT_TIMEOUT = 5  # seconds per git call; the hook entry allows 15 (D5)
RUN = {"capture_output": True, "text": True, "timeout": GIT_TIMEOUT, "check": False}
RUN["errors"] = "surrogateescape"  # a non-UTF-8 config byte is text, not a crash (S4)
UNSEEN = re.compile(r"[${}*?\[]")  # filled in by the shell after the guard looks
GIT_VALUE = {"-c", "--namespace", "--exec-path", "--config-env", "--attr-source"}
GIT_MOVE = {"-C", "--git-dir", "--work-tree"}
GIT_FLAGS = {"-p", "--paginate", "-P", "--no-pager", "--bare", "--no-replace-objects"}
GIT_FLAGS |= {"--literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs"}
GIT_FLAGS |= {"--icase-pathspecs", "--no-optional-locks", "--no-advice"}
PLUMBING_PUSH = {"send-pack", "http-push"}  # update remote refs without `push`
CONFIG_ROUTES = ("push.", "remote.", "branch.")  # -c keys that reroute a push
UNRESOLVED = "its destination cannot be determined"


def _git(args: list[str], cwd: str | None) -> str | None:
    done = subprocess.run(["git", *args], cwd=cwd, **RUN)
    return done.stdout.strip() if done.returncode == 0 else None


def _git_head(words: list[str]) -> tuple[int, dict]:
    """Where the git subcommand is, and where git looks (`-C`, `--git-dir`)."""
    head = {"moved": False, "chdirs": [], "lost": None, "unknown": False}
    i = 1
    while i < len(words) and words[i].startswith("-"):
        name, joined = words[i].split("=")[0], "=" in words[i]
        takes = (name in GIT_VALUE or name in GIT_MOVE) and not joined
        value = words[i + 1] if takes and i + 1 < len(words) else ""
        key = value.lower()
        routes = key.startswith(CONFIG_ROUTES) and "push" in words[i + 2 :]
        if name == "-c" and (routes or key.startswith("alias.")):  # an alias can push
            raise Refused(f"{UNRESOLVED} (a `-c` setting changes where it pushes)")
        if name == "-c" and MAY_PUSH.search(value):  # `core.editor=git push ...`
            raise Refused(f"{UNRESOLVED} (a `-c` command names git push)")
        if name == "-C" and takes:
            head["chdirs"].append(value)
        elif name in GIT_MOVE:
            head["lost"] = "git is pointed at another repository"
        head["unknown"] |= name not in GIT_VALUE | GIT_MOVE | GIT_FLAGS
        head["moved"] |= name in GIT_MOVE
        i += 2 if takes else 1
    return i, head


def _git_args(words: list[str]) -> tuple[list[str], dict] | None:
    """Arguments after `push`, and where git looks; None if not a push."""
    i, head = _git_head(words)
    sub = words[i] if i < len(words) else ""
    if sub == "push":
        return words[i + 1 :], head
    if sub in PLUMBING_PUSH:
        raise Refused(f"{UNRESOLVED} (`git {sub}` updates remote refs directly)")
    if not sub or UNSEEN.search(sub):  # cut short, or `git $SUB`
        raise Refused(f"{UNRESOLVED} (the git command is not visible)")
    if head["unknown"] and "push" in words[i:]:  # `--attr-source HEAD push` (S5 audit)
        raise Refused(f"{UNRESOLVED} (a git option it does not know)")
    return None


@functools.lru_cache(maxsize=None)  # noqa: UP033 (functools.cache needs 3.9; 3.8+)
def _builtins() -> frozenset:
    """Git's builtins, which an alias of the same name never replaces (TD-209), less
    the deprecated ones (`whatchanged`), which an alias does replace (git help config;
    S5)."""
    names = []
    for kind in ("builtins", "deprecated"):
        try:
            done = subprocess.run(["git", f"--list-cmds={kind}"], **RUN)
        except (OSError, subprocess.SubprocessError):
            return frozenset()  # an alias is then resolved anyway: the safe side
        if done.returncode != 0:
            return frozenset()
        names.append(set(done.stdout.split()))
    return frozenset(names[0] - names[1])


def _corrects(raw: list[str], dirs) -> bool:
    """git runs a misspelt command as the nearest one (`psuh`): help.autocorrect."""
    if any("autocorrect" in w.lower() for w in raw):  # `-c`, GIT_CONFIG_* (S5)
        return True
    off = {None, "", "0", "false", "no", "off", "never", "show"}
    return any(_git(["config", "help.autocorrect"], d) not in off for d in dirs)


@functools.lru_cache(maxsize=None)  # noqa: UP033 (functools.cache needs 3.9; 3.8+)
def _installed() -> frozenset:
    """Git's commands and the `git-<sub>` programs on PATH; empty if git cannot say."""
    try:
        done = subprocess.run(["git", "--list-cmds=main,others"], **RUN)
    except (OSError, subprocess.SubprocessError):
        return frozenset()  # then an unknown subcommand is refused: the safe side
    return frozenset(done.stdout.split()) if done.returncode == 0 else frozenset()


def _remotes(cwd: str | None) -> set[str]:
    return set((_git(["remote"], cwd) or "").split())


def _protected(remote: str | None, cwd: str | None) -> set[str]:
    """Lower-cased: a remote on a case-insensitive filesystem takes `MAIN` as main.
    Every remote's default branch counts, whichever remote or URL is named: two remotes
    can share a URL, and only one may have its HEAD recorded (S5 audit)."""
    names = set(PROTECTED)
    for name in _remotes(cwd):
        prefix = f"refs/remotes/{name}/"  # full name: `--short` misleads (S5 audit)
        default = _git(["symbolic-ref", f"{prefix}HEAD"], cwd)
        if default and default.startswith(prefix):
            names.add(default[len(prefix) :])
    return {n.lower() for n in names}


def _routed(remote: str | None, cwd: str | None) -> str | None:  # push or mirror
    if not remote:
        return None
    # pre-config remotes: `git remote` does not list them, `git push` still reads them
    for legacy in (f"remotes/{remote}", f"branches/{remote}"):
        path = _git(["rev-parse", "--git-path", legacy], cwd)
        if path and Path(cwd or ".", path).exists():
            return f"{legacy} file"
    if remote not in _remotes(cwd):
        return None
    push = _git(["config", "--get-all", f"remote.{remote}.push"], cwd)
    return push or _git(["config", "--get", f"remote.{remote}.mirror"], cwd)


def _strip(name: str) -> str:
    for prefix in ("refs/heads/", "heads/"):  # git reads `heads/main` as the branch
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def _owner(target: str, cwd: str | None) -> str | None:
    """The configured remote whose tracking refs hold `target` (names may hold `/`)."""
    owners = [r for r in _remotes(cwd) if target.startswith(f"refs/remotes/{r}/")]
    return max(owners, key=len) if owners else None


def _places(
    dirs: list, targets: list[str], home_set: bool = False
) -> tuple[list, str | None]:
    """The directories `cd` or `git -C` may lead to from each of `dirs`."""
    for target in targets:
        if UNSEEN.search(target) or target == "-":
            return dirs, "a directory the shell fills in"
        if target.startswith("~") and home_set:  # `HOME=x; cd ~` (S7 F4)
            return dirs, "HOME is changed in the command"
        try:
            found = {Path(d or Path.cwd()) / Path(target).expanduser() for d in dirs}
        except RuntimeError:  # `~nosuchuser` (S4): no such home
            return dirs, "a home directory that does not exist"
        if len(found) > 64:  # S5 audit: candidates multiply with each target
            return dirs, "too many directories to follow"
        dirs = sorted(str(d) for d in found if d.is_dir())
        if not dirs:
            return dirs, "a directory that does not exist yet"
    return dirs, None
