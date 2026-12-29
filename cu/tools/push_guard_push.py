"""The push guard's rules for a push: which branches it writes, which are protected."""

from __future__ import annotations

from fnmatch import fnmatchcase

from push_guard_git import (
    PROTECTED,
    TOLD,
    Git,
    branch_name,
    branch_untold,
    current_branch,
)
from push_guard_text import Refused, _braces
from push_guard_words import _long
from shell_params import BRANCH

EVERY = {"--all", "--mirror", "--branches"}
VALUED = {"--push-option", "--receive-pack", "--exec", "--recurse-submodules", "--repo"}
SUBTREE_VALUED = {"-P", "--prefix", "-m", "--message", "-b", "--branch", "--onto"}
FOLLOWS_UPSTREAM = ("upstream", "tracking")  # push.default: two names, one meaning
HEADS = {"HEAD", "@"}
TRUE = {"true", "yes", "on", "1"}


def _parse(args: list[str]) -> tuple[list[str], str, bool, str] | None:
    """The remote and the refspecs, `--repo`, `--tags`, the option that pushes every
    branch; None when nothing is pushed."""
    found, repo, tags, every, i = [], "", False, "", 0
    while i < len(args):
        arg = args[i]
        name, joined, value = arg.partition("=")
        i += 1
        if arg == "--":
            found += args[i:]
            break
        if _pushes_nothing(name):
            return None
        if _long(name, EVERY):
            every = arg
        elif _long(name, VALUED):
            if not joined:
                value = args[i] if i < len(args) else ""
                i += 1
            repo = value if _long(name, {"--repo"}) else repo
        elif arg.startswith("--"):
            tags = tags or arg == "--tags"
        elif arg.startswith("-"):
            _, takes, rest = arg.partition("o")  # `-fo <value>`, `-fo<value>`
            i += bool(takes and not rest)
        else:
            found.append(arg)
    return found, repo, tags, every


def _pushes_nothing(option: str) -> bool:
    """A dry run or a question for help, alone or as in `-fn`."""
    if option.startswith("--"):
        return option == "--help" or _long(option, {"--dry-run"})
    letters = option.partition("o")[0]
    return option.startswith("-") and bool(set(letters) & {"n", "h"})


def _judge_names(git: Git, names: list[str]) -> None:
    protected = git.protected()
    for name in names:
        # `refs/*` is every ref, `*` every branch
        full = "refs/heads/" if name.startswith("refs/") else ""
        if "*" in name and any(fnmatchcase(full + p, name.lower()) for p in protected):
            raise Refused(f"`{name}` pushes every branch it matches, main included")
        if name.lower() in protected:
            # a name read from the repository is never echoed, only a typed one
            typed = name not in TOLD and any(name in a for a in git.args)
            known = name.lower() in PROTECTED or typed
            said = name if known else "the remote's default branch"
            raise Refused(f"it pushes to {said}")


def _current(git: Git, name: str, branch: str) -> str | None:
    """The branch git is on, here or in the folder that the name asks in; None: the
    name is another one."""
    asked = BRANCH.fullmatch(name)
    folder = asked[1] if asked else None
    if folder:
        moved = git.notes.get(git.place(folder))
        return moved or current_branch(git, folder)
    return branch if asked or name in HEADS else None


def _source(git: Git, name: str, branch: str) -> str:
    """The branch a refspec without a destination names."""
    current = _current(git, branch_name(name), branch)
    if current is not None:
        return current
    return branch_name(git.full(name) or name)


def _mapped(name: str, configured: list[str]) -> str | None:
    """Where `remote.<name>.push` sends a branch pushed by its name alone."""
    for spec in configured:
        source, _, target = spec.lstrip("+").partition(":")
        source, target = branch_name(source), branch_name(target)
        start, star, end = source.partition("*")
        if target and star and name.startswith(start) and name.endswith(end):
            return target.replace("*", name[len(start) : len(name) - len(end)])
        if target and name == source:
            return target
    return None


def _target(git: Git, spec: str, branch: str, configured: list[str]) -> str:
    source, colon, target = spec.lstrip("+").partition(":")
    if colon and not source and not target:
        raise Refused("`:` pushes every matching branch, main included")
    if target:
        target = branch_name(target)
        current = _current(git, target, branch)
        return target if current is None else current
    name = _source(git, source, branch)
    if configured and source not in HEADS:
        return _mapped(name, configured) or name
    known = _current(git, source, branch) is not None
    if git.config("push.default") in FOLLOWS_UPSTREAM and not known:
        return branch_name(git.config(f"branch.{name}.merge")) or name
    return name


def _bare(git: Git, branch: str, configured: list[str]) -> list[str]:
    """What a push without a refspec writes: git's config decides."""
    if configured:
        return [_target(git, spec, branch, []) for spec in configured]
    default = git.config("push.default")
    if default == "matching":
        raise Refused("push.default is `matching`, which pushes main too")
    if default in FOLLOWS_UPSTREAM:
        return [branch_name(git.config(f"branch.{branch}.merge"))]
    return [branch]  # under `simple`, git refuses an upstream of another name


def judge_push(git: Git, moved: str | None) -> None:
    """`moved`: the branch an earlier command of the call switched to."""
    parsed = _parse(git.args)
    if parsed is None:
        return
    found, repo, tags, every = parsed
    if every:
        raise Refused(f"`{every}` pushes every branch, main included")
    branch = moved or current_branch(git)
    remote = found[0] if found else repo
    for key in (f"branch.{branch}.pushRemote", "remote.pushDefault"):
        remote = remote or git.config(key)
    remote = remote or git.config(f"branch.{branch}.remote") or "origin"
    if git.config(f"remote.{remote}.mirror").lower() in TRUE:
        raise Refused("remote.<name>.mirror is set, which pushes every branch")
    configured = git.configs(f"remote.{remote}.push")
    specs = [spec for word in found[1:] for spec in _braces(word)]
    if specs:
        names = [_target(git, spec, branch, configured) for spec in specs]
    elif tags:  # tags alone
        return
    else:
        names = _bare(git, branch, configured)
    if "" in names and branch_untold():
        raise Refused("git did not say which branch it pushes")
    _judge_names(git, names)


def judge_subtree(git: Git) -> None:
    """`git subtree push --prefix=<dir> <remote> [<local>:]<branch>`."""
    args = git.args[git.args.index("push") + 1 :]
    words = [a for b, a in zip(["", *args], args) if b not in SUBTREE_VALUED]
    names = [w.lstrip("+").rpartition(":")[2] for w in words if not w.startswith("-")]
    _judge_names(git, [branch_name(n) for n in names[1:]])
