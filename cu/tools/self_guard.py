"""PreToolUse self guard: the agent cannot switch off its own guards (TD-208).

Core's plugin only, fed by `bin/cu-rules self-guard`; a refusal is exit 2, reason on
stderr. It refuses disabling or uninstalling the `cu` plugin, a settings change that
turns `cu` or every hook off, and removing or redirecting the cu `pre-push` guard.
Command text and computed file contents only: a guard, not a guarantee (ADR-053 D14).
It refuses what it cannot compute, and has no off-switch: the user runs these
commands themselves. Rules: `self_guard_rules.py`, `self_guard_shell.py` (shell words).
"""

from __future__ import annotations

import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard_install  # noqa: E402  (siblings in tools/, shipped beside this file)
from self_guard_rules import (  # noqa: E402
    FILE_TOOLS,
    RULE,
    SETTINGS_NAMES,
    SHELL_TOOLS,
    TARGET,
    UNINSTALL,
    Refused,
    claude_settings,
    config_lines,
    edit_result,
    git_config_writes,
    judge_settings,
    read_call,
    read_text,
)
from self_guard_shell import (  # noqa: E402
    ASSIGNMENT,
    GLOB,
    assigned,
    call_facts,
    copies_over,
    inline_program,
    lex,
    names_path,
    plugin_off,
    reads_only,
    run_positions,
    same,
    walk,
)
from self_guard_state import Guard, home_of  # noqa: E402
from self_guard_text import past_comments, readable  # noqa: E402

EXPANDS = re.compile(r"`|\$(?![A-Za-z_]\w*|\{[A-Za-z_]\w*\})")


def quiet(words: list[str]) -> bool:
    """Only assignments, each `$` a plain `$NAME`/`${NAME}`: `$(..)`, `$'..'`, `$[..]`,
    `${x@P}`, `${a[..]}` can run a command (S4 r3 #1, S5 F2), as can `env -S..` (S5)."""
    return all(ASSIGNMENT.match(w) and not EXPANDS.search(w) for w in words)


@lru_cache(maxsize=1 << 16)
def _names(word: str, kind: str, here: str, guard: Guard, deep: bool = True) -> bool:
    """`names_path` once per word: one call repeats a word thousands of times (BUG-421).
    Each call has its own `Guard`, so no answer outlives the call it was given for."""
    paths = guard.files | guard.runner if kind == "deep" else getattr(guard, kind)
    return names_path(word, paths, here, deep)


@lru_cache(maxsize=1 << 16)
def _named_settings(word: str, here: str, guard: Guard) -> bool:
    # a look-up that raises is not caught: `_judge_named` then refuses the call
    return (
        _names(word, "settings", here, guard)
        or _names(word, "homes", here, guard, deep=False)
        or claude_settings(Path(here, os.path.expanduser(word)).resolve())
    )


# --- the file tools ------------------------------------------------------------------


def _judge_file(tool: str, data: dict, guard: Guard) -> None:
    name = data.get("file_path") or data.get("notebook_path")
    if not isinstance(name, str):  # run-6 deferred: no path to judge
        if TARGET.search(json.dumps(data)):
            raise Refused("the guard cannot tell which file this call writes")
        return
    path = Path(guard.cwd, os.path.expanduser(name)).resolve()  # run-5 lead 9: `~`
    home = home_of(str(path))  # a path below cwd may be another repository (#5)
    same_place = home == Path(guard.cwd).resolve()
    for owner in (guard,) if same_place else (guard, Guard(str(home))):
        _judge_file_for(tool, data, path, owner)  # run-6 #2: both places


def _judge_file_for(tool: str, data: dict, path: Path, owner: Guard) -> None:
    for place in owner.runner | owner.cache:
        if path == place or place in path.parents:  # S4 re #6; the cache (run-5)
            raise Refused("it changes a file that runs the cu guard")
    settings = same(path, owner.settings) or claude_settings(path)
    if not (settings or same(path, owner.files | owner.configs)):
        return
    if tool == "NotebookEdit":
        raise Refused(f"a notebook edit of {path.name}, a file a guard depends on")
    before = read_text(path)
    after = edit_result(tool, data, before)
    if after is None:  # AC2: what cannot be computed is refused (S4 re #5)
        raise Refused(f"the guard cannot compute this edit of {path.name}")
    if settings:
        judge_settings(path, after, before, frozenset(owner.markets()))
    else:
        _judge_guard_file(path, after, before, owner)


def _judge_guard_file(path: Path, after: str, before: str | None, guard: Guard) -> None:
    """Git's config, the user's delegating hook, or one of cu's own hook files."""
    if path in guard.configs:
        if config_lines(after) != config_lines(before):
            raise Refused(
                "it changes git config that moves or hides the cu pre-push guard"
            )
    elif path == guard.hook and guard.kind == "delegated":
        lines = (before or "").split("\n")  # sh ends a line at \n only (S7 delta #1)
        calls = [  # run-7 #4: the line that runs the guard, not a comment naming it
            i
            for i, ln in enumerate(lines)
            if guard_install.DELEGATE in ln.split("#", 1)[0]
        ] or [i for i, ln in enumerate(lines) if guard_install.DELEGATE in ln]
        upto = calls[0]
        if after.split("\n")[: upto + 1] != lines[: upto + 1]:  # S4 #9, whole lines
            raise Refused(
                "it changes your hook up to its call to the cu pre-push guard"
            )
    else:
        raise Refused("it changes a file the cu pre-push guard depends on")


# --- the shell tools -----------------------------------------------------------------


def _unknown(words: list[str], why: str) -> None:
    """A write naming a target, where the guard cannot know the folder or path."""
    if not reads_only(words) and any(TARGET.search(w) for w in words):
        raise Refused(f"it writes {why}")


def _judge_shell(command: str, guard: Guard, depth: int = 0) -> None:
    found, markets = lex(command), guard.markets()
    segments = [words for words, _ in found]
    grouped = [lasts for _, lasts in found]  # a cd that may not last (run-7 #16)
    targeted = bool(TARGET.search(assigned(segments)))  # `h=.git/hooks` (lead 2)
    for words, here in walk(segments, guard.cwd, grouped):
        if depth < 3:  # `bash -c '...'`: the quoted command is judged too (S4 #4)
            for word in words:
                if " " in word and TARGET.search(word):
                    _judge_shell(word, guard, depth + 1)
        if plugin_off(words, markets):
            raise Refused("it disables, uninstalls or re-points the cu plugin")
        if here is None:
            _unknown(words, "after a cd the guard cannot follow")
            continue
        program = inline_program(words)
        if ".claude" in program and "settings" in program:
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
    for owner in {guard, *_owners(segments, guard, grouped)}:
        if owner.kind:
            _judge_hook(command, segments, owner, grouped)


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
    named = any(
        _named_settings(w, here, guard)
        or (i not in runs and _names(w, "cache", here, guard))
        for i, w in enumerate(words)
    )
    if named or (".claude" in command and set(words) & set(SETTINGS_NAMES)):
        raise Refused("it writes Claude settings or plugin files that can enable cu")
    if copies_over(words, guard.homes, here):  # run-7 #3, S7 delta #6
        raise Refused("it copies or moves a .claude folder over the settings")


def _owners(segments: list[list[str]], guard: Guard, grouped: list) -> set[Guard]:
    """The repositories a command reaches besides its own (run-6 #5): a path it
    names (absolute or relative), the folder a `cd` moves to, a `git -C` folder."""
    places = set()
    for words, here in walk(segments, guard.cwd, grouped):
        base = here or guard.cwd
        places.add(Path(base))
        after_c = [words[i + 1] for i, w in enumerate(words[:-1]) if w == "-C"]
        places |= {Path(base, os.path.expanduser(w)) for w in after_c}
        named = [w for w in words if "/" in w and TARGET.search(w)]
        places |= {Path(base, os.path.expanduser(w)) for w in named}
    homes = {home_of(str(p)) for p in places} - {Path(guard.cwd)}
    return {Guard(str(h)) for h in homes}


def _judge_hook(
    command: str, segments: list[list[str]], guard: Guard, grouped: list | None = None
) -> None:
    if UNINSTALL.search(command):
        raise Refused("it uninstalls the cu pre-push guard")
    names = {p.name for p in guard.folders if p.name.startswith(".")}  # .git, .husky
    for words, here in walk(segments, guard.cwd, grouped):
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


def _judge_call(tool: str, given: dict, guard: Guard) -> None:
    if tool not in SHELL_TOOLS:
        _judge_file(tool, given, guard)
        return
    command = given.get("command")
    if isinstance(command, str):
        command = read_call(tool, command)  # S5 #4 paths, TD-237 D11, length cap
        if command is None:
            return  # only readers on a guarded path: the bash reading cannot add
    if not isinstance(command, str):  # run-6 deferred: nothing to judge
        if TARGET.search(json.dumps(given)):
            raise Refused("the guard cannot tell which command this call runs")
        return
    _judge_named(command, guard)
    if tool != "PowerShell":
        _judge_past_comments(given["command"], guard)


def _judge_named(command: str, guard: Guard) -> None:
    # the shim's prefilter holds the same words and globs (run-6 #7)
    if TARGET.search(command) or GLOB.search(command) or "{" in command:
        try:
            _judge_shell(command, guard)
        except Refused:
            raise
        except Exception as error:  # `judge` reads the raw call: encoded names pass
            raise Refused("the guard could not check this call") from error


def _judge_past_comments(command: str, guard: Guard) -> None:
    """What the lexer dropped after a `#` (BUG-421 S5). It only adds refusals: the call
    itself is judged first."""
    texts, in_doubt = past_comments(command)
    judged = [text for text in texts if readable(text)]
    for text in judged:
        _judge_named(read_call("Bash", text), guard)
    unread = (texts and not judged) or not readable(in_doubt)
    if unread and TARGET.search(command):
        # a shell still runs the lines before a quote left open
        raise Refused("it names a guarded file and leaves a quote open")


def judge(raw: str) -> str | None:
    """The refusal message for one hook input, or None to let the call run. Every
    refusal names the call, so the user can run it themselves (AC3, S7)."""
    given: dict = {}
    try:
        data = json.loads(raw)
        tool = data.get("tool_name") if isinstance(data, dict) else None
        if tool not in SHELL_TOOLS | FILE_TOOLS:
            return None
        raw_input = data.get("tool_input") or {}
        if not isinstance(raw_input, dict):  # S7 delta #7: judge() always answers
            if TARGET.search(json.dumps(raw_input)):
                raise Refused("the guard cannot read this call's input")
            return None
        given = raw_input
        _judge_call(tool, given, Guard(data.get("cwd") or os.getcwd()))
        return None
    except Refused as refused:
        return f"{refused}{_named(given)}. {RULE}"
    except Exception:  # never let a broken guard wave a target through (D5)
        probe = json.dumps(given) if given else raw  # never transcript_path
        if TARGET.search(probe):
            return f"the guard could not check this call{_named(given)}. {RULE}"
        return None


def _named(given: dict) -> str:
    call = given.get("command") or given.get("file_path") or given.get("notebook_path")
    return f" (the call: {str(call)[:200]})" if call else ""


def main() -> int:
    reason = judge(sys.stdin.read())
    if reason is None:
        return 0
    print(f"cu self guard: refused: {reason}.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
