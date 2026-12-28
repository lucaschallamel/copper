"""The self guard on a shell command: its segments, the text they run, the places they
reach."""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

from push_guard_text import shell_words
from push_guard_words import SHELL_RUNNERS, redefines
from self_guard_calls import TARGET
from self_guard_cd import KEYWORDS, reached, unmoved, walk
from self_guard_find import acts_on_found, tested
from self_guard_lists import handed
from self_guard_names import _holds_settings, _named_settings, _names
from self_guard_paths import GLOB, copies_over
from self_guard_rules import SETTINGS_NAMES, UNINSTALL, Refused, git_config_writes
from self_guard_shell import (
    ASSIGNMENT,
    READERS,
    SUBSTITUTION,
    assigned,
    call_facts,
    expanded,
    inline_program,
    launched,
    lex,
    plugin_off,
    reads_only,
    run_positions,
)
from self_guard_state import Guard, home_of

SHELLS = SHELL_RUNNERS | {"csh", "tcsh", "fish"}  # they run what is piped to them
RUNNERS = SHELLS | {"trap", "watch"}  # a shell runs a text they are given
ENV_SPLITS = ("-S", "--split-string")  # `env -S 'rm x'` runs the text
GLOB_MOST = 64  # paths one glob may name; each repository costs several git calls
EXPANDS = re.compile(r"`|\$(?![A-Za-z_]\w*|\{[A-Za-z_]\w*\})")


def quiet(words: list[str]) -> bool:
    """Only assignments, each `$` a plain `$NAME`/`${NAME}`: `$(..)`, `$'..'`, `$[..]`,
    `${x@P}`, `${a[..]}` can run a command (S4 r3 #1, S5 F2), as can `env -S..` (S5)."""
    return all(ASSIGNMENT.match(w) and not EXPANDS.search(w) for w in words)


# --- the shell tools -----------------------------------------------------------------


def _unknown(words: list[str], why: str) -> None:
    """A write naming a target, where the guard cannot know the folder or path."""
    if not reads_only(words) and any(TARGET.search(w) for w in words):
        raise Refused(f"it writes {why}")


def _judge_text(
    words: list[str], here: str | None, guard: Guard, depth: int, shell: bool
) -> None:
    """The quoted commands in a segment (`bash -c '...'`, S4 #4). What a shell runs is
    read as that shell reads it, and judged in the folder it runs in too (BUG-424)."""
    names = {Path(w).name for w in words}  # `shell`: one may read what echo prints
    runs = not reads_only(words) and bool(
        names & RUNNERS
        or (shell and names & {"echo", "printf"})
        or ("env" in names and any(w.startswith(ENV_SPLITS) for w in words))
    )
    direct = runs and Path((launched(words) or [""])[0]).name in RUNNERS
    moved = here != guard.cwd and TARGET.search(here or "")  # `cd .git/hooks`
    if moved:  # `ls "$(rm -f pre-push)"`: it runs there (S4 re #1)
        for inner in {m[0] or m[1] for w in words for m in SUBSTITUTION.findall(w)}:
            _judge_shell(inner, guard, here, depth + 1)
    for word in words:
        text = shell_words(word) if runs and re.search(r"\$'|\{", word) else word
        if not re.search(r"\s" + (r"|[<>;&|]\S" if runs else ""), text):
            continue  # one word; `bash -c '>pre-push'` is a command (S4 #1)
        for base in {guard.cwd, here} if runs else {guard.cwd}:
            inside = base == here and moved
            globbed = direct and GLOB.search(text)  # `bash -c 'cd .gi?; rm h*/p*'`
            if inside or globbed or TARGET.search(text):
                _judge_shell(text, guard, base, depth + 1)


def _judge_shell(command: str, guard: Guard, base: str | None, depth: int = 0) -> None:
    """`base`: the folder the command starts in, None when it cannot be known."""
    found = lex(command)
    segments = [words for words, _ in found]
    given = TARGET.search(command) and redefines(command, READERS | {"sed", "git"})
    if given and any(_calls(words, end, given) for words, end in found):
        raise Refused("it redefines a command that only reads")  # BUG-424 F24
    grouped = [lasts for _, lasts in found]  # a cd that may not last (run-7 #16)
    strict = list(walk(segments, base, grouped))
    places = {here for _, here in strict if here} or {guard.cwd}
    if acts_on_found(command, {"pre-push", *SETTINGS_NAMES}, places):
        raise Refused(
            "it finds a settings file or the pre-push guard and may change it"
        )
    _judge_segments(segments, strict + handed(found, strict), command, guard, depth)
    done = [strict]
    stayed = list(walk(segments, base, grouped, bare=True))
    if stayed not in done:  # a `cd` in a block or a condition may not have run (S5)
        _judge_segments(segments, stayed, command, guard, depth)
        done.append(stayed)
    if base is not None:  # the same call, each `cd` followed as a shell does (D7)
        for follow in (reached, unmoved):  # `unmoved`: a `cd` that did not run (G8)
            placed = follow(segments, base, grouped)
            if placed not in done:
                fed = placed + handed(found, placed)
                _judge_segments(segments, fed, command, guard, depth)
            done.append(placed)


def _calls(words: list[str], end, names: set[str]) -> bool:
    """Runs one of `names`, or gives it to `eval`. `diff() {` defines it, `diff(a)` is
    another language: code written to a file is no redefinition (S4 #3)."""
    rest = launched(words)
    while rest and rest[0] in KEYWORDS:
        rest = launched(rest[1:])
    if not rest or (end.token.startswith("(") and len(rest) == 1):
        return False
    if rest[0] in RUNNERS:
        return any(names & set(w.split()) for w in rest[1:])
    return Path(rest[0]).name in names


def _judge_segments(
    segments: list, placed: list, command: str, guard: Guard, depth: int
) -> None:
    markets = guard.markets()
    # `| sudo sh` too
    shell = any(Path((launched(w) or [""])[0]).name in SHELLS for w in segments)
    targeted = bool(TARGET.search(assigned(segments)))  # `h=.git/hooks` (lead 2)
    for words, here in placed:
        if depth < 3:
            _judge_text(words, here, guard, depth, shell)
        if plugin_off(words, markets):
            raise Refused("it disables, uninstalls or re-points the cu plugin")
        if here is None:
            _unknown(words, "after a cd the guard cannot follow")
            continue
        program = inline_program(words)
        inside = ".claude" in program or _holds_settings(Path(here), guard)
        if "settings" in program and inside:
            raise Refused("an inline program names a Claude settings file")
        if reads_only(words):
            continue
        if quiet(words):  # BUG-419: `f=<cache>` runs nothing; a settings value counts
            _judge_settings_words(words, command, here, guard, set(range(len(words))))
            continue
        if any("$" in w or "`" in w for w in words):
            if targeted:
                raise Refused(
                    "it writes to a path built from a variable naming a settings file "
                    "or the pre-push guard"
                )
            _unknown(words, "to a path the shell builds later")
        _judge_settings_words(words, command, here, guard)
    for owner in {guard, *_owners(placed, guard)}:
        if owner.kind:
            _judge_hook(command, placed, owner)


def _plain(command: str, words: list[str]) -> bool:
    """Nothing else in the call runs, renames or primes the program (S5 delta)."""
    found, runs_text = call_facts(command)
    if any(map(ASSIGNMENT.match, words)) or found - {tuple(words)}:
        return False  # each fact is computed once per call (S5 delta #2)
    return not runs_text


def _judge_settings_words(
    words: list[str], command: str, here: str, guard: Guard, runs: set | None = None
) -> None:
    if runs is None:  # BUG-419 AC2: a cache file run or read is no write
        runs = run_positions(words) if _plain(command, words) else set()
    skip = tested(words)
    named = any(
        _named_settings(w, here, guard)
        or (i not in runs and _names(w, "cache", here, guard))
        for i, w in enumerate(words)
        if i not in skip
    )
    if named or (".claude" in command and set(words) & set(SETTINGS_NAMES)):
        raise Refused("it writes Claude settings or plugin files that can enable cu")
    if copies_over(words, guard.homes, here):  # run-7 #3, S7 delta #6
        raise Refused("it copies or moves a .claude folder over the settings")


@lru_cache(maxsize=64)
def _guard_of(home: str) -> Guard:
    """One per repository and call: each starts several git processes (S4 #5)."""
    return Guard(home)


def _owners(placed: list, guard: Guard) -> set[Guard]:
    """The repositories a command reaches besides its own (run-6 #5): a path it
    names (absolute or relative), the folder a `cd` moves to, a `git -C` folder."""
    places = set()
    for words, here in placed:
        base = here or guard.cwd
        places.add(Path(base))
        after_c = [words[i + 1] for i, w in enumerate(words[:-1]) if w == "-C"]
        places |= {Path(base, os.path.expanduser(w)) for w in after_c}
        places |= {p for w in after_c if GLOB.search(w) for p in _globbed(w, base)}
        named = [w for w in words if "/" in w and TARGET.search(w)]
        places |= {Path(base, os.path.expanduser(w)) for w in named}
        if not reads_only(words):
            places |= {p for w in named if GLOB.search(w) for p in _globbed(w, base)}
    homes = {home_of(str(p)) for p in places} - {Path(guard.cwd)}
    return {_guard_of(str(h)) for h in homes}


def _globbed(word: str, base: str) -> set[Path]:
    """What `*/.git/hooks/pre-push` names from above the repositories (BUG-428 G12)."""
    wild = sum(bool(GLOB.search(part)) for part in word.split("/"))
    found = expanded(os.path.expanduser(word), base, GLOB_MOST + 1) if wild < 5 else ()
    if wild >= 5 or len(found) > GLOB_MOST:  # a deep pattern would search the disk
        raise Refused("it writes to more guarded paths than the guard can follow")
    return {Path(f) for f in found}


def _judge_hook(command: str, placed: list, guard: Guard) -> None:
    if UNINSTALL.search(command):
        raise Refused("it uninstalls the cu pre-push guard")
    names = {p.name for p in guard.folders if p.name.startswith(".")}  # .git, .husky
    for words, here in placed:
        editor = any(w.startswith(("GIT_EDITOR=", "EDITOR=")) for w in words)
        if editor and "config" in words:
            raise Refused("it edits git config in an editor the guard cannot see")
        git_config_writes(words, bool(guard.runner))
        program = inline_program(words)
        if (
            "pre-push" in program
            or "hookspath" in program
            or ("hooks" in program and (".git" in program or "husky" in program))
        ):
            raise Refused("an inline program names the cu pre-push guard")
        if here is None or reads_only(words):  # not `quiet`: `h=<hook>` (S5 delta #2)
            continue
        skip = tested(words)
        words = [w for i, w in enumerate(words) if i not in skip]
        if any(Path(w.rstrip("/")).name in names for w in words[1:]):
            raise Refused("it copies or moves over a folder that holds the cu guard")
        if any(
            _names(w, "configs", here, guard) or w.endswith(".gitconfig") for w in words
        ):
            raise Refused(
                "it writes git's config, which can move the cu pre-push guard"
            )
        hooked = any(_names(w, "deep", here, guard) for w in words)
        if hooked or any(_names(w, "folders", here, guard, deep=False) for w in words):
            raise Refused("it changes or removes the cu pre-push guard")
