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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from push_guard_text import HEREDOC, shell_words  # noqa: E402
from self_guard_calls import TARGET, read_call  # noqa: E402
from self_guard_cd import reached  # noqa: E402
from self_guard_judge import RUNNERS, _guard_of, _judge_shell, _owners  # noqa: E402
from self_guard_names import _holds_settings, _judge_file  # noqa: E402
from self_guard_paths import BRACES, GLOB, same  # noqa: E402
from self_guard_rules import (  # noqa: E402
    FILE_TOOLS,
    RULE,
    SETTINGS_NAMES,
    SHELL_TOOLS,
    Refused,
)
from self_guard_shell import inline_program, lex  # noqa: E402
from self_guard_state import Guard  # noqa: E402
from self_guard_text import in_words, past_comments, readable  # noqa: E402
from self_guard_walk import judge_walk  # noqa: E402

PS_COMMENT = re.compile(
    r"('[^']*'|\"[^\"]*\")|<#.*?#>|(?<!\S)#[^\n]*", re.DOTALL
)  # a quoted text is kept whole: its `#` is no comment
FED = "cu_fed_body_"  # stands for a heredoc body


def _judge_call(tool: str, given: dict, guard: Guard) -> None:
    if tool not in SHELL_TOOLS:
        _judge_file(tool, given, guard)
        return
    command = given.get("command")
    if tool == "PowerShell" and isinstance(command, str):
        joined = re.sub(r"`\r?\n", " ", command)  # a line that goes on (BUG-428 G5)
        if joined != command:
            _judge_call(tool, {"command": joined}, guard)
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
    judge_walk(given["command"], guard)


def _judge_fed_programs(command: str, guard: Guard) -> None:
    """`cd .claude && python3 - <<E`: the body is read as a `-c` text is, and only in a
    folder that holds guarded files: elsewhere a script may name them (BUG-424 S5).
    A marker stands for the body, which is no shell text."""
    bodies: list[str] = []

    def marked(m: re.Match) -> str:  # beside its command, and past a pipe
        bodies.append(m[5].lower())
        opening = m[0][: m.start(5) - m.start(0)].rstrip("\n")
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


def _braces_out(command: str) -> str:
    """Braces expanded. Those of a heredoc body are left out when they cannot be read:
    a shell expands them only in a body it is fed. ValueError: they cannot be read."""
    try:
        return shell_words(command)
    except ValueError:
        bare = HEREDOC.sub(lambda m: m[0][: m.start(5) - m.start(0)], command)
        if bare == command or RUNNERS & set(re.split(r"[\s/|;&()]+", bare)):
            raise
        return shell_words(bare)


def _judge_named(command: str, guard: Guard) -> None:
    # the shim's prefilter holds the same words and globs (run-6 #7)
    spelt = TARGET.search(command) or GLOB.search(command)
    if spelt or re.search(r"\{|\$'", command):
        try:
            _judge_shell(command, guard, guard.cwd)
            whole = in_words(command)
            if whole != command:
                _judge_shell(whole, guard, guard.cwd)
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
