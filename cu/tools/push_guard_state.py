"""What the push guard carries from one segment of a command to the next."""

from __future__ import annotations

import re

from push_guard_alias import ALIAS_PUSH, _alias_sub, _names_alias, _pushing
from push_guard_git import (
    CONFIG_ROUTES,
    PLUMBING_PUSH,
    UNRESOLVED,
    _builtins,
    _git_head,
)
from push_guard_push import TEXT_SUBS
from push_guard_text import MAY_PUSH, Refused
from push_guard_words import _config_write, _runs_pager

QUOTED_HASH = re.compile(r"""['"\\]#""")  # a `#` the shell keeps as text: '#x', \#x
GIT_PLACE = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR")  # anywhere: like git -C
ELSEWHERE = re.compile(r"\b(cd|pushd)\b|\s(-C|-D|--git-dir|--work-tree|--chdir)\b")
CREATE_FLAGS = {"-b", "-B", "-c", "-C", "--create", "--force-create", "--orphan"}
REF_WRITERS = {"symbolic-ref", "update-ref"}  # can point a branch name at main
REMOTE_WRITES = {"add", "set-url", "rename", "set-head", "set-branches"}
ROUTE_KEYS = (*CONFIG_ROUTES, "alias.", "include")  # a `git config` write that does too
# Git commands that keep the branch, upstream and push routing; any other earlier in the
# command makes a later bare or HEAD push unresolvable (S7).
GIT_KEEPS = {"status", "log", "diff", "show", "rev-parse", "ls-files", "grep", "blame"}
GIT_KEEPS |= {"fetch", "pull", "add", "commit", "stash", "tag", "rm", "mv", "restore"}
GIT_KEEPS |= {"merge", "revert", "cherry-pick", "apply", "describe", "reflog", "push"}
SECTION_MOVES = {"--rename-section", "--copy-section", "rename-section", "copy-section"}


def _track(words: list[str], state: dict) -> None:
    """What a git command changes for the segments after it (S7)."""
    i, _ = _git_head(words)
    sub, rest = (words[i] if i < len(words) else ""), words[i + 1 :]
    pushes = sub == "push" or sub in PLUMBING_PUSH or (sub and sub not in _builtins())
    if state["rerouted"] and pushes:  # S5: a later push or alias call, not every git
        raise Refused(f"{UNRESOLVED} (git config changed push routing earlier)")
    runs = sub not in TEXT_SUBS or (sub == "grep" and _runs_pager(rest))
    if runs and _names_alias(" ".join(rest), _pushing(state["dirs"][0])):  # S5
        raise Refused(f"{UNRESOLVED} (`git {sub}` may run a pushing alias)")
    keys = [j for j, w in enumerate(rest) if w.lower().startswith("alias.")]
    for j in keys if sub == "config" else []:  # TD-209 decision 3; every key (S5)
        if j + 1 < len(rest) and _alias_sub(rest[j + 1]) in ALIAS_PUSH:
            raise Refused(f"{UNRESOLVED} (it writes an alias that pushes)")
    # S4 F2: `--rename-section x alias` makes an alias no `alias.` write names
    if sub == "config" and SECTION_MOVES & set(rest):
        if any(w.lower() == "alias" or w.lower().startswith("alias.") for w in rest):
            raise Refused(f"{UNRESOLVED} (it moves a config section into alias)")
    if sub == "config" and any(MAY_PUSH.search(w) for w in rest):  # core.editor too
        raise Refused(f"{UNRESOLVED} (it writes a config value that names git push)")
    if sub == "config" and _config_write(rest, ROUTE_KEYS):
        state["rerouted"] = True  # `git config alias.p push`, `push.default matching`
    elif sub == "remote" and REMOTE_WRITES & set(rest):
        state["rerouted"] = True  # `git remote set-url --push origin ...`
    elif sub not in GIT_KEEPS:
        state["moved"] = True  # `git checkout main && git push`
        state["switched"] = True
    state["refs"] |= (
        sub in REF_WRITERS
    )  # `git symbolic-ref refs/heads/x refs/heads/main`
    if sub == "branch":
        state["created"] |= {w for w in rest if not w.startswith("-")}
    for flag, name in zip(rest, rest[1:]):  # checkout -b, switch -c, worktree add -b
        if sub != "branch" and flag in CREATE_FLAGS:
            state["created"].add(name)


def _start(cwd: str | None, outer: str, inherited: dict) -> dict:
    """The state before the first segment."""
    lost = inherited["lost"]
    if any(name in outer for name in GIT_PLACE):  # `export GIT_DIR=` too
        lost = "GIT_DIR or GIT_WORK_TREE points git elsewhere"
    return {
        "dirs": [cwd],
        "moved": inherited["moved"] or lost is not None,
        "lost": lost,
        "hidden": QUOTED_HASH.search(outer) is not None,
        "fed": False,
        "said": False,  # an earlier segment's text names push
        "fed_skip": False,  # a reader's output piped onward runs a hook skip (TD-237)
        "said_skip": False,  # an earlier reader printed a hook-skip word (TD-237)
        "names_push": re.search(r"\bpush\b|send-pack", outer) is not None,
        "rerouted": False,
        "refs": inherited["refs"],
        "switched": inherited["switched"],  # a branch or its upstream may be new
        "text": outer,
        "created": set(),
    }


def _inherit(outer: str, inherited: dict) -> dict:
    """A `$(...)` may run after any outer segment: what it must assume (S5 audit)."""
    lost = "a push in a command substitution after a directory change"
    return {
        "moved": True,  # no bare or HEAD push: the branch may have changed
        "switched": True,
        "lost": inherited["lost"] or (lost if ELSEWHERE.search(outer) else None),
        "refs": inherited["refs"] or any(w in outer for w in REF_WRITERS),
    }
