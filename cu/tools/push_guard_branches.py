"""Whether git refuses a branch change, so that the old branch is the one pushed: the
new name is taken, or the one to switch to is nowhere (US-427)."""

from __future__ import annotations

from push_guard_git import PROTECTED, Git
from shell_starts import Run

# they make no branch; any other program may, `./new.sh` as well as `gh pr checkout`
QUIET = set(
    "[ [[ : cat cd cp date echo exit export false grep head jq ls mkdir mv popd "
    "printf pushd pwd read rm sed set sleep sort tail tee test touch true unset wait "
    "wc".split()
)
QUIET_GIT = set(
    "add am blame branch cat-file checkout cherry-pick clean commit config describe "
    "diff for-each-ref format-patch grep init log ls-files ls-remote merge mv push "
    "rebase reflog remote reset restore rev-list rev-parse revert rm shortlog show "
    "show-ref stash status switch symbolic-ref tag worktree".split()
)
MAKES = set("--copy --force --no-track --quiet --track".split())  # and `-qf`
BRINGS = "brings"  # in the notes: an earlier command may have fetched or made a branch
ANY = ""  # among the branches: the call took some away, and does not say which


def heads(git: Git, notes: dict) -> dict[str, bool]:
    """The branches of the repository that the call made (True) or took away (False)."""
    return notes.setdefault((git.place(), "heads"), {})


def brings(name: str, run: Run, git: Git | None = None) -> None:
    """Note a program that may make a branch: a switch to one not seen here may work."""
    quiet = QUIET_GIT if git else QUIET
    alias = git and git.config(f"alias.{name}")  # it is judged by itself
    makes = name == "stash" and "branch" in run.words  # `git stash branch new`
    quiet = name in quiet and not makes
    if quiet or alias or (not git and "-c" in run.words):
        return
    for notes in run.state.notes:
        notes[BRINGS] = True


def made_or_deleted(git: Git, notes: dict, names: list[str], options: set[str]) -> bool:
    """`git branch x`, `git branch -D x`. Returns whether git refuses to make it."""
    letters = set("".join(o[1:] for o in options if o[1:2] != "-"))
    longs = {o.partition("=")[0] for o in options if o[1:2] == "-"}
    if names and longs <= MAKES and letters <= set("cCfqt"):
        copies = letters & {"c", "C"} or "--copy" in longs
        name = names[-1 if copies else 0]
        failed = refused(
            git, notes, name, True, bool(letters & {"C", "f"} or "--force" in options)
        )
        heads(git, notes)[name] = True
        return failed
    elif letters & {"d", "D"} or "--delete" in options:
        if "r" in letters or "--remotes" in options:
            return False
        known = bool(names) and not any("$" in name for name in names)
        gone = names if known else [ANY]
        heads(git, notes).update({name: not known for name in gone})
    return False


def refused(git: Git, notes: dict, name: str, made: bool, forced: bool) -> bool:
    """Git does not make the branch, or does not find it. A protected name counts as
    one that git takes, and so does one that the text does not explain."""
    if not name or name.lower() in PROTECTED or "$" in name:
        return False
    changed = heads(git, notes)
    if made:
        return not changed.get(ANY) and _taken(git, changed, name, forced)
    return not notes.get(BRINGS) and _nowhere(git, changed, name)


def _names(git: Git, kind: str) -> list[str]:
    listed = git.ask("for-each-ref", "--format=%(refname)", kind).splitlines()
    return [ref[len(kind) + 1 :] for ref in listed]


def _taken(git: Git, changed: dict[str, bool], name: str, forced: bool) -> bool:
    """The branch is there, or `fix` is and this one is `fix/a`, or the reverse; force
    helps with the first only."""
    there = {**dict.fromkeys(_names(git, "refs/heads"), True), **changed}
    return any(
        f"{other}/".startswith(f"{name}/") or name.startswith(f"{other}/")
        for other, held in there.items()
        if held and other != ANY and not (forced and other == name)
    )


def _nowhere(git: Git, changed: dict[str, bool], name: str) -> bool:
    if changed.get(name) or not git.ask("rev-parse", "--git-dir"):
        return False
    if name in _names(git, "refs/heads") and name not in changed:
        return False
    if name in (n.partition("/")[2] for n in _names(git, "refs/remotes")):
        return False
    # `git checkout v1` leaves every branch; `git switch v1` is refused. Git still knows
    # a branch that the call took away
    detaches = git.sub in ("checkout", "rebase") or {"-d", "--detach"} & set(git.args)
    known = detaches and name not in changed
    return not (known and git.ask("rev-parse", "--verify", "--quiet", name))
