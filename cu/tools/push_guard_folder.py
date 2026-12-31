"""The folder that an inline program gives to a command it starts: `cwd=str(d)`,
`cwd=Path("a") / "b"`, `cwd=os.path.join("a", "b")` (US-428).

What it cannot read to its end gives none, and the command is judged in the folder of
the session."""

from __future__ import annotations

import os
import re

from push_guard_values import DEEP, STRING, Known, _more, text_of

CWD = re.compile(r"\bcwd['\"]?\s*[=:]\s*")
WORD = re.compile(rf"\s*(?:[fFrRbBuU]{{0,2}}({STRING})|([$@]?[A-Za-z_][\w.]*))")
MAKES = re.compile(r"\s*(?:pathlib\.)?(?:Pure)?(?:Posix)?Path\s*\(")
SAYS = re.compile(r"\s*(?:str|String|(?:os\.)?fspath)\s*\(")
JOINS = re.compile(r"\s*(?:os\.)?path\.(?:join|resolve)\s*\(")
SAME = re.compile(r"\.(?:resolve|absolute|as_posix|expanduser)\(\s*\)")
SLASH, COMMA, CLOSE = (re.compile(rf"\s*{sign}") for sign in (r"/(?![/*])", ",", r"\)"))
ENDS = re.compile(r"[ \t]*(?:[,)}\];\n#]|\Z|(?:if|or|and)\b|\|\||\?\?)")


def folder_of(text: str, start: int, stop: int, known: Known, entered: str) -> str:
    """The folder after `cwd=` among the words of a call, else the one `entered`
    before; "": none that is read."""
    given = CWD.search(text, start, stop)
    if given:
        said = _whole(text, given.end(), known, 0)
    else:
        said = text_of(entered, text, known)
    return "" if "{" in said else said  # an f-string with a value that is not read


def _whole(text: str, at: int, known: Known, deep: int) -> str:
    said, at = _joined(text, at, known, deep)
    return said if said and ENDS.match(text, at) else ""


def _joined(text: str, at: int, known: Known, deep: int) -> tuple[str, int]:
    """`a / "b"`, and where it ends; "" for what is not read."""
    said, at = _part(text, at, known, deep)
    slash = SLASH.match(text, at)
    while said and slash:
        more, at = _part(text, slash.end(), known, deep)
        said = os.path.join(said, more) if more else ""
        slash = SLASH.match(text, at)
    return said, at


def _part(text: str, at: int, known: Known, deep: int) -> tuple[str, int]:
    call = MAKES.match(text, at) or SAYS.match(text, at) or JOINS.match(text, at)
    if call:
        said, at = _words(text, call.end(), known, deep)
    else:
        word = WORD.match(text, at)
        if not word:
            return "", at
        said, at = _named(word[1] or word[2], text, known, deep), word.end()
    same = SAME.match(text, at)
    return said, same.end() if same else at


def _words(text: str, at: int, known: Known, deep: int) -> tuple[str, int]:
    """The words of a call that joins them, and where it ends."""
    if deep > DEEP:
        return "", at
    parts = []
    while True:
        said, at = _joined(text, at, known, deep + 1)
        parts.append(said)
        comma = COMMA.match(text, at)
        if not comma:
            break
        at = comma.end()
    close = CLOSE.match(text, at)
    whole = os.path.join(*parts) if close and all(parts) else ""
    return whole, close.end() if close else at


def _named(word: str, text: str, known: Known, deep: int) -> str:
    """The text of a string, or what the name was given: `d = Path("a") / "b"`."""
    said = text_of(word, text, known, deep)
    at = known.get(word.lstrip("$@"))
    if said or not isinstance(at, int) or not _more(known, deep + 1):
        return said
    return _whole(text, at, known, deep + 1)
