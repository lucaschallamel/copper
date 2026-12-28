"""PreToolUse push guard: refuse a Bash `git push` to main or master (TD-206).

Core's plugin only, fed by `bin/cu-rules push-guard`; a refusal is exit 2, reason on
stderr. Command text only: a guard, not a guarantee (ADR-053 D14). It refuses what it
cannot resolve (D2), decides an error on the text (D5) and has no off-switch (AC3).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# last: no file here shadows a standard module (TD-209)
sys.path.append(str(Path(__file__).resolve().parent))
from push_guard_alias import _alias_spots, _alias_table, _pushing  # noqa: E402
from push_guard_command import judge_command  # noqa: E402
from push_guard_git import UNRESOLVED  # noqa: E402
from push_guard_skip import SKIP_HINT, SKIPPER_WORD, SKIPS_HOOKS  # noqa: E402
from push_guard_text import MAY_PUSH, QUOTE_CHARS, Refused  # noqa: E402
from push_guard_words import GLOB_CHARS, _is_git  # noqa: E402

SHELL_TOOLS = {"Bash", "Monitor", "PowerShell"}  # host tools that run a command (S5)
PUSHY = re.compile(r"(?i:git)|push|send-pack")  # a command without any is never judged
# TD-237: a hook skip with git out of sight (`$x commit -n`), and git spelt in quotes
SKIP_PUSHY = re.compile(r"no-v|commit")
# TD-237 D10, the PowerShell tool: what calls a program, and arguments it builds
PS_BUILT = re.compile(r"[+(]|\$")
# S4 #1: text PowerShell builds into a command, a name or a path, whoever runs it
PS_ASSEMBLED = re.compile(
    r"""['"]\s*\+|\+\s*['"]|-join\b|\[char\]|::(?:create|concat|new)\b"""
    r"""|['"]\s*-(?:f|replace)\s|(?:^|[\s;|(])[&.]\s*[($]"""
    r"""|\$[\w:]+\$|\w\$\(|\$\(\s*['"]""",  # "$a$b", com$(...), $("mit") (S4 r2 F4)
    re.IGNORECASE,
)
BRACE_WORD = re.compile(r"\{[^\s{}]*(?:,|\.\.)[^\s{}]*\}")  # `{gi,}t`, `{g..g}it`
NUL_HELD = "it holds a NUL, where a shell may end the command (S7)"
RULE = (
    "Critical Safety Rule 2 and Rule 07 Control 4: never push directly to main or "
    "master. Push a feature branch by name (git push -u origin <branch>) and open a "
    "pull request."
)
# an expansion the shell may empty: `g$()it`, `pu$@sh`, `commi${x}t` (TD-237 S5 run-22)
EXPANSION = re.compile(r"\$(?:\([^()]*\)|\{[^}]*\}|[@*#?$!0-9-]|\w+)")


def _judge_indirect(command: str, cwd: str | None) -> None:
    """An alias reached through text git reads later (`xargs git`, `bash -c`, `<(`):
    judge the command again with each pushing alias name written as `git push`, so
    every text check that refuses a hidden push refuses it too."""
    names = [n for n in _pushing(cwd) if _alias_spots(command, n)]
    if not names:
        return
    text = command  # each name becomes `git push`: no quotes, so any quoting holds
    for name in names:
        for m in reversed(_alias_spots(text, name)):
            text = text[: m.start()] + "git push" + text[m.end() :]
    try:
        judge_command(text, cwd)
    except Refused:
        raise
    except Exception:  # D5: a rewrite it cannot read is no pass
        raise Refused(f"{UNRESOLVED} (an alias call it cannot read)") from None


def _powershell(command: str) -> str:
    """PowerShell text with its backtick escapes dropped (``g`it`` is git), refused
    when it builds text into a call, or may skip a hook in a form the bash reading
    cannot follow, whoever the caller is (D10, S4 #1: no list of callers)."""
    plain = re.sub(r"`(.)", r"\1", command, flags=re.DOTALL)
    if PS_ASSEMBLED.search(plain):
        raise Refused(f"{SKIPS_HOOKS} (PowerShell text that builds a call)")
    built = SKIP_HINT.search(plain) or PS_BUILT.search(plain)
    if SKIPPER_WORD.search(plain) and built:
        raise Refused(f"{SKIPS_HOOKS} (a PowerShell call it cannot read may hide one)")
    return plain


def _judge_whole(command: str, cwd: str | None) -> None:
    if "\0" in command and _judged(command.replace("\0", "")):
        raise Refused(NUL_HELD)
    if _judged(command):
        judge_command(command, cwd)
        _judge_indirect(command, cwd)


def judge(raw: str) -> str | None:
    """The refusal reason for one hook input, or None to let the call run."""
    command = None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("tool_name") not in SHELL_TOOLS:
            return None
        command = (data.get("tool_input") or {}).get("command")
        if not isinstance(command, str):
            return None
        texts = [command]
        if data.get("tool_name") == "PowerShell":
            # a backtick at a line end joins it to the next one (BUG-428 G5)
            joined = re.sub(r"`\r?\n", " ", command)
            texts = [_powershell(t) for t in dict.fromkeys((command, joined))]
        _alias_table.cache_clear()  # config may change between calls
        for text in texts:
            command = text
            _judge_whole(command, data.get("cwd") or None)
        return None
    except Refused as refused:
        return str(refused)
    except re.error:  # `[e-d]` on Python 3.9: it may name any program (BUG-423)
        return "the guard could not check this command"
    except Exception:  # D5 (a): never let a broken guard wave a push through
        # the command alone once read: a folder named git/push-x must not refuse `ls`
        text = command if isinstance(command, str) else raw
        # TD-209 S4: an alias names no push, so any text naming git counts; TD-237 S5:
        # so does any text the pre-gate sent here (`x=g; ${x}it commit -n # don't`)
        words = re.split(r"[\s;|&()<>]+", QUOTE_CHARS.sub("", text))  # a glob only
        try:
            named = any(map(_is_git, words))  # if git: S5
        except re.error:  # as above
            named = True
        judged = named or _judged(text, globs=False)
        return "the guard could not check this command" if judged else None


def _judged(text: str, globs: bool = True) -> bool:
    """The pre-gate: text that may name git, a push or a hook skip once the shell has
    read it: quotes gone (`g''it`), a glob (`g?t`), ANSI-C (`$'\\x67it'`) or braces
    (`{gi,}t`) (TD-237 S5)."""
    bare = QUOTE_CHARS.sub("", text)
    spliced = EXPANSION.sub("", bare)  # `g$()it pu$()sh` runs as git push (run-22)
    return bool(
        PUSHY.search(spliced)
        or SKIP_PUSHY.search(spliced)
        or PUSHY.search(bare)
        or SKIP_PUSHY.search(bare)
        or MAY_PUSH.search(spliced)
        or (globs and GLOB_CHARS.search(bare))
        or MAY_PUSH.search(text)
        or "$'" in text
        or BRACE_WORD.search(bare)
    )


def main() -> int:
    reason = judge(sys.stdin.read())
    if reason is None:
        return 0
    bypass = reason.startswith(SKIPS_HOOKS)
    what = "a git hook bypass" if bypass else "`git push`"  # S4 #9
    what = "a command it cannot read" if reason == NUL_HELD else what
    print(f"cu push guard: refused {what}: {reason}. {RULE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
