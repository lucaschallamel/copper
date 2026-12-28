"""The push guard's rules for a call that skips the git hooks (TD-237)."""

from __future__ import annotations

import re

from push_guard_git import GIT_MOVE, GIT_VALUE
from push_guard_text import Refused, _says_skip
from push_guard_words import _long, name_of

# text that may run a hook skip: `--no-v`, or a short-option word holding `n`
SKIP_HINT = re.compile(r"no-v|(?<![\w-])-[A-Za-z]*n")
SKIPPER_WORD = re.compile(r"\b(?:push|commit|merge|rebase|am|pull)\b")
RIPGREP = re.compile(r"rg(\.exe)?")
# BUG-419 AC8: commit's short options that take a value end a cluster (`-mn`: m="n");
# `-S[<key>]` and `-u[<mode>]` take only a joined value, never the next word (S4 #6)
COMMIT_VALUE, COMMIT_JOINED = set("mFcCt"), set("uS")
SKIPPERS = ("push", "commit", "merge", "rebase", "am", "pull")  # each: --no-verify
SKIPS_HOOKS = "`--no-verify` skips the git hooks, the cu pre-push guard among them"
# TD-237 AC4: an option the shell builds (`--no-$(echo verify)`, `-$(echo n)`,
# `--no-verif{y,}`) may be a hook skip; the values below stay values (`-m "$(...)"`)
EXPANDS = re.compile(r"[$`{*?\[]")
SHORT_VALUES = {  # one literal: dict `|=` needs 3.9 and the guard runs on 3.8
    "commit": COMMIT_VALUE,
    "merge": set("mFsX"),
    "pull": set("mFsX"),
    "rebase": set("sXx"),
    "push": set("o"),
}
LONG_VALUES = {"--message", "--file", "--template", "--author", "--date", "--trailer"}
LONG_VALUES |= {"--reuse-message", "--reedit-message", "--fixup", "--squash"}
LONG_VALUES |= {"--cleanup", "--strategy", "--strategy-option", "--onto", "--exec"}
LONG_VALUES |= {"--into-name", "--pathspec-from-file", "--push-option", "--repo"}
LONG_VALUES |= {"--receive-pack", "--patch-format", "--resolvemsg"}
BUILT = f"{SKIPS_HOOKS} (an option the shell builds may be one)"


def _judge_no_verify(words: list[str]) -> None:
    """`git push|commit|merge|rebase --no-verify` (or commit's `-n`) bypasses the hooks
    (BUG-419 AC8, Rule 07 Control 4). Elsewhere `-n` is `--dry-run` or `--no-stat`."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        name = words[i].split("=")[0]
        takes = name in GIT_VALUE | GIT_MOVE and "=" not in words[i]
        i += 2 if takes else 1
    sub, args = (words[i], words[i + 1 :]) if i < len(words) else ("", [])
    # `git com$(echo mit) -n`, `$g "$x$y" "$n$v"`: a subcommand the shell builds (S4 r2)
    if EXPANDS.search(sub) and any(
        SKIP_HINT.search(a) or EXPANDS.match(a) for a in args
    ):
        raise Refused(BUILT)
    if sub == "config":
        _judge_alias_write(args)
    if sub not in SKIPPERS:
        return
    skip = ended = False  # any word, `--` and option values included (S4 re #3)
    for arg in args:
        if skip:
            skip = False
            continue
        if ended:  # after `--`: pathspecs, never an option the shell builds (S4 #8)
            if arg.startswith("--no-v"):  # the literal still refuses, as before
                raise Refused(SKIPS_HOOKS)
            continue
        if arg == "--":
            ended = True
            continue
        name = arg.split("=")[0]
        if len(name) >= 6 and "--no-verify".startswith(name):  # `--no-v` on (am: S4 r3)
            raise Refused(SKIPS_HOOKS)
        if arg.startswith("--"):
            if EXPANDS.search(name):  # `--no-$(echo verify)`, `--no-verif{y,}`
                raise Refused(BUILT)
            skip = "=" not in arg and _long(name, LONG_VALUES)
        elif arg.startswith("-") and len(arg) > 1:
            skip = _judge_cluster(sub, arg[1:])
        elif sub != "push" and EXPANDS.match(arg):  # `$(printf -- --no-ver)ify`
            raise Refused(BUILT)  # a push refuses `$` on its own path


def _spells_skip(words: list[str]) -> bool:
    """`commit --no-verify` given to any program: `./mygit`, `xargs {}` (BUG-424 F6)."""
    searches = RIPGREP.fullmatch(name_of(words)) is not None
    if searches and not any(w.startswith("--pre") for w in words):
        return False  # it searches for the words
    at = next((i for i, w in enumerate(words) if w in SKIPPERS), len(words))
    options = [w.split("=")[0] for w in words[at + 1 :]]
    return any(len(o) >= 6 and "--no-verify".startswith(o) for o in options)


def _judge_unseen_head(words: list[str]) -> None:
    """A command word the shell fills in may be git: judge its words as git's, and
    refuse a skip near a skipper the word itself may spell (S4 #3)."""
    _judge_no_verify(["git", *words[1:]])
    if SKIPPER_WORD.search(words[0]) and SKIP_HINT.search(" ".join(words)):
        raise Refused(BUILT)


def _judge_alias_write(args: list[str]) -> None:
    """`git config alias.ci 'commit -n'`, then `git ci`: refuse the write (S4 #7)."""
    for i, arg in enumerate(args):
        key, joined, value = arg.partition("=")
        if not key.lower().startswith("alias."):
            continue
        value = value if joined else (args[i + 1] if i + 1 < len(args) else "")
        if _says_skip("git " + value.lstrip("!")) or _says_skip(value.lstrip("!")):
            raise Refused(f"{SKIPS_HOOKS} (an alias that skips the hooks)")


def _judge_cluster(sub: str, letters: str) -> bool:
    """A short-option cluster; True when the next word is its value."""
    values = SHORT_VALUES.get(sub, set())
    for k, letter in enumerate(letters):
        if EXPANDS.match(letter):  # `-$(echo n)`
            raise Refused(BUILT)
        if sub == "commit" and letter == "n":
            raise Refused(SKIPS_HOOKS)
        if sub == "commit" and letter in COMMIT_JOINED:  # the rest is its value
            return False
        if letter in values:  # the rest, or the next word, is its value
            return k == len(letters) - 1
    return False
