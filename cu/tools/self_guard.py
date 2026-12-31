"""PreToolUse self guard: the agent cannot switch off its own guards (TD-208).

Core's plugin only, fed by `bin/cu-rules self-guard`; a refusal is exit 2, reason on
stderr. It refuses disabling or uninstalling the `cu` plugin, a settings change that
turns `cu` or every hook off, and removing or redirecting the cu `pre-push` and
`commit-msg` hooks.
On a command it refuses only what it recognises (US-428): what it cannot read, or fails
on, passes. When it cannot run at all, it refuses a call that names a guarded file.
A guard, not a guarantee (ADR-059), without an off-switch: the user runs these commands
themselves.
"""

from __future__ import annotations

import json
import os
import re
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from push_guard_powershell import as_shell  # noqa: E402
from self_guard_judge import forget, judge_run  # noqa: E402
from self_guard_names import _judge_file  # noqa: E402
from self_guard_paths import EXTENDED  # noqa: E402
from self_guard_prints import printer  # noqa: E402
from self_guard_rules import (  # noqa: E402
    FILE_TOOLS,
    RULE,
    SHELL_TOOLS,
    TARGET,
    Refused,
)
from self_guard_state import Guard  # noqa: E402
from shell_state import State  # noqa: E402
from shell_walker import walk  # noqa: E402

ENV = re.compile(r"\$env:(\w+)", re.IGNORECASE)  # PowerShell: `$env:HOME`


def _quoted(glob: re.Match) -> str:
    return re.sub(r"([(|)])", r"\\\1", glob[0])


def _judge_command(command: str, guard: Guard) -> None:
    """D7: a text that the reader fails on passes, and so does one program that the
    judge fails on; the next one still counts."""
    try:
        config = os.environ.get("CLAUDE_CONFIG_DIR")
        known = {"CLAUDE_CONFIG_DIR": [config]} if config else {}
        if "extglob" in command:  # `!(*.sample)` is a part of a word then
            command = EXTENDED.sub(_quoted, command)
        for run in walk(command, State(guard.cwd, known, prints=printer(guard))):
            try:
                judge_run(run, guard)
            except Refused:
                raise
            except Exception:  # noqa: S112
                continue
    except Refused:
        raise
    except Exception:
        return


def _judge_call(tool: str, given: dict, guard: Guard) -> None:
    if tool not in SHELL_TOOLS:
        _judge_file(tool, given, guard)
        return
    command = given.get("command")
    if isinstance(command, str):
        if tool == "PowerShell":
            command = ENV.sub(r"${\1}", as_shell(command))
        _judge_command(command, guard)
    elif TARGET.search(json.dumps(given)):
        raise Refused("the guard cannot tell which command this call runs")


def judge(raw: str) -> str | None:
    """The refusal message for one hook input, or None to let the call run. Every
    refusal names the call, so the user can run it themselves (AC3, S7)."""
    given: dict = {}
    forget()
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
    except Exception:  # the guard cannot run: no target is waved through (D7)
        probe = json.dumps(given) if given else raw  # never transcript_path
        if TARGET.search(probe):
            return f"the guard could not check this call{_named(given)}. {RULE}"
        return None


def _named(given: dict) -> str:
    call = given.get("command") or given.get("file_path") or given.get("notebook_path")
    return f" (the call: {str(call)[:200]})" if call else ""


def main() -> int:
    warnings.simplefilter("ignore")  # `ast` warns on "\d" in a program it reads
    reason = judge(sys.stdin.read())
    if reason is None:
        return 0
    print(f"cu self guard: refused: {reason}.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
