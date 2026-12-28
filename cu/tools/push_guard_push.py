"""The push guard's rules for a push: where it goes and whether that is protected."""

from __future__ import annotations

import re

from push_guard_git import (
    PROTECTED,
    UNRESOLVED,
    UNSEEN,
    _git,
    _git_args,
    _git_head,
    _owner,
    _places,
    _protected,
    _routed,
    _strip,
)
from push_guard_text import MAY_PUSH, Refused
from push_guard_words import _long, _runs_pager

EXPANDERS = {"eval", "xargs", "source", "."}  # re-read or extend the git words
EXPANDERS |= {"parallel"}  # GNU parallel: `parallel git push ::: main` (BUG-424 F5)
# a redirect that makes no file: `2>&1`, `>/dev/null`; text joined on is a file's name
NO_FILE = re.compile(r"(?<![<>&\\])(?:\d?>&\d|[\d&]?>>?[ \t]*/dev/null)(?=[\s;|&)]|$)")
REF_PLACES = (">", "git-dir", "GIT_DIR", ".git")  # where a ref file may be written
PUSH_VALUE = {"--push-option", "--receive-pack", "--exec", "--recurse-submodules"}
PUSH_EVERY = {"--all", "--mirror", "--branches"}
FOLLOWS_UPSTREAM = {"upstream", "tracking"}  # push.default; two names, one meaning
PUSH_NONE = {"--help", "-h", "--dry-run", "-n"}  # nothing is pushed
SHORT_VALUE = re.compile(r"-[^-=]*o")  # `-o`, `-fo`: o takes the next word
# TD-209 S4: non-push git commands that only file or read text; any other git command
# whose arguments name git push may run them (`rebase --exec`, `bisect run`,
# `submodule foreach`, `fetch --upload-pack`) and is refused.
TEXT_SUBS = {"commit", "tag", "notes", "log", "show", "shortlog", "stash", "merge"}
TEXT_SUBS |= {"revert", "cherry-pick", "status", "diff", "blame", "add", "rm", "mv"}
TEXT_SUBS |= {"restore", "describe", "rev-parse", "ls-files", "grep", "config"}


def _parse_push(args: list[str]) -> list[str] | None:
    """Remote, then refspecs; None for `--help` or `--dry-run` in option position."""
    positionals, i = [], 0
    while i < len(args):
        arg = args[i]
        name = arg.split("=", 1)[0]
        if arg == "--":
            return positionals + args[i + 1 :]
        if _long(name, PUSH_EVERY):
            raise Refused(f"`{arg}` pushes every branch, main included")
        if _long(name, {"--repo"}):
            raise Refused(f"{UNRESOLVED} (`--repo` names the remote)")
        if arg in PUSH_NONE:
            return None
        if (_long(name, PUSH_VALUE) and "=" not in arg) or SHORT_VALUE.fullmatch(arg):
            i += 1  # its value is never an option or a refspec
        elif not arg.startswith("-"):
            positionals.append(arg)
        i += 1
    return positionals


def _source(src: str, cwd: str | None, ctx: dict) -> str:
    """The ref git pushes for a refspec with no destination: what `src` resolves to."""
    if ctx["refs"]:
        raise Refused(f"{UNRESOLVED} (a ref was repointed earlier in the command)")
    full = _git(["rev-parse", "--symbolic-full-name", src], cwd) or ""
    if src in ("HEAD", "@") and (ctx["moved"] or not full.startswith("refs/heads/")):
        raise Refused(f"{UNRESOLVED} (HEAD is not a branch here)")
    if not full:  # not there yet: made by this command, or git refuses it
        if _strip(src) in ctx["created"]:  # `git checkout -b x && git push -u origin x`
            return _strip(src)
        text = NO_FILE.sub(" ", ctx["text"])  # BUG-428 F8, F11
        if any(mark in text for mark in REF_PLACES):  # S7 F2
            raise Refused(f"{UNRESOLVED} (`{src}` may be written as a ref first)")
        return _strip(src)
    if full.startswith("refs/tags/"):
        return full  # a tag is no branch
    if not full.startswith("refs/heads/"):
        raise Refused(f"{UNRESOLVED} (`{src}` is not a branch here)")
    return full[len("refs/heads/") :]  # a symbolic ref counts as its target


def _destination(spec: str, cwd: str | None, ctx: dict) -> str:
    dst = spec.lstrip("+")
    if ":" not in dst:
        return _source(dst, cwd, ctx)
    src, dst = dst.split(":", 1)
    if not dst and not src:  # `:` and `+:` push every matching branch
        raise Refused("`:` pushes every matching branch, main included")
    if not dst or dst in ("HEAD", "@"):
        return _source(dst or src, cwd, ctx)
    return _strip(dst)


def _judge_bare(remote: str | None, cwd: str | None, moved: bool) -> None:
    if moved:
        raise Refused(f"{UNRESOLVED} (a bare push after a directory change)")
    if _git(["config", "push.default"], cwd) == "matching":
        raise Refused("push.default is `matching`, which pushes main too")
    target = _git(["rev-parse", "--symbolic-full-name", "@{push}"], cwd) or ""
    push_remote = _owner(target, cwd)
    if push_remote is None:
        raise Refused(f"{UNRESOLVED} (no push destination is configured)")
    if remote and remote != push_remote:
        raise Refused(f"{UNRESOLVED} (a bare push to a remote other than its own)")
    if _routed(push_remote, cwd):
        raise Refused(f"{UNRESOLVED} (remote.{push_remote}.push or mirror is set)")
    # Every name git may push to: the tracking ref's, the branch's own, its upstream's;
    # a fetch refspec can rename the tracking ref (S5 audit).
    current = _source("HEAD", cwd, {"refs": False, "moved": False})
    merge = _git(["config", f"branch.{current}.merge"], cwd) or ""
    names = {target[len(f"refs/remotes/{push_remote}/") :], current, _strip(merge)}
    protected = _protected(push_remote, cwd)
    for branch in sorted(n for n in names if n.lower() in protected):
        named = branch if branch.lower() in PROTECTED else "the remote's default branch"
        raise Refused(f"it pushes to {named}")  # never echo a repo's own name


def _judge_push(args: list[str], ctx: dict) -> None:
    positionals = _parse_push(args)
    if positionals is None:
        return
    if any(UNSEEN.search(p) for p in positionals):  # filled in after we look
        raise Refused(f"{UNRESOLVED} (the shell fills in the remote or branch)")
    if ctx["lost"]:
        raise Refused(f"{UNRESOLVED} ({ctx['lost']})")
    remote, specs = (positionals[0], positionals[1:]) if positionals else (None, [])
    if not specs:
        _judge_bare(remote, ctx["dirs"][0], ctx["moved"])
        return
    for cwd in ctx["dirs"]:  # every repository the push may run in (S5 audit)
        if _routed(remote, cwd):
            raise Refused(f"{UNRESOLVED} (remote.{remote}.push or mirror is set)")
        protected = _protected(remote, cwd)
        follows = _git(["config", "push.default"], cwd) in FOLLOWS_UPSTREAM
        for spec in specs:
            dst = _destination(spec, cwd, ctx)
            if follows and spec.partition(":")[2] == "":  # BUG-428 G3
                _judge_upstream(dst, protected, cwd, ctx)
            if dst.lower() in protected:
                raise Refused(f"it pushes to {dst}")


def _judge_upstream(
    branch: str, protected: set[str], cwd: str | None, ctx: dict
) -> None:
    """`push.default=upstream`: a named push goes to the branch's upstream (measured),
    not to its own name."""
    say = f"push.default sends it to the branch's upstream; name it: {branch}:{branch}"
    if ctx["switched"]:
        raise Refused(f"{UNRESOLVED} ({say})")
    merge = _strip(_git(["config", f"branch.{branch}.merge"], cwd) or "")
    if merge.lower() in protected:
        raise Refused(f"it pushes to {merge} ({say})")


def _judge_subtree(args: list[str], head: dict, state: dict) -> None:
    """`git subtree push --prefix=<dir> <remote> [<local>:]<branch>`: any word may be
    the branch, as options and values may follow it."""
    dirs, lost = _places(state["dirs"], head["chdirs"])  # `git -C ../b subtree push`
    lost = lost or state["lost"] or head["lost"]
    if lost or any(UNSEEN.search(a) for a in args):
        raise Refused(f"{UNRESOLVED} (`git subtree push` to a branch it cannot see)")
    words = [a for b, a in zip(["", *args], args) if b not in ("-P", "--prefix")]
    names = {_strip(a.lstrip("+").rpartition(":")[2]) for a in words}
    for cwd in dirs:
        for name in sorted(n for n in names if n.lower() in _protected(None, cwd)):
            raise Refused(f"it pushes to {name}")


def _judge_mention(words: list[str], raw: list[str], start, state) -> None:
    """A non-reader segment naming git and push: allowed only if understood."""
    before = {w.rsplit("/", 1)[-1] for w in words[: start or 0]}
    if start is None or before & EXPANDERS:
        raise Refused(f"{UNRESOLVED} (a command it cannot read names git push)")
    found = _git_args(words[start:])
    if found is None and start == 0:
        i, head = _git_head(words)
        sub, args = (words[i] if i < len(words) else ""), words[i + 1 :]
        runs = sub not in TEXT_SUBS or (sub == "grep" and _runs_pager(args))
        if runs and MAY_PUSH.search(" ".join(args)):  # S4 F1: `rebase --exec`
            raise Refused(
                f"{UNRESOLVED} (`git {sub}` may run a command naming git push)"
            )
        verb = next((a for a in args if not a.startswith("-")), "")
        if sub == "subtree" and UNSEEN.search(verb):
            raise Refused(f"{UNRESOLVED} (`git subtree {verb}` may be a push)")
        if sub == "subtree" and "push" in args:
            _judge_subtree(args[args.index("push") + 1 :], head, state)
        return  # a visible git command that only files text: `commit -m "#12 push"`
    if found is None:
        raise Refused(f"{UNRESOLVED} (git behind a command it cannot read)")
    if state["hidden"] and any(w[:1] == "#" for w in raw):
        raise Refused(f"{UNRESOLVED} (a quoted `#` hides part of the push)")
    args, head = found
    dirs, lost = _places(state["dirs"], head["chdirs"])
    moved = state["moved"] or head["moved"] or start > 0
    lost = state["lost"] or head["lost"] or lost
    ctx = {"dirs": dirs, "moved": moved, "lost": lost, "refs": state["refs"]}
    ctx["switched"] = state["switched"]
    _judge_push(args, {**ctx, "text": state["text"], "created": state["created"]})
