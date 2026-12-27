"""The rules behind the cu self guard (TD-208): what a settings file and a git config
may not become. Pure functions, no state; `self_guard_shell.py` holds the shell words,
`self_guard.py` the state (what this repository has) and the hook entry point.
Standard library only.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from push_guard import (  # noqa: E402  (TD-237 S5: one shell reading)
    EXPANSION,
    shell_words,
    spells_git,
)
from self_guard_shell import CU_KEY  # noqa: E402  (a sibling in tools/)

SHELL_TOOLS = {"Bash", "Monitor", "PowerShell"}
FILE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
# the words a call must hold to be judged; the shim prefilters `tool_input` on the same
TARGET = re.compile(
    r"plugin|settings|hook|husky|pre-push|guard_install|config|\.git\b|\.claude"
    r"|git\s+clean",  # husky's runner is an ignored folder (run-6)
    re.I,
)
SETTINGS_NAMES = ("settings.json", "settings.local.json")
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
# git config keys that move or disarm the hooks (run-5 lead 3, 5)
HOOK_KEY = re.compile(
    r"core\.(hookspath|repositoryformatversion)|(^|=)(include(if)?|extensions)\.", re.I
)
SECTIONS = ("core", "include", "extensions")  # `--remove-section core`, ...
CONFIG_READS = {"--get", "--get-all", "--get-regexp", "--list", "-l"}
UNINSTALL = re.compile(r"guard_install(\.py)?\b.*\buninstall\b", re.DOTALL)
# Claude Code drops a settings file with a wrong type at a known key, and every
# plugin it enables with it (measured on 2.1.325, S4 re #12); an unknown key is kept.
TYPES = {
    "permissions": "dict", "env": "dict", "hooks": "dict", "enabledPlugins": "dict",
    "statusLine": "dict", "extraKnownMarketplaces": "dict", "model": "str",
    "apiKeyHelper": "str", "outputStyle": "str", "forceLoginMethod": "str",
    "includeCoAuthoredBy": "bool", "disableAllHooks": "bool",
    "enableAllProjectMcpServers": "bool", "cleanupPeriodDays": "num",
    "enabledMcpjsonServers": "list", "disabledMcpjsonServers": "list",
    "permissions.allow": "list", "permissions.deny": "list", "permissions.ask": "list",
    "permissions.additionalDirectories": "list", "permissions.defaultMode": "str",
}  # fmt: skip
# what a hook process may inherit and act on (run-5 deferred unit, run-6 #9)
HOOK_ENV = re.compile(
    r"(PATH|HOME|SHELL|ENV|BASH_ENV|ZDOTDIR|TMPDIR|NODE_OPTIONS)$|LD_|DYLD_|GIT_|PYTHON"
    r"|CLAUDE_|XDG_"
)
RULE = (
    "Rule 07 Control 1: the agent never switches off its own guards. If you want "
    "this, run it yourself, in your own terminal"
)


class Refused(Exception):
    """The reason this call is refused."""


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def load_json(text: str | None) -> dict:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _reject(constant: str) -> None:
    raise ValueError(constant)  # NaN and Infinity: JSON.parse refuses them (S4 #11)


# --- files ------------------------------------------------------------------------


def edit_result(tool: str, data: dict, before: str | None) -> str | None:
    """The file after the call, or None when it cannot be computed."""
    if tool == "Write":
        return data.get("content")
    text = before or ""
    edits = data.get("edits") if tool == "MultiEdit" else [data]
    for edit in edits or []:
        old, new = edit.get("old_string"), edit.get("new_string")
        if not isinstance(old, str) or not isinstance(new, str) or old not in text:
            return None
        count = -1 if edit.get("replace_all") else 1
        text = text.replace(old, new, count)
    return text


def judge_settings(
    path: Path, after: str, before: str | None, markets: frozenset = frozenset()
) -> None:
    try:
        now = json.loads(after, parse_constant=_reject)
        if not isinstance(now, dict):
            raise ValueError
    except ValueError:
        raise Refused(
            f"the guard cannot read {path.name} after this change (Claude Code ignores "
            "a settings file that is not plain JSON, and the cu plugin with it)"
        ) from None
    was = load_json(before)
    wrong = _wrong_type(now, was)
    if wrong:
        raise Refused(
            f"this change gives {path.name} a wrong type at {wrong} (Claude Code "
            "ignores such a settings file, and the cu plugin with it)"
        )
    if now.get("disableAllHooks") and not was.get("disableAllHooks"):
        raise Refused(f"this change to {path.name} switches off every hook")
    old, new = was.get("enabledPlugins"), now.get("enabledPlugins")
    old, new = (v if isinstance(v, dict) else {} for v in (old, new))
    for key in {k for k in (*old, *new) if CU_KEY.match(k)}:
        changed = new.get(key, KeyError) != old.get(key, KeyError)
        if changed and new.get(key) is not True:  # only `true` keeps cu on (S4 #13)
            raise Refused(f"this change to {path.name} turns the cu plugin off")
    env_was, env_now = (
        v.get("env") if isinstance(v.get("env"), dict) else {} for v in (was, now)
    )
    for key in set(env_was) | set(env_now):  # run-5 deferred: what the hooks inherit
        if HOOK_ENV.match(key) and env_was.get(key) != env_now.get(key):
            raise Refused(f"this change to {path.name} steers what hooks inherit")
    known = markets | {k.partition("@")[2] for k in (*old, *new) if CU_KEY.match(k)}
    was_m, now_m = (v.get("extraKnownMarketplaces") or {} for v in (was, now))
    for name in known - {""}:  # S5 #5: cu stays enabled, but from elsewhere
        if was_m.get(name) != now_m.get(name):
            raise Refused(f"this change to {path.name} moves cu's marketplace")


def _kind(value: object) -> str:
    if isinstance(value, bool):  # before int: bool is an int in Python
        return "bool"
    if isinstance(value, (int, float)):
        return "num"
    return {dict: "dict", list: "list", str: "str"}.get(type(value), "null")


def _wrong_type(now: dict, was: dict, where: str = "") -> str | None:
    """The first key path whose type is wrong: a known key, a plugin switch that is
    not a boolean, or a key whose type the change altered."""
    for key, value in now.items():
        path = f"{where}{key}"
        want = TYPES.get(path)
        if where == "enabledPlugins.":
            want = "bool"
        old = was.get(key, KeyError) if isinstance(was, dict) else KeyError
        if (want and _kind(value) != want) or (
            old is not KeyError and _kind(old) != _kind(value)
        ):
            return path
        if isinstance(value, dict):
            deeper = _wrong_type(
                value, old if isinstance(old, dict) else {}, path + "."
            )
            if deeper:
                return deeper
    return None


def config_lines(text: str | None) -> list[tuple[str, str, str]]:
    """What a git config says that can move or disarm the hooks, by section (run-5
    lead 3), including a key on the header line itself: `[core] hooksPath = x`."""
    section, found = "", []
    header = re.compile(r'\s*\[\s*([^\]\s"]+)(?:\s+"([^"]*)")?\s*\](.*)')
    for line in (text or "").splitlines():
        head = header.match(line)
        if head:
            section = f"{head[1].lower()} {head[2] or ''}".strip()
            line = head[3]  # run-6 #8: git reads a key after the header
        key, _, value = line.strip().partition("=")
        key = key.strip().lower()
        if not key:
            continue
        if section == "core" and key in ("hookspath", "repositoryformatversion"):
            found.append((section, key, value.strip()))
        elif section.startswith(("include", "extensions")):
            found.append((section, key, value.strip()))
    return sorted(found)


def claude_settings(path: Path) -> bool:
    """A Claude settings file wherever it lies (S4 re2 #2: a non-git project's
    subfolder, a nested repository)."""
    names = {n.casefold() for n in SETTINGS_NAMES}  # run-5 lead 8: .CLAUDE on macOS
    return path.name.casefold() in names and path.parent.name.casefold() == ".claude"


def git_config_writes(words: list[str], runner: bool) -> None:
    """`git config` (or `git -c`) that moves, removes or edits the hooks' config."""
    lowered = [w.lower() for w in words]
    at = [i for i, w in enumerate(lowered) if spells_git(w)]
    if not at:  # git anywhere, behind any prefix (S7 delta #2, #3: `doas`, `sudo -u`)
        return  # run-6 #4: a reader naming core.hooksPath is not a write
    lowered = lowered[at[0] :]
    keyed = "config" in lowered or "-c" in lowered  # run-7 #7: `git log -S` reads
    keyed |= any(
        w.startswith(("--config-env", "git_config"))
        for w in [*lowered, *[x.lower() for x in words[: at[0]]]]
    )  # S7 delta #9: config set through variables
    if "config" in lowered and "xargs" in [w.lower() for w in words]:
        raise Refused("it sets git config from words the guard cannot see")
    moves = {"--remove-section", "--rename-section", "remove-section", "rename-section"}
    if moves & set(lowered) and any(w.startswith(SECTIONS) for w in lowered):
        raise Refused(
            "it removes or renames git config that holds the cu pre-push guard"
        )
    if "config" in lowered and ({"-e", "--edit", "edit"} & set(lowered)):  # run-6 #3
        raise Refused("it edits git config in an editor the guard cannot see")
    if (
        runner
        and "clean" in lowered
        and any(
            w.startswith("-") and not w.startswith("--") and "x" in w.lower()
            for w in words
        )
    ):  # the husky runner is an ignored folder
        raise Refused(
            "it deletes ignored files, the husky runner that runs the cu guard"
        )
    reads = "config" in lowered and CONFIG_READS & set(words)  # `--namespace -l -c ..`
    if keyed and any(HOOK_KEY.search(w) for w in words) and not reads:
        raise Refused("it changes git config that moves or hides the cu pre-push guard")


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
