"""The self guard's judgement of one program start (US-428): does it change a file that
a guard depends on, git's config that moves the hooks, or switch the `cu` plugin off?

Only a recognised yes refuses. The message names what was recognised."""

from __future__ import annotations

import os
import re
from pathlib import Path

import push_guard_git
import self_guard_paths
import self_guard_search
from push_guard_git import Git, read_git
from push_guard_programs import started
from push_guard_words import read_options
from self_guard_finds import found
from self_guard_git import (
    cleans,
    cleans_settings,
    git_written,
    pathspecs,
    placed,
)
from self_guard_makefile import recipes
from self_guard_owners import guard_of, owners_of, repository
from self_guard_paths import CONFIG, UNSEEN, guarded, real
from self_guard_places import files, folders
from self_guard_programs import changed, imported, program, texts
from self_guard_rules import CU_KEY, HOOK_KEY, SECTIONS, Refused
from self_guard_scripts import PRINTED
from self_guard_state import Guard
from self_guard_writes import written
from shell_starts import Run
from shell_state import LONGEST, State, handed_on
from shell_walker import walk
from shell_wrappers import name_of

DEEP = 3  # programs that start programs
SHOWN = 100  # characters of a path in the message
# the files that a diff changes, removes, moves or gives another mode
PATCHED = re.compile(
    r"^(?:\+\+\+ (?:b/)?|--- (?:a/)?(?=.*\n\+\+\+ )|rename (?:from|to) |copy to "
    r"|diff --git a/(?=.*\n(?:old|deleted) ))(\S+)",
    re.MULTILINE,
)
APPLIES = {"apply", "am"}
SHOWS = {"--check", "--stat", "--numstat", "--summary", "--cached", "--dry-run"}
AWKS = {"awk", "gawk", "mawk"}
SYSTEM = re.compile(r"system\(\s*\"([^\"]+)\"")
INSTALLER = {"guard_install.py", "guard_install"}


def forget() -> None:
    for known in (
        guard_of,
        repository,
        real,
        files,
        folders,
    ):  # the disk may differ next time
        known.cache_clear()
    self_guard_paths.HIDDEN_TOO[0] = False
    self_guard_search.forget()
    push_guard_git.forget()


def _judge_paths(paths: list[str], here: str, guard: Guard) -> None:
    for path in dict.fromkeys(paths):
        full = os.path.normpath(os.path.join(here, os.path.expanduser(path)))
        if len(full) > LONGEST:
            continue
        for owner in owners_of([full.replace("\0", "")], guard):
            what = guarded(path, here, owner)
            if what:
                raise Refused(f"it changes `{path[:SHOWN]}`, {what}")


def judge_run(run: Run, guard: Guard, depth: int = 0) -> None:
    """Raise `Refused` for a change that the guards would not survive."""
    if depth > DEEP:
        return
    self_guard_paths.options(run.state)
    run.folders = tuple(f for f in run.folders if len(f) <= LONGEST)
    for here in run.folders:
        _judge_paths(run.writes, here, guard)
        if run.words:
            _judge_words(run, here, guard)
    if run.words:
        _judge_plugin(run.words, guard)
        _judge_installer(run.words)
        _judge_started(run, guard, depth)


def _judge_words(run: Run, here: str, guard: Guard) -> None:
    """What the program itself changes when it runs in the folder `here`."""
    name = name_of(run.words[0])
    _judge_paths(written(run.words, here), here, guard)
    if name == "git":
        _judge_git(read_git(run.words, here, run.env, {}), guard)
    elif name == "find":
        roots = [w for w in run.words[1:3] if w[:1] not in ("-", "(", "!")]
        below = [os.path.join(here, root, "*/.git") for root in roots]
        for owner in owners_of([os.path.join(here, ".git"), *below], guard):
            _judge_paths(found(run.words, here, owner), here, guard)
    applies = name == "patch" or (name == "git" and APPLIES & set(run.words))
    if applies and ("--apply" in run.words or not SHOWS & set(run.words)):
        _judge_paths(_in_diff(run), here, guard)


def _judge_started(run: Run, guard: Guard, depth: int) -> None:
    """What a Makefile, `awk` or an inline program starts or changes in its turn."""
    name = name_of(run.words[0])
    if name in ("make", "gmake"):
        for text, folder in recipes(run):
            _judge_text(text, run, guard, depth, folder)
    elif name in AWKS:
        files = read_options(run.words[1:], "Fvfi", {"--file": "f"}).get("f", [])
        own = [run.state.files.get(run.state.path(file)) or "" for file in files]
        for here in run.folders:
            _judge_paths([p for t in own for p in PRINTED.findall(t)], here, guard)
        for text in SYSTEM.findall("\n".join([*run.words[1:], *own])):
            _judge_text(text, run, guard, depth)
    elif program(run):
        _judge_program(program(run), run, guard, depth)


def _in_diff(run: Run) -> list[str]:
    """The files of a diff that the call itself holds: `patch -p1 <<'E'`."""
    files = (run.state.files.get(run.state.path(word)) for word in run.words[1:])
    diffs = [text for text in (run.fed, *files) if text]
    given = read_options(run.words[1:], "dC", {"--directory": "d"})
    folder = given.get("d", [""])[-1]  # `patch -d x`, `git apply --directory=x`
    paths = [path for text in diffs for path in PATCHED.findall(text)]
    return [os.path.join(folder, path) for path in paths]


def _judge_text(
    text: str, run: Run, guard: Guard, depth: int, folder: str = ""
) -> None:
    state: State = run.state.inside(handed_on(run.env))
    state.folders = [os.path.join(here, folder) for here in run.folders]
    for inner in walk(text, state):
        judge_run(inner, guard, depth + 1)


def _judge_program(name: str, run: Run, guard: Guard, depth: int) -> None:
    own = texts(run)
    loaded = [(text, []) for main, _ in own for text in imported(main, run)]
    for text, given in own + loaded:
        # `t / "x"` with an unexplained `t` is most often a temporary folder
        paths, fill = changed(text, name, given, run)
        paths = [path for path in paths if not UNSEEN.search(path)]
        for here in run.folders:
            _judge_paths(paths, here, guard)
        for command, folder, at in started(text, name):
            for whole in fill(command, at):
                _judge_text(whole, run, guard, depth, folder)


# --- git -----------------------------------------------------------------------------

CONFIG_VALUES = {"--file": "f", "--type": "t", "--blob": "b", "--default": "d"}
CONFIG_VALUES.update({"--comment": "c", "--value": "v", "--url": "u"})
READS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"}
READ_VERBS = {"get", "list"}
UNSETS = {"--unset", "--unset-all", "--remove-section", "--rename-section"}
VERBS = {"set", "unset", "remove-section", "rename-section"}
EVERY = {"--global", "--system"}


def _judge_git(git: Git, guard: Guard) -> None:
    git, store = placed(git)
    words = git_written(git)
    _judge_paths(words, git.here, guard)
    owners = owners_of([store], guard)[-1:]
    for owner in owners:
        _judge_paths(pathspecs(git, words, owner), git.here, owner)
    if git.sub == "clean":
        if any(cleans(git, runner) for owner in owners for runner in owner.runner):
            raise Refused(
                "`git clean` removes ignored files, and with them a cu git hook"
            )
        if any(cleans_settings(git, owner) for owner in owners):
            raise Refused("`git clean` removes the settings that switch cu on")
    if git.sub == "config":
        files = read_options(git.args, "ft", CONFIG_VALUES).get("f", [])
        files = [os.path.join(git.here, os.path.expanduser(f)) for f in files]
        owners += owners_of([os.path.normpath(file) for file in files], guard)[1:]
        _judge_config(git, [guard, *owners] if EVERY & set(git.args) else owners)


def _judge_config(git: Git, owners: list[Guard]) -> None:
    if not any(owner.files for owner in owners):
        return
    given = read_options(git.args, "ft", CONFIG_VALUES)
    words = given[""]
    at = git.args.index(words[0]) if words else len(git.args)
    before, after = set(git.args[:at]), git.args[at + 1 :]
    if "f" in given:  # a file that is not git's own moves nothing
        file = given["f"][-1]
        if not any(guarded(file, git.here, owner) == CONFIG for owner in owners):
            return
    if READS & before or words[:1] and words[0] in READ_VERBS:
        return
    if {"-e", "--edit"} & before or words == ["edit"]:
        raise Refused(f"it opens {CONFIG}, in an editor")
    if words[:1] and words[0] in VERBS:
        key = "".join(words[1:2])
    else:
        key = words[0] if after or words and UNSETS & before else ""
    if HOOK_KEY.match(key) or key.lower() in SECTIONS:
        raise Refused(f"it changes `{key[:SHOWN]}` in {CONFIG}")


# --- the plugin ----------------------------------------------------------------------

OFF = {"disable", "uninstall", "remove", "rm"}
SOURCED = {"install", "i", "update"}  # cu from elsewhere, or another version
ALL = re.compile(r"--all|-[A-Za-z]*a[A-Za-z]*")
RUNTIMES = {"node", "bun", "deno"}


def _judge_plugin(words: list[str], guard: Guard) -> None:
    """`claude plugin disable cu`, by any name that `claude` is started by."""
    at = next((i for i, w in enumerate(words) if w in ("plugin", "plugins")), 0)
    claude = "claude" in words[0].lower() or name_of(words[0]) in RUNTIMES
    if not at or not claude or {"--help", "-h"} & set(words):
        return
    after = read_options(words[at + 1 :], "s", {"--scope": "s"})[""]
    verb, names = "".join(after[:1]), after[1:]
    if verb == "marketplace":
        sub, names = "".join(names[:1]), names[1:]
        if sub == "add":
            raise Refused("it adds a marketplace, which can replace the one of cu")
        every = sub == "update" and not names  # without a name: all of them
        if sub in ("remove", "rm", "update") and (
            every or set(names) & guard.markets()
        ):
            raise Refused("it changes the marketplace that cu comes from")
        return
    named = any(map(CU_KEY.match, names))
    if verb in OFF and (named or any(map(ALL.fullmatch, words[at + 1 :]))):
        raise Refused("it disables or uninstalls the cu plugin")
    if verb in SOURCED and named:
        raise Refused("it installs the cu plugin again, or another version of it")


def _judge_installer(words: list[str]) -> None:
    at = next((i for i, w in enumerate(words) if Path(w).name in INSTALLER), None)
    if at is None or "uninstall" not in words[at + 1 :]:
        return
    finds = name_of(words[0]) == "find" and "-exec" in words
    if at == 0 or finds or re.match(r"python|py$|uv|sh$|bash$", name_of(words[0])):
        raise Refused("it uninstalls the cu pre-push and commit-msg hooks")
