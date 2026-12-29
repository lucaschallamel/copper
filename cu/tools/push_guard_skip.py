"""The push guard's rules for a call that skips the git hooks (TD-237, US-427 D4)."""

from __future__ import annotations

from push_guard_git import Git
from push_guard_text import Refused
from push_guard_words import _long
from shell_state import EXPORTED

BYPASS = "skips the git hooks, the cu pre-push guard among them"
SKIPS_HOOKS = f"`--no-verify` {BYPASS}"
# each subcommand that runs a hook: its short, then its long options that take a value
VALUES: dict[str, tuple[str, set[str]]] = {
    "commit": (
        "mFcCt",
        {"--message", "--file", "--template", "--author", "--date", "--trailer"}
        | {"--reuse-message", "--reedit-message", "--fixup", "--squash", "--cleanup"}
        | {"--pathspec-from-file"},
    ),
    "merge": (
        "mFsX",
        {"--message", "--file", "--strategy", "--strategy-option", "--cleanup"}
        | {"--into-name"},
    ),
    "pull": ("sX", {"--strategy", "--strategy-option", "--cleanup", "--depth"}),
    "rebase": ("sXxC", {"--strategy", "--strategy-option", "--onto", "--exec"}),
    **{
        name: ("mX", {"--mainline", "--strategy", "--strategy-option", "--cleanup"})
        for name in ("cherry-pick", "revert")
    },
    "am": ("Cp", {"--patch-format", "--directory", "--include", "--exclude"}),
    "push": ("o", {"--push-option", "--repo", "--receive-pack", "--exec"}),
}
COMMIT_JOINED = "uS"  # `-S[<key>]`, `-u[<mode>]`: a value only when joined


def _cluster(sub: str, letters: str) -> tuple[bool, bool]:
    """Short options in one word: is a skip among them, is the next word a value."""
    for at, letter in enumerate(letters):
        if (
            sub in ("commit", "am") and letter == "n"
        ):  # elsewhere a dry run, `--no-stat`
            return True, False
        if letter in VALUES[sub][0]:
            return False, at == len(letters) - 1
        if sub == "commit" and letter in COMMIT_JOINED:
            break
    return False, False


def _skips(sub: str, args: list[str]) -> bool:
    value = False
    for arg in args:
        if value:
            value = False
            continue
        name = arg.split("=")[0]
        if arg == "--":
            return False
        if len(name) >= len("--no-v") and "--no-verify".startswith(name):
            return True
        if arg.startswith("--"):
            value = "=" not in arg and _long(name, VALUES[sub][1])
        elif arg.startswith("-"):
            skipped, value = _cluster(sub, arg[1:])
            if skipped:
                return True
    return False


def judge_skip(git: Git, env: dict[str, list[str]]) -> None:
    if git.sub not in VALUES:
        return
    if _skips(git.sub, git.args):
        raise Refused(SKIPS_HOOKS)
    if any(s.lower().startswith("core.hookspath") for s in git.settings):
        raise Refused(f"`-c core.hooksPath` {BYPASS}")
    if git.moved_hooks():
        raise Refused(f"`core.hooksPath`, changed by this call, {BYPASS}")
    if "0" in env.get("HUSKY", []) and EXPORTED + "HUSKY" in env:
        raise Refused(f"`HUSKY=0` {BYPASS}")
