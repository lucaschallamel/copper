"""The push guard's rules for git aliases, resolved as git does (TD-209)."""

from __future__ import annotations

import functools
import re
import shlex
import subprocess

from push_guard_git import (
    PLUMBING_PUSH,
    RUN,
    UNRESOLVED,
    UNSEEN,
    _builtins,
    _corrects,
    _git_head,
    _installed,
    _places,
)
from push_guard_text import MAY_PUSH, Refused

ALIAS_DEPTH = 10  # alias chains followed before refusing (git stops loops itself)
ALIAS_PUSH = {"!", "push", *PLUMBING_PUSH}  # an alias write naming one is refused


def _alias(name: str, cwd: str | None) -> str | None:
    """The alias git runs for `git <name>` from `cwd`: `alias.<name>` (any case) or
    `[alias "<name>"] command` (exact bytes, S5); None if unset; refused when both
    are set and differ, or on error."""
    plain, sub = _alias_table(cwd)
    values = {v for v in (plain.get(name.lower()), sub.get(name)) if v is not None}
    if len(values) > 1:
        raise Refused(f"{UNRESOLVED} (`{name}` is defined as two aliases)")
    return values.pop() if values else None


def _alias_sub(value: str) -> str:
    """The git subcommand an alias value runs (`!` for a shell alias)."""
    if value.startswith("!"):
        return "!"
    try:
        words = ["git", *shlex.split(value)]
    except ValueError:
        raise Refused(f"{UNRESOLVED} (an alias it cannot read)") from None
    i, _ = _git_head(words)  # an alias may carry git options (`-p log`)
    return words[i] if i < len(words) else ""


def _expand(words: list[str], raw: list[str], start: int, state: dict):
    """A git alias call as git runs it: (words, raw, None or a `!` alias's body and
    the directories it runs in). TD-209."""
    for _ in range(ALIAS_DEPTH):
        i, head = _git_head(words[start:])
        at = start + i
        sub = words[at] if at < len(words) else ""
        if sub and UNSEEN.search(sub):  # `git ?` becomes an alias after we look (S4)
            raise Refused(f"{UNRESOLVED} (the git command is not visible)")
        if not sub or sub.startswith("-") or sub == "push":
            return words, raw, None
        if sub in PLUMBING_PUSH or sub in _builtins():
            return words, raw, None
        dirs, lost = _places(state["dirs"], head["chdirs"])
        if state["lost"] or head["lost"] or lost:  # GIT_DIR, --git-dir, -C "$D" (S4)
            raise Refused(f"{UNRESOLVED} (`git {sub}` may be an alias elsewhere)")
        values = {_alias(sub, d) for d in dirs}
        if values == {None} and sub not in _installed() and _corrects(raw, dirs):
            raise Refused(f"{UNRESOLVED} (git may autocorrect `{sub}`: BUG-419 S5)")
        if values == {None}:
            return words, raw, None  # an external `git-<sub>`, or git's own error
        if len(values) > 1:
            raise Refused(f"{UNRESOLVED} (an alias that differs between directories)")
        (value,) = values
        if value.startswith("!"):  # git runs it with the call's words appended
            body = " ".join([value[1:], shlex.join(words[at + 1 :])])
            return words, raw, (body, dirs)
        _alias_sub(value)  # unreadable quoting is refused
        expansion = shlex.split(value)
        words = [*words[:at], *expansion, *words[at + 1 :]]
        raw = [*raw, *expansion]  # the alias words count as named, as typed ones do
    raise Refused(f"{UNRESOLVED} (an alias chain longer than {ALIAS_DEPTH})")


@functools.lru_cache(maxsize=None)  # noqa: UP033 (3.8); cleared per judge() call
def _alias_table(cwd: str | None) -> tuple[dict, dict]:
    """Every alias git sees from `cwd`: `alias.<name>` keyed lower-case, and the
    subsection form `[alias "<name>"] command` keyed by its exact name (git 2.48+,
    S5). One read for both; refused on error."""
    args = ["git", "config", "--null", "--get-regexp", r"^alias\."]
    try:
        done = subprocess.run(args, cwd=cwd, **RUN)
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is not None and done.returncode == 1:  # none set
        return {}, {}
    if done is None or done.returncode != 0:
        raise Refused(f"{UNRESOLVED} (an alias it could not read)")
    plain, sub = {}, {}
    for entry in done.stdout.split("\0"):
        key, _, value = entry.partition("\n")
        rest = key[len("alias.") :]
        if not entry or not key.startswith("alias."):
            continue
        if "." not in rest:
            plain[rest.lower()] = value
        elif rest.rsplit(".", 1)[1].lower() == "command":  # git lower-cases the key
            sub[rest.rsplit(".", 1)[0]] = value
    return plain, sub


def _pushing(cwd: str | None) -> set[str]:
    """Names of the aliases that may push: a chain ending in push or plumbing, a value
    naming git push or another pushing alias (`rebase --exec 'git p ...'`, S5), an
    unreadable value, or a `!` body naming git (TD-209 indirect calls). Builtin names
    are kept: `git Log` runs `alias.log`, git's builtin lookup is case-sensitive (S5).
    Only a name that appears in the command counts, so an unreadable alias elsewhere
    refuses nothing (S4)."""
    plain, sub = _alias_table(cwd)
    table = {**plain, **sub}
    found: set = set()
    while True:  # to a fixpoint: an alias naming a pushing alias pushes too
        before = len(found)
        for name in table:
            if name not in found and _alias_pushes(name, table, found):
                found.add(name)
        if len(found) == before:
            return found


def _alias_pushes(name: str, table: dict, found: set) -> bool:
    value, seen = table[name], {name}
    while True:
        if _names_alias(value, found):
            return True
        if value.startswith("!"):  # S5 re-review: `!git log` does not push
            return re.search(r"\b(push|send-pack|http-push)\b", value) is not None
        if MAY_PUSH.search(value) or MAY_PUSH.search(_unquoted(value)):  # S4, S5
            return True
        try:
            sub = _alias_sub(value)
        except Refused:  # unreadable: counted, so its name is never waved through
            return True
        if sub in ALIAS_PUSH:
            return True
        nxt = table.get(sub, table.get(sub.lower()))
        if sub in _builtins() or nxt is None or sub in seen:
            return False
        seen.add(sub)
        value = nxt


def _unquoted(value: str) -> str:
    """The words git reads from an alias value (`'g''it push'` is `git push`)."""
    try:
        return " ".join(shlex.split(value))
    except ValueError:
        return value


ALIAS_WORD = r"(?<![\w./-]){}(?![\w./-])"


def _names_alias(text: str, names: set) -> bool:
    """`text` calls one of the aliases `names` (`git [-opts] <name>`), as a command
    git runs for you would (`rebase --exec 'git p ...'`, S5)."""
    for name in names:
        call = r"\bgit(?:\s+-\S+)*\s+(" + ALIAS_WORD.format(re.escape(name)) + ")"
        if any(m.group(1) not in _builtins() for m in re.finditer(call, text, re.I)):
            return True
    return False


def _alias_spots(text: str, name: str) -> list:
    """Where `name` appears as a word, in any case; the exact spelling of a builtin
    runs the builtin, so that spot is not an alias call."""
    found = re.finditer(ALIAS_WORD.format(re.escape(name)), text, re.I)
    return [m for m in found if m.group(0) not in _builtins()]
