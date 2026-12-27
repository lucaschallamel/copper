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
from push_guard import HEREDOC, SHELL_RUNNERS, redefines, shell_words  # noqa: E402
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
    BRACES,
    GLOB,
    KEYWORDS,
    READERS,
    SUBSTITUTION,
    assigned,
    call_facts,
    copies_over,
    inline_program,
    launched,
    lex,
    names_path,
    plugin_off,
    reached,
    reads_only,
    run_positions,
    same,
    walk,
)
from self_guard_state import Guard, home_of  # noqa: E402
from self_guard_text import past_comments, readable  # noqa: E402

SHELLS = SHELL_RUNNERS | {"csh", "tcsh", "fish"}  # they run what is piped to them
RUNNERS = SHELLS | {"trap", "watch"}  # a shell runs a text they are given
ENV_SPLITS = ("-S", "--split-string")  # `env -S 'rm x'` runs the text
PS_COMMENT = re.compile(
    r"('[^']*'|\"[^\"]*\")|<#.*?#>|(?<!\S)#[^\n]*", re.DOTALL
)  # a quoted text is kept whole: its `#` is no comment
FED = "cu_fed_body_"  # stands for a heredoc body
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
    _judge_segments(segments, strict, command, guard, depth)
    if base is not None:  # the same call, each `cd` followed as a shell does (D7)
        followed = reached(segments, base, grouped)
        if followed != strict:
            _judge_segments(segments, followed, command, guard, depth)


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
    named = any(
        _named_settings(w, here, guard)
        or (i not in runs and _names(w, "cache", here, guard))
        for i, w in enumerate(words)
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
        named = [w for w in words if "/" in w and TARGET.search(w)]
        places |= {Path(base, os.path.expanduser(w)) for w in named}
    homes = {home_of(str(p)) for p in places} - {Path(guard.cwd)}
    return {_guard_of(str(h)) for h in homes}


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
    if tool == "PowerShell":  # a comment hides no later line (BUG-424 F31)
        bare = PS_COMMENT.sub(lambda m: m[1] or "", command).replace("#", "_")
        if bare == command:
            return
        if readable(bare):
            _judge_named(bare, guard)
        elif TARGET.search(command):
            raise Refused("it names a guarded file and leaves a quote open")
        return
    _judge_past_comments(given["command"], guard)
    if "$'" in given["command"]:  # a comment in `$'..\\n..'` text (BUG-424 F27)
        _judge_past_comments(command, guard)


def _judge_fed_programs(command: str, guard: Guard) -> None:
    """`cd .claude && python3 - <<E`: the body is read as a `-c` text is, and only in a
    folder that holds guarded files: elsewhere a script may name them (BUG-424 S5).
    A marker stands for the body, which is no shell text."""
    bodies: list[str] = []

    def marked(m: re.Match) -> str:  # beside its command, and past a pipe
        bodies.append(m[4].lower())
        opening = m[0][: m.start(4) - m.start(0)].rstrip("\n")
        mark = f" {FED}{len(bodies) - 1}_ "
        return m[1] + mark + opening[len(m[1]) :] + mark

    bare = HEREDOC.sub(marked, command)
    if not any(name in b for b in bodies for name in (*SETTINGS_NAMES, "pre-push")):
        return
    found = lex(bare)
    segments, ends = [words for words, _ in found], [end for _, end in found]
    for words, here in reached(segments, guard.cwd, ends):
        fed = re.findall(FED + r"(\d+)_", inline_program(words))
        program, at = " ".join(bodies[int(n)] for n in fed), Path(here)
        settings = any(name in program for name in SETTINGS_NAMES)
        if settings and _holds_settings(at, guard):
            raise Refused("an inline program names a Claude settings file")
        if "pre-push" not in program:
            continue
        owners = {guard, *_owners([(words, here)], guard)}
        if any(same(at, o.folders) for o in owners):
            raise Refused("an inline program names the cu pre-push guard")


def _holds_settings(folder: Path, guard: Guard) -> bool:
    return folder.name == ".claude" or same(folder, guard.homes)


def _braces_out(command: str) -> str:
    """Braces expanded. Those of a heredoc body are left out when they cannot be read:
    a shell expands them only in a body it is fed. ValueError: they cannot be read."""
    try:
        return shell_words(command)
    except ValueError:
        bare = HEREDOC.sub(lambda m: m[0][: m.start(4) - m.start(0)], command)
        if bare == command or RUNNERS & set(re.split(r"[\s/|;&()]+", bare)):
            raise
        return shell_words(bare)


def _judge_named(command: str, guard: Guard) -> None:
    # the shim's prefilter holds the same words and globs (run-6 #7)
    spelt = TARGET.search(command) or GLOB.search(command)
    if spelt or re.search(r"\{|\$'", command):
        try:
            _judge_shell(command, guard, guard.cwd)
            if BRACES.search(command):  # `{rm,-f,pre-push}` runs `rm -f pre-push`
                spread = _braces_out(command)
                if spread != command:
                    _judge_shell(spread, guard, guard.cwd)
            if "<<" in command:
                _judge_fed_programs(command, guard)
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
    _guard_of.cache_clear()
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
