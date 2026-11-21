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
    at = [i for i, w in enumerate(lowered) if Path(w).name == "git"]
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
    if (
        keyed
        and any(HOOK_KEY.search(w) for w in words)
        and not CONFIG_READS & set(words)
    ):
        raise Refused("it changes git config that moves or hides the cu pre-push guard")
