"""PreToolUse push guard: refuse a `git push` to main, or a git hook skip (TD-206).

Core's plugin only, fed by `bin/cu-rules push-guard`; a refusal is exit 2, reason on
stderr. It refuses only what it recognises (US-427): what it cannot read, or fails on,
passes. When it cannot run at all it exits 1, and the launcher decides on the text.
A guard, not a guarantee (ADR-053 D14); it has no off-switch (AC3).
"""

from __future__ import annotations

import json
import os
import sys
import warnings
from pathlib import Path

# last: no file here shadows a standard module (TD-209)
sys.path.append(str(Path(__file__).resolve().parent))
import push_guard_git  # noqa: E402
from push_guard_call import judge_run  # noqa: E402
from push_guard_notes import branches  # noqa: E402
from push_guard_powershell import as_shell  # noqa: E402
from push_guard_skip import BYPASS  # noqa: E402
from push_guard_text import Refused  # noqa: E402
from shell_state import State  # noqa: E402
from shell_walker import walk  # noqa: E402

SHELL_TOOLS = {"Bash", "Monitor", "PowerShell"}  # host tools that run a command (S5)
RULE = (
    "Critical Safety Rule 2 and Rule 07 Control 4: never push directly to main or "
    "master. Push a feature branch by name (git push -u origin <branch>) and open a "
    "pull request."
)


def _judge_text(command: str, here: str) -> str | None:
    try:
        for run in walk(command, State(here, branches=branches)):
            try:
                judge_run(run)
            except Refused as refused:
                return str(refused)
            except Exception:  # noqa: S112 (D2: not read; the next one still counts)
                continue
    except Exception:  # D2: a text the reader fails on passes
        return None
    return None


def judge(raw: str) -> str | None:
    """The refusal reason for one hook input, or None to let the call run."""
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("tool_name") not in SHELL_TOOLS:
        return None
    command = (data.get("tool_input") or {}).get("command")
    if not isinstance(command, str):
        return None
    if data["tool_name"] == "PowerShell":
        command = as_shell(command)
    push_guard_git.forget()
    return _judge_text(command, data.get("cwd") or os.getcwd())


def main() -> int:
    warnings.simplefilter("ignore")  # `ast` warns on "\d" in a program it reads
    reason = judge(sys.stdin.read())
    if reason is None:
        return 0
    what = "a git hook bypass" if BYPASS in reason else "`git push`"
    print(f"cu push guard: refused {what}: {reason}. {RULE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
