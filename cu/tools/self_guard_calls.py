"""The self guard's reading of a shell tool's call, PowerShell too, before its words."""

from __future__ import annotations

import re

from push_guard import EXPANSION
from push_guard_text import shell_words
from self_guard_rules import Refused

# the words a call must hold to be judged; the shim prefilters `tool_input` on the same
TARGET = re.compile(
    r"plugin|settings|hook|husky|pre-push|guard_install|config|\.git\b|\.claude"
    r"|git\s+clean",  # husky's runner is an ignored folder (run-6)
    re.I,
)
# TD-237 D11, the PowerShell tool: the bash reading cannot see its writers
# (`Remove-Item`, `Set-Content`, `ri`, `sc`, `ni`), so a call naming a target passes
# only when every command in it is one of these readers and nothing is redirected
PS_READERS = {"get-content", "gc", "cat", "type", "select-string", "sls"}
PS_READERS |= {"get-childitem", "gci", "ls", "dir", "test-path"}
PS_SPLIT = re.compile(r"[;|&\n(){}]")
# S4 #1: text PowerShell assembles into a name or a path the reading cannot see
# (`ri ('.g'+'it/ho'+'oks/pre-'+'push')`); the push guard holds the same pattern
PS_ASSEMBLED = re.compile(
    r"""['"]\s*\+|\+\s*['"]|-join\b|\[char\]|::(?:create|concat|new)\b"""
    r"""|['"]\s*-(?:f|replace)\s|(?:^|[\s;|(])[&.]\s*[($]"""
    r"""|\$[\w:]+\$|\w\$\(|\$\(\s*['"]""",  # "$a$b", com$(...), $("mit") (S4 r2 F4)
    re.IGNORECASE,
)
PS_TARGET = re.compile(  # D11's targets, not TARGET's every word (`config`, `plugin`)
    r"plugins/cache|settings(\.local)?\.json|\.git\b|hookspath|\.husky|pre-push"
    r"|guard_install|\.claude/",
    re.I,
)


def judge_powershell(command: str) -> None:
    """Refuse a PowerShell call naming a guard target unless it only reads (D11)."""
    if ">" in command:  # a redirect writes, `Out-File` is not a reader either
        raise Refused("it writes with PowerShell, which the guard cannot read")
    for segment in PS_SPLIT.split(command):
        words = segment.split()
        if words and words[0].lower() not in PS_READERS:
            raise Refused(f"it runs `{words[0]}` with PowerShell on a guarded path")


def read_powershell(command: str) -> str | None:
    """PowerShell text with `/` paths and its backtick escapes dropped; None when it
    names a D11 target and only reads (judged here), refused when it may write."""
    command = command.replace("\\", "/")  # S5 #4: Windows paths
    command = re.sub(r"`(.)", r"\1", command, flags=re.DOTALL)  # ``.g`it`` (D11)
    if PS_ASSEMBLED.search(command):
        raise Refused("it builds a name or path with PowerShell, which it cannot read")
    if not PS_TARGET.search(command):
        return command
    judge_powershell(command)
    return None


SHELL_MAX = 100_000  # characters: about 3 s to read since TD-237 S5 (lexed once)
LONG_TARGET = re.compile(  # PS_TARGET, plus the TARGET words a bash write may use
    PS_TARGET.pattern + r"|\.claude\b|git\s+(?:clean|config)|\bhooks\b", re.I
)
READ = re.compile(r"[*?\[{]")  # the bash judge also reads a glob or brace (S5)


def read_call(tool: str, command: str) -> str | None:
    """The command to judge; a call too long to read in time is refused unread."""
    # shortcut: refuses a call over 100 KB the guard would read; stream to lift it
    read = TARGET.search(command) or LONG_TARGET.search(command) or READ.search(command)
    if len(command) > SHELL_MAX and read:
        raise Refused("it is too long for the guard to read in time; split it up")
    if tool == "PowerShell":
        return read_powershell(command)
    try:  # `rm $'\x2e\x67...'` spells the hook in ANSI-C (TD-237 S5 delta #1)
        text = shell_words(command, braces=False)
    except ValueError:
        raise Refused("the shell reads it in a way the guard cannot") from None
    joined = TARGET.findall(EXPANSION.sub("", text))  # `.gi$()t` runs as .git (run-22)
    if len(joined) > len(TARGET.findall(text)):
        raise Refused("an expansion the shell empties joins a name it guards")
    return text
