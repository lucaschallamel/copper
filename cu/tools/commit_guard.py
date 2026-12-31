#!/usr/bin/env python3
"""The git commit-msg guard: refuse a message signed by an AI tool (US-433 AC6).

`guard_install.py` calls `install`, `uninstall` and `status` here after its own, with
the path where git looks for `commit-msg`. The hook is plain `sh` and `grep`, and holds
the patterns of `ai_signatures.py` as text, so that a commit needs no Python. It judges
the message only, and never rewrites it.

The last line of the hook is a checksum of the lines above. A hook from an older version
still matches its own checksum, so `install` replaces it; one that somebody edited does
not, and is left alone. Standard library only.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

import ai_signatures
import guard_install

NAME = "commit-msg"
MARKER = "# cu commit-msg guard (US-433)"
DELEGATE = "cu-commit-msg-guard"  # the file `_refuse` recommends beside the user's hook
SUM = "# sum "


def _signed(text: str) -> str:
    return f"{text}{SUM}{hashlib.sha256(text.encode('utf-8')).hexdigest()}\n"


_PATTERNS = " \\\n".join(f"  -e '{shape}'" for _, shape in ai_signatures.SHAPES)
HOOK = _signed(f"""#!/bin/sh
{MARKER}: refuse a commit message signed by an AI tool.
# Added by the cu guard command (/cu:guard on Claude Code, /cu-guard on OpenCode):
# `install`, removed by `uninstall`. Do not edit: `install` updates it.
LC_ALL=C
export LC_ALL
unchecked() {{
  echo "commit-msg: message NOT checked for AI signatures: $1 failed." >&2
  exit 0
}}
# A line that starts with git's comment mark is not part of the message. A mark with a
# letter, a digit or a space is not followed: it could hide a signature.
mark=$(git config --get-regexp '^core[.]comment(char|string)$' 2>/dev/null |
  sed -n '$s/^[^ ]* //p')
case $mark in
  '' | *[a-zA-Z0-9\\ ]*) mark='#' ;;
  *) mark=$(printf '%s' "$mark" | sed 's/[^^\\\\\\/]/[&]/g; s/[\\\\^\\/]/\\\\&/g') ;;
esac
# Nor is the diff that `git commit -v` shows below its scissors line. A mark may end
# with a space of its own.
text=$(sed -e '/^[^ ]*  *-\\{{24\\}} >8 -\\{{24\\}}$/,$d' -e "/^$mark/s/.*//" \\
  -e 'y/\t/ /' "$1") || unchecked sed
found=$(printf '%s\\n' "$text" | grep -inE \\
{_PATTERNS})
case $? in
  0) ;;
  1) exit 0 ;;
  *) unchecked grep ;;
esac
echo "commit-msg: this message is signed by an AI tool (cu commit-msg guard):" >&2
# without the control bytes, which could hide or forge what the terminal shows
printf '%s\\n' "$found" | tr -d '\\000-\\011\\013-\\037\\177' >&2
echo "commit-msg: remove each line above and commit again. Your text is in $1" >&2
exit 1
""")


def _ours(text: str | None) -> bool:
    """A hook that some version of `install` wrote, unchanged since."""
    body, mark, _ = (text or "").rpartition(SUM)
    return bool(mark) and MARKER in body and _signed(body) == text


def delegating_hook(path: Path) -> Path | None:
    """The user's own hook that names our script, saved beside it, also an edited copy
    (what the self guard protects)."""
    for place in guard_install.hook_places(path):
        lines = (guard_install._read(place) or "").split("\n")
        saved = guard_install._read(place.parent / DELEGATE) or ""
        if MARKER in saved and any(DELEGATE in ln.split("#", 1)[0] for ln in lines):
            return place
    return None


def _delegated(path: Path) -> bool:
    """It is there, runs, and our script is unchanged (as for `pre-push`). A text test
    cannot tell that the line is reached, so the answer says "if"."""
    hook = delegating_hook(path) if _runs(path) else None
    return bool(hook) and _ours(guard_install._read(hook.parent / DELEGATE))


def _runs(path: Path) -> bool:
    """Git skips a hook that is not executable, with no more than a hint."""
    return os.access(path, os.X_OK)


def _through_yours(path: Path) -> None:
    print("cu commit guard: installed through your own hook, as long as that hook runs")
    print(f"{DELEGATE} and stops when it fails (|| exit 1).")
    if guard_install._read(delegating_hook(path).parent / DELEGATE) != HOOK:
        print("That script is an older version: delete it; install then shows the new.")


def _refuse(reason: str, folder: str = ".husky") -> int:
    print(f"cu commit guard: not installed: {reason}. Nothing was changed.")
    print("To add it yourself: save the script below as its own file (for example")
    print(f"{folder}/{DELEGATE}) and make this a line of your {NAME} hook, which must")
    print("be executable:")
    print(f'    sh "{folder}/{DELEGATE}" "$1" || exit 1')
    print(HOOK)
    return 1


def install(path: Path) -> int:
    if _delegated(path):
        _through_yours(path)
        return 0
    managed = guard_install._managed()
    if managed:
        return _refuse(managed)
    text = guard_install._read(path)
    if text == HOOK and not path.is_symlink() and _runs(path):
        print("cu commit guard: already installed in this repository.")
        return 0
    if path.is_symlink() or (path.exists() and not _ours(text)):
        reason = f"a {NAME} hook already exists at {path}"
        return _refuse(reason, path.parent.as_posix())
    path.parent.mkdir(parents=True, exist_ok=True)
    # A new name each time: a file left by a run that was stopped blocks nothing.
    handle, fresh = tempfile.mkstemp(prefix=f"{NAME}.cu-", dir=path.parent)
    try:
        with open(handle, "w", encoding="utf-8", newline="\n") as f:  # LF
            f.write(HOOK)
        os.chmod(fresh, 0o755)
        os.replace(fresh, path)
    except BaseException:
        os.unlink(fresh)
        raise
    verb = "updated" if text else "installed"
    print(f"cu commit guard: {verb} at {path}: a commit message signed by an AI tool")
    print("is refused.")
    return 0


def uninstall(path: Path) -> int:
    if not (path.exists() or path.is_symlink()):
        print("cu commit guard: not installed; nothing to remove.")
        return 0
    if _ours(guard_install._read(path)) and not path.is_symlink():
        path.unlink()
        print(f"cu commit guard: removed {path}.")
        return 0
    print(f"cu commit guard: {path} left in place: it is not ours, or it was changed.")
    return 1


def status(path: Path) -> int:
    text = guard_install._read(path)
    if text and MARKER in text and not _runs(path):
        print(f"cu commit guard: NOT active: git skips {path}, which is not")
        repaired = _ours(text) and not guard_install._managed()
        print(f"executable; {'install repairs it' if repaired else 'use chmod +x'}.")
    elif text == HOOK:
        print(f"cu commit guard: installed at {path}.")
    elif _ours(text):
        print(f"cu commit guard: an older version is at {path}; install updates it.")
    elif _delegated(path):
        _through_yours(path)
    elif text and MARKER in text:
        print(f"cu commit guard: installed at {path}, changed since install.")
    elif path.exists() or guard_install._managed():
        print("cu commit guard: not installed: another hook or a hook manager is here.")
    else:
        print("cu commit guard: not installed. Run /cu:guard install to add it.")
    return 0
