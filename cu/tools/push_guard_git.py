"""What the push guard asks git: its config, its branches, its remotes, its builtins."""

from __future__ import annotations

import functools
import os
import subprocess
from dataclasses import dataclass

PROTECTED = ("main", "master")
GIT_TIMEOUT = 5  # seconds per git call; the hook entry allows 15
RUN = {"capture_output": True, "text": True, "timeout": GIT_TIMEOUT, "check": False}
RUN["errors"] = "surrogateescape"  # a non-UTF-8 config byte is text, not a crash
VALUED = {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--config-env"}
VALUED |= {"--attr-source"}
# its questions only read: a repository of another user is read too, as the call may
# name it safe, and none of its programs is run
ASKED = ("-c", "safe.directory=*", "-c", "core.fsmonitor=false")
# nor is a missing object fetched, by a program that the repository's config names. Each
# protocol is named: its own setting wins over `protocol.allow`
for _name in ("", "ssh.", "git.", "http.", "https.", "file.", "ext."):
    ASKED += ("-c", f"protocol.{_name}allow=never")
EVERYWHERE = "--global"  # the place of a user's own config, for every repository
PLACES = {"--git-dir", "--work-tree"}
HOOKS = "core.hookspath"
# `-c` keys that change a push
ROUTES = ("push.", "remote.", "branch.", "alias.", "help.")


SILENT: list = []  # the questions of this call that git did not answer
TOLD: set = set()  # branches that git named for a `$(...)` of this call


@functools.lru_cache(maxsize=None)  # noqa: UP033 (functools.cache needs 3.9; 3.8+)
def _answer(args: tuple, here: str | None) -> str:
    """What git prints, or nothing when it cannot answer. Cleared for each call."""
    try:
        done = subprocess.run(["git", *ASKED, *args], cwd=here, **RUN)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        # a folder that is not there yet is an answer: git runs nothing in it
        missing = isinstance(error, OSError) and here and not os.path.isdir(here)
        if not missing and not isinstance(error, ValueError):
            SILENT.append(args)
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def forget() -> None:
    """For a new call: config may have changed since the last one."""
    _answer.cache_clear()
    SILENT.clear()
    TOLD.clear()


@dataclass
class Git:
    """One git call, and git asked in the same place with the same routes."""

    sub: str
    args: list[str]
    here: str
    before: list[str]  # `git` and its own options, as typed
    options: list[str]  # those that change what git answers
    settings: list[str]  # every `-c` value
    notes: dict  # what the same call changed before it, its config by repository

    def ask(self, *args: str) -> str:
        return _answer((*self.options, *args), self.here)

    def configs(self, key: str) -> list[str]:
        """Read from the whole list, so a call of many git commands asks git once."""
        for place in (self.place(), EVERYWHERE) if self.notes else ():
            if (place, key.lower()) in self.notes:
                return self.notes[place, key.lower()]
        section, _, rest = key.partition(".")
        middle, dot, last = rest.rpartition(".")
        key = f"{section.lower()}.{middle}{dot}{last.lower()}"  # as git lists it
        listed = self.ask("config", "-z", "--list").split("\0")
        found = (entry.partition("\n") for entry in listed)
        return [value for name, _, value in found if name == key]

    def say(self, key: str, values: list[str], everywhere: bool = False) -> None:
        """Config that this command writes; no values: it takes the key away."""
        place = EVERYWHERE if everywhere else self.place()
        self.notes[place, key.lower()] = values

    def moved_hooks(self) -> bool:
        """The call sent git to other hooks than those it finds now."""
        return any((p, HOOKS) in self.notes for p in (self.place(), EVERYWHERE))

    def config(self, key: str) -> str:
        return (self.configs(key) or [""])[-1]

    def ask_in(self, folder: str, *args: str) -> str:
        return _answer((*self.options, *args), self._joined(folder))

    def _joined(self, folder: str) -> str:
        path = os.path.join(self.here, os.path.expanduser(folder))
        return os.path.normpath(path)

    def place(self, folder: str = "") -> str:
        """The repository of a folder: one, by whatever text the folder is named."""
        found = self.ask_in(folder, "rev-parse", "--absolute-git-dir")
        return found or self._joined(folder)

    def full(self, ref: str) -> str:
        """A ref's full name; a symbolic one gives its target."""
        return self.ask("rev-parse", "--symbolic-full-name", ref)

    def protected(self) -> set[str]:
        """Lower-cased: a remote on a case-insensitive disk takes `MAIN` as main. Every
        remote's default branch counts, as two remotes can share a URL."""
        names = set(PROTECTED)
        for remote in self.ask("remote").split():
            prefix = f"refs/remotes/{remote}/"
            default = self.ask("symbolic-ref", f"{prefix}HEAD")
            if default.startswith(prefix):
                names.add(default[len(prefix) :])
        return {n.lower() for n in names}


def _given(env: dict[str, list[str]]) -> list[str]:
    """The settings that `GIT_CONFIG_COUNT` and its keys and values give."""
    count = (env.get("GIT_CONFIG_COUNT") or [""])[-1]
    settings = []
    for i in range(min(int(count), 100) if count.isdecimal() else 0):
        names = (f"GIT_CONFIG_KEY_{i}", f"GIT_CONFIG_VALUE_{i}")
        key, value = ((env.get(name) or [""])[-1] for name in names)
        settings.append(f"{key}={value}")
    return settings


def read_git(
    words: list[str], here: str, env: dict[str, list[str]], notes: dict
) -> Git:
    """The subcommand after git's own options, and where git works."""
    settings = _given(env)
    options, i = [], 1
    if "GIT_DIR" in env:
        options.append(f"--git-dir={env['GIT_DIR'][0]}")
    while i < len(words) and words[i].startswith("-"):
        name, joined, value = words[i].partition("=")
        takes = name in VALUED and not joined
        if takes:
            value = words[i + 1] if i + 1 < len(words) else ""
        if name == "-C":
            here = os.path.join(here, os.path.expanduser(value))
        elif name in PLACES:
            options.append(f"{name}={value}")
        elif name in ("-c", "--config-env"):
            settings.append(value if name == "-c" else _from_env(value, env))
        i += 2 if takes else 1
    routes = [s for s in settings if s.lower().startswith(ROUTES)]
    options += [word for setting in routes for word in ("-c", setting)]
    sub = words[i] if i < len(words) else ""
    return Git(sub, words[i + 1 :], here, words[:i], options, settings, notes)


def _from_env(value: str, env: dict[str, list[str]]) -> str:
    """`--config-env=<key>=<variable>` as the setting it gives."""
    key, _, variable = value.rpartition("=")
    return f"{key}={(env.get(variable) or [''])[0]}"


def builtins() -> set[str]:
    """Git's builtins, which an alias of the same name never replaces, less the
    deprecated ones (`whatchanged`), which it does (git help config)."""
    known = _answer(("--list-cmds=builtins",), None).split()
    return set(known) - set(_answer(("--list-cmds=deprecated",), None).split())


HEAD = ("symbolic-ref", "HEAD")  # the question for the branch git is on


def current_branch(git: Git, folder: str = "") -> str:
    return branch_name(git.ask_in(folder, *HEAD))


def branch_untold() -> bool:
    """Git took too long to name its branch, or did not start."""
    return any(args[-2:] == HEAD for args in SILENT)


def branch_name(ref: str) -> str:
    for prefix in ("refs/heads/", "heads/"):  # git reads `heads/main` as the branch
        if ref.startswith(prefix):
            return ref[len(prefix) :]
    return ref
