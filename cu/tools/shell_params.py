"""The operators of `${name...}`: a default, a cut, a replacement (US-427).

They work on readings: each value that a variable may hold. `shell_expand.py` says what
those are, and fills in the text after the operator."""

from __future__ import annotations

import os
import re
from fnmatch import fnmatchcase

from shell_state import GAP, SHORT

# `${A[@]}`, or a name, an operator and its text: `${1:-main}`, `${R##*/}`, `${B/a/b}`
FORM = re.compile(
    r"\{(\w+|[@*])(?:\[(@|\*|-?\d{1,6})\]|(:?[-=?+]|##?|%%?|//?)(.*))\}", re.DOTALL
)
# the start of a value that the text does not explain: `$X`, `${...}`, `$(...)`
OPEN = re.compile(r"\$(?:(\w+)$|[({])")
# a value that is one of these is not empty where a push works: the branch git is on
ASKS = (
    r"(?:branch --show-current"
    r"|rev-parse(?: --(?:abbrev-ref|symbolic-full-name))+ (?:HEAD|@)"
    r"|symbolic-ref(?: --short| --quiet| -q)* HEAD)"
)
# with the folder that it asks in, when the call names one
BRANCH = re.compile(rf"\$\(git(?: -C ([^;()]+))? {ASKS}(?:; tr -d [^;()]*)?\)")
# a filter that leaves one line as it is
KEEPS = re.compile(r"cat|xargs|(?:head|tail) (?:-n ?1|-1|--lines=1)|tr -d .*")
NO_EFFECT = {"--no-pager", "-P", "-p", "--paginate", "--no-optional-locks"}
SLASH = re.compile(r"(?:[^\\/]|\\.)*", re.DOTALL)  # up to the `/` before the new text
# text: `Callable[[str], list]` would run at import, which needs Python 3.9
Fill = "Callable[[str], list]"


def asked_in(commands: list[list[str]]) -> str | None:
    """The folder in which the commands of a `$(...)` ask git for its branch, "" for the
    one they stand in; None: they do something else."""
    folder, asked = "", False
    for words in commands:
        if asked:
            if not KEEPS.fullmatch(" ".join(words)):
                return None
        elif words[:1] == ["cd"] and len(words) == 2:
            folder = os.path.join(folder, words[1])
        else:
            place, rest = _own_options(words)
            if words[:1] != ["git"] or not re.fullmatch(ASKS, " ".join(rest)):
                return None
            folder, asked = os.path.join(folder, place), True
    return folder if asked else None


def _own_options(words: list[str]) -> tuple[str, list[str]]:
    """The folder of git's `-C`, and what follows git's own options."""
    place, at = "", 1
    while words[at : at + 1] and (words[at] in NO_EFFECT or words[at] in ("-C", "-c")):
        if words[at] == "-C":
            place = os.path.join(place, "".join(words[at + 1 : at + 2]))
        at += 1 if words[at] in NO_EFFECT else 2
    return place, words[at:]


def _may_be_empty(value: str) -> bool:
    found = OPEN.match(value)
    if not found or BRANCH.fullmatch(value):
        return False
    return bool(found[1]) or value[-1] in ")}"


def _cut(value: str, operator: str, pattern: str) -> str:
    """`${value#pattern}`, `##`, `%`, `%%`."""
    head = operator[0] == "#"
    places = [
        at
        for at in range(len(value) + 1)
        if fnmatchcase(value[:at] if head else value[at:], pattern)
    ]
    if not places:
        return value
    at = places[0] if operator in ("#", "%%") else places[-1]
    return value[at:] if head else value[:at]


def changed(values: list[str], operator: str, text: str, fill: Fill) -> list | None:
    """The values cut or replaced; None for a form that is not read."""
    if any(len(v) > SHORT for v in values):
        return None
    if operator[0] in "#%":
        return [_cut(v, operator, fill(text)[0]) for v in values]
    half = SLASH.match(text)[0]
    old, new = fill(half)[0], text[len(half) + 1 :]
    new = fill(new)[0] if new.strip() else new  # a blank is one: `${L//,/ }`
    if not old or re.search(r"[*?\[\\]", old) or old[0] in "#%":
        return None
    return [v.replace(old, new, -1 if operator == "//" else 1) for v in values]


def chosen(
    name: str, given: list[str] | None, operator: str, text: str, fill: Fill
) -> list[str]:
    """`-`, `=` and `+`, with or without `:`, for each reading of the variable."""
    plus, colon = operator[-1] == "+", operator[0] == ":"
    found: list[str] = []
    for value in ["$" + name] if given is None else given:
        missing = given is None or (colon and not value.strip(GAP))
        # what the text does not explain may be unset, or empty
        maybe = value == "$" + name or (colon and _may_be_empty(value))
        if plus:
            found += [""] if missing or maybe else []
            found += [] if missing else fill(text)
        else:
            found += [] if missing else [value]
            found += fill(text) if missing or maybe else []
    return list(dict.fromkeys(found))
