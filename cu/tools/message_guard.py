#!/usr/bin/env python3
"""PreToolUse guard: no `gh` or `glab` text signed by an AI tool (US-433 AC7).

Core's plugin only, fed by `bin/cu-rules message-guard`; a refusal is exit 2, with each
line on stderr. It judges the title, body, comment or notes that a call gives, inline,
in a file, or on standard input. What it cannot read passes (D7): a variable set
elsewhere, an editor, a text a program builds. It is a tripwire, not a guarantee.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path

# last: no file here shadows a standard module (TD-209)
sys.path.append(str(Path(__file__).resolve().parent))
import ai_signatures  # noqa: E402
from push_guard_powershell import as_shell  # noqa: E402
from shell_starts import Run  # noqa: E402
from shell_state import Added, State  # noqa: E402
from shell_walker import walk  # noqa: E402
from shell_wrappers import name_of  # noqa: E402

SHELL_TOOLS = {"Bash", "Monitor", "PowerShell"}  # host tools that run a command
# The launcher's quick check (deploy/plugin/rules_command.py) names the same words.
WRITERS = {"pr", "mr", "issue", "release", "api", "project", "incident", "discussion"}
# One table for both programs. A letter that means something else to one of them is
# harmless: its value is then no signature.
TEXTS = {
    "--body": "b",
    "--title": "t",
    "--subject": "",
    "--comment": "c",
    "--notes": "nN",
    "--description": "d",
    "--message": "m",
    "--squash-message": "",
}
FILES = {"--body-file": "F", "--notes-file": "F"}
FIELDS = {"--field": "F", "--raw-field": "f"}  # `gh api -f body=...`, `-F body=@file`
INPUT = {"--input": ""}
METHOD = {"--method": "X"}
# Not `$(< file)`: `walk` drops its name. The name ends at the first `)`, so a file such
# as `notes (1).md` is not read.
CAT = re.compile(r"\$\(cat (?:-- )?([^;$)]+)\)")
# A text of GraphQL, `"""..."""` or `"..."`. One that nothing closes ends with the
# query, so that each character is read once. A quote in a `#` comment opens none.
QUOTED = re.compile(r'#[^\n]*|"""(.*?)(?:"""|\Z)|"((?:[^"\\]|\\.)*)"?', re.DOTALL)
# Half a character, as `\ud800` in a JSON text gives. An unreadable byte of a file is
# held as U+DC80 to U+DCFF, and stays.
HALF = re.compile("[\ud800-\udc7f\udd00-\udfff]")
FILE_LIMIT = 1 << 20  # bytes read of one body file


def _values(words: list[str], options: dict[str, str]) -> Iterator[str]:
    """The value of each option: `--body X`, `--body=X`, `-b X`, `-bX`, `-db X`."""
    letters = "".join(options.values())
    for at, word in enumerate(words):
        name, equals, value = word.partition("=")
        following = words[at + 1 : at + 2]
        if name in options:
            yield from [value] if equals else following
        elif word[:1] == "-" and word[1:2].isalpha():
            if word[1] in letters and word[2:]:
                yield word[2:].lstrip("=")
            if word[1:].isalpha() and word[-1] in letters:
                yield from following


def _file(name: str, run: Run) -> str:
    """The text of a file: written by this call, standard input, or on disk."""
    if name in ("-", "/dev/stdin"):
        return run.fed or ""
    path = run.state.path(name)
    written = run.state.files.get(path)
    if written is not None and not isinstance(written, Added):
        return written
    text = ""
    if os.path.isfile(path):  # never a pipe or a device
        with open(path, "rb") as f:
            text = f.read(FILE_LIMIT).decode("utf-8", "surrogateescape")
    return f"{text}\n{written}" if written else text


def _shown(text: str, run: Run) -> str:
    """The value, with the text of each file it takes in: `"$(cat body.md)"`."""
    return CAT.sub(lambda m: _file(m[1], run).rstrip("\n"), text)


def _strings(value: object) -> Iterator[str]:
    """Each text in a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _strings(item)


def _bodies(query: str) -> Iterator[str]:
    """Each quoted text of a GraphQL mutation. A query that only reads has none."""
    for m in QUOTED.finditer(query) if "mutation" in query else ():
        text = m[1] or m[2] or ""
        try:
            yield json.loads(f'"{text}"', strict=False) if m[2] else text
        except ValueError:  # no JSON escape: the line breaks at least
            yield text.replace("\\n", "\n")


def _texts(run: Run) -> Iterator[str]:
    """Each text that a `gh` or `glab` call would publish."""
    words = run.words[1:]
    if not WRITERS & set(words):
        return
    if "api" in words:
        # with GET, a field is a search and publishes nothing
        read = [m.upper() for m in _values(words, METHOD)][-1:] == ["GET"]
        for field in () if read else _values(words, FIELDS):
            name, _, value = field.partition("=")
            text = _file(value[1:], run) if value[:1] == "@" else _shown(value, run)
            yield from _bodies(text) if name == "query" else [text]
        for name in _values(words, INPUT):
            text = _file(name, run).lstrip("\ufeff") or "null"
            # not strict: `echo` turns the `\n` of a JSON text into line breaks
            value = json.loads(text, strict=False)
            yield from _strings(value)
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, dict) and isinstance(item.get("query"), str):
                    yield from _bodies(item["query"])
    # also after `api`, which may be a label or a branch
    for text in _values(words, TEXTS):
        yield _shown(text, run)
    for name in _values(words, FILES):
        yield _file(name, run)


def judge(command: str, here: str) -> list[str]:
    """Each signed line that the calls of this shell text would publish."""
    found: list[str] = []
    try:
        for run in walk(command, State(here)):
            if not run.words or name_of(run.words[0]) not in ("gh", "glab"):
                continue
            try:
                for text in _texts(run):
                    text = HALF.sub("?", text)
                    found += [line for _, line, _ in ai_signatures.find(text)]
            except Exception:  # noqa: S112 (D7: not read; the next one still counts)
                continue
    except Exception:  # D7: a text the reader fails on passes
        return found
    return found


def main() -> int:
    # bytes: Windows would read them in the console's own encoding
    data = json.loads(sys.stdin.buffer.read().decode("utf-8", "surrogateescape"))
    if not isinstance(data, dict) or data.get("tool_name") not in SHELL_TOOLS:
        return 0
    command = (data.get("tool_input") or {}).get("command")
    if not isinstance(command, str):
        return 0
    # PowerShell and zsh pass an unquoted variable as one argument, bash splits it. The
    # call does not say which shell runs it, so one with a variable is read both ways.
    if data["tool_name"] == "PowerShell":
        readings = ["IFS=\n" + as_shell(command)]
    else:
        readings = [command, "IFS=\n" + command] if "$" in command else [command]
    here = data.get("cwd") or os.getcwd()
    found = list(dict.fromkeys(line for text in readings for line in judge(text, here)))
    if not found:
        return 0
    shown = "\n".join(f"  {ai_signatures.printable(line)}" for line in found)
    print(
        "cu message guard: refused: this text is signed by an AI tool:\n"
        f"{shown}\n"
        "Rule 02, Commit Standards: never credit an AI model or its vendor. Remove "
        "each line above, in a call of its own, and run this one again.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
