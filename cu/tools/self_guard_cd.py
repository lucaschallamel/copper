"""Where the self guard's commands run: each `cd` followed, in three readings."""

from __future__ import annotations

import os
import re
from pathlib import Path

from self_guard_paths import GLOB
from self_guard_shell import ASSIGNMENT, UNKNOWN, End, _command, expanded

VARIABLE = re.compile(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})")
KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "}"}
OPENS = {"if", "while", "until", "for", "case", "select", "function", "{"}
CLOSES = {"fi", "done", "esac", "}"}
KEYWORDS |= {"done", "fi", "esac"}
MOVES = {"cd", "pushd"}  # `walk` follows them: later words resolve from there


def _run(words: list[str]) -> list[str]:
    """The command of a segment, past `do`, `then`, `{` and the like."""
    while words and (words[0] in KEYWORDS or words[0] in ("builtin", "command")):
        words = words[1:]
    return _command(words)


def walk(
    segments: list[list[str]],
    cwd: str,
    transient: list[bool] | None = None,
    bare: bool = False,
):
    """Each command with the folder it runs in: a `cd` or `pushd` earlier in the
    same command moves it (S4 re2 #1); a folder the guard cannot know is None: a
    name the shell fills in, `cd -`, `popd`, a folder that does not exist, or a `cd`
    that may not last (`transient`, from `lex`: run-6 #15, S7 delta #5). `bare`: only a
    `cd` that starts its segment moves it; `if ! cd x; then rm ..` runs where it
    started (BUG-428 S5)."""
    here: str | None = cwd
    for i, words in enumerate(segments):
        yield words, here
        rest = words if bare else _run(words)  # `do cd "$d"` too (BUG-428 S4)
        head = rest[0] if rest else ""
        if head in MOVES:
            target = _target(rest)
            known = here is not None and not UNKNOWN.search(target) and target != "-"
            moved = Path(here or ".", os.path.expanduser(target)).resolve()
            lasts = not (transient and i < len(transient) and transient[i])
            here = str(moved) if known and moved.is_dir() and lasts else None
        elif head == "popd":
            here = None
        elif head == "eval" and re.search(r"\b(cd|pushd|popd)\b", " ".join(rest)):
            here = None  # `eval "cd x"` moves this shell


def _target(rest: list[str]) -> str:
    """The folder word of a `cd`: `-` is the folder before, not an option."""
    args = [w for w in rest[1:] if w == "-" or not w.startswith("-")]
    return args[0] if args else "~"


def _filled(text: str, here: str, given: dict[str, str]) -> str:
    """Variables filled in: the call's own, `$PWD`, `$HOME` and where the settings live,
    nothing else from outside the call."""
    config = os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"
    known = {"HOME": "~", "CLAUDE_CONFIG_DIR": config, **given, "PWD": here}
    return VARIABLE.sub(lambda m: known.get(m[1] or m[2], m[0]), text)


def _spelt_out(target: str, here: str, given: dict[str, str]) -> str:
    """Variables filled in and the first of each `{a,b}`: macOS's bash 3.2 follows the
    first folder a `cd` is given."""
    target = _filled(target, here, given)
    for _ in range(4):
        target = re.sub(r"\{([^{},]*),[^{}]*\}", r"\1", target)
    return os.path.expanduser(target)


def _goes_to(typed: str, here: str, given: dict[str, str]) -> str | None:
    """The one folder a `cd` with this target leads to now, else None."""
    target = _spelt_out(typed, here, given)
    if not GLOB.search(target):
        moved = Path(here, target)
        return str(moved.resolve()) if moved.is_dir() else None
    if len(GLOB.findall(target)) > 8 or typed.count("/") > 8:
        return None  # shortcut: a deep pattern would search the disk; not followed
    folders = expanded(os.path.join(target.rstrip("/"), ""), here, 2)
    return str(Path(folders.pop()).resolve()) if len(folders) == 1 else None


def reached(segments: list[list[str]], cwd: str, ends: list[End]) -> list:
    """Each command with the folder it runs in when every `cd` works, read as a shell
    does: a `cd` in parentheses lasts until they close, one before `|` or `&` moves
    nothing after it, one before `||` lasts. `walk` gives None there. Judged as well as
    `walk`, never instead (BUG-424 D7)."""
    out, stack, given, before = [], [cwd], {}, cwd
    for words, end in zip(segments, ends):
        del stack[end.least + 1 :]
        stack += [stack[-1]] * (end.depth + 1 - len(stack))
        here = stack[-1]
        out.append((words, here))
        for name, _, value in (w.partition("=") for w in words if ASSIGNMENT.match(w)):
            given[name] = _filled(value, here, given)
        rest = _run(words)
        if rest[:1] == ["popd"]:
            stack[-1] = cwd
        elif rest and rest[0] in MOVES and end.token not in ("|", "|&", "&"):
            typed = _target(rest)
            to = before if typed == "-" else _goes_to(typed, here, given)
            stack[-1], before = to or here, here
    return out


def _blocks(words: list[str]) -> tuple[int, int, list[str]]:
    """How many blocks (`if`, `for`, `{` ..) a segment closes and opens at its start,
    and the command after them."""
    closed = opened = 0
    rest = words
    while rest and rest[0] in KEYWORDS | OPENS | CLOSES:
        closed += rest[0] in CLOSES
        opened += rest[0] in OPENS
        if rest[0] in ("for", "case", "select", "function"):
            return closed, opened, []
        rest = rest[1:]
    return closed, opened, rest


def unmoved(segments: list[list[str]], cwd: str, ends: list[End]) -> list:
    """`reached`, but a `cd` after `&&` or `||`, or in a block, did not run: what comes
    after its `&&` chain, its branch or its block is in the folder before it
    (`test -d x && cd docs; rm ..`, `if ..; then cd docs; fi; rm ..`, BUG-428 G8)."""
    out, stay, back, depth, before = [], None, None, 0, ""
    held: list[str] = []  # the folder each open block began in
    for (words, at), end in zip(reached(segments, cwd, ends), ends):
        closed, opened, rest = _blocks(words)
        if stay is not None and end.least < depth:
            stay = None  # the parentheses it was in are closed
        if back is not None and "&&" not in before:
            stay, back, depth = back, None, end.depth
        here = stay or at
        branch = words[0] in ("else", "elif") or ";;" in before
        start = held[-1] if branch and held else here
        for _ in range(min(closed, len(held))):
            start = held.pop()
        if start != here:
            here = stay = start
            depth = end.depth
        held += [here] * opened
        out.append((words, here))
        rest = _command(rest)
        if rest and rest[0] in MOVES:
            if back is None and ("&&" in before or "||" in before):
                back = here
            if stay is not None:
                stay = _goes_to(_target(rest), stay, {}) or stay
        before = end.token
    return out
