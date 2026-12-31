"""PowerShell text as the shell reader takes it (US-427 D3). By its text only: it was
tried on no real PowerShell."""

from __future__ import annotations

import re

# a here-string, a string or a comment: the rest is code
PARTS = re.compile(
    r"@'[ \t]*\r?\n(?P<raw>.*?)\r?\n'@|@\"[ \t]*\r?\n(?P<text>.*?)\r?\n\"@"
    r"|(?P<single>'[^']*')|(?P<double>\"(?:[^\"`]|`.)*\")"
    r"|(?P<comment><#.*?#>|(?<!\S)#[^\n]*)",
    re.DOTALL,
)
ASSIGN = re.compile(
    r"(?:\[[\w.\[\]]+\][ \t]*)*\$(?:(?:env|script|global|local|private):)?(\w+)"
    r"[ \t]*=(?!=)[ \t]*",
    re.IGNORECASE,
)
RESULT = re.compile(ASSIGN.pattern + r"(?=[(&A-Za-z])", re.IGNORECASE)  # `$r = git ...`
BRACES = re.compile(r"[$@]\{[^}]*\}|[{}]")
BLOCKS = re.compile(r"\b(?:try|catch|finally|do|begin|process|end)\s*(?=\{)", re.I)
MOVES = re.compile(
    r"\b(?:(Set-Location|sl)|(Push-Location)|(Pop-Location))\b(?:\s+-(?:Literal)?Path\b)?",
    re.IGNORECASE,
)
# `Start-Process git -ArgumentList 'push','origin'`, once its strings are the shell's
STARTS = re.compile(
    r"\b(?:Start-Process|saps)\s+(?:-FilePath\s+)?(\S+)[^;\n]*?\s-(?:ArgumentList|Args)\s+"
    r"((?:'[^']*'|\"[^\"]*\"|[^\s,;'\"]+)(?:\s*,\s*(?:'[^']*'|\"[^\"]*\"|[^\s,;'\"]+))*)",
    re.IGNORECASE,
)
QUOTES = re.compile("[,'\"]")
ESCAPES = {"n": "\n", "r": "\r", "t": "\t"}  # in a double-quoted string (US-433)
# `; & "git" push`: it runs what follows; to the shell it would end a background list
RUNS = re.compile(r"([;\n{(|][ \t\r\n]*)&(?!&)")
LOOP = re.compile(r"\bforeach\s*\(\s*\$(\w+)\s+in\s+([^)]*)\)", re.IGNORECASE)


def _code(text: str) -> str:
    """Lines joined, backtick escapes dropped (``g`it`` is git), `\\` in a path as `/`,
    an assignment as a shell's, each `{ ... }` as commands of its own."""
    text = re.sub(r"`\r?\n", " ", text)
    text = re.sub(r"`(.)", r"\1", text).replace("\\", "/")
    text = RUNS.sub(r"\1", RESULT.sub("", text))  # also `$r = & git push`
    text = ASSIGN.sub(r"export \1=", text)
    text = re.sub(
        r"(?<=\w),(?=\w)", " ", BLOCKS.sub(";", text)
    )  # `main,dev`: two words
    text = MOVES.sub(lambda m: ("cd", "pushd", "popd")[m.lastindex - 1], text)
    marks = {"{": " ;{ ", "}": " ;} "}
    return BRACES.sub(lambda m: marks.get(m[0], m[0]), text)


def _string(part: re.Match) -> str:
    if part["raw"] is not None:
        return "'" + part["raw"].replace("'", "'\\''") + "'"
    if part["single"]:
        return part["single"].replace("\\", "/")
    if part["text"] is not None:
        inner = part["text"].replace("\\", "/").replace('"', '\\"')
    else:
        inner = part["double"][1:-1].replace("\\", "/").replace('`"', '\\"')
    inner = inner.replace("`$", "\\$")
    return '"' + re.sub(r"`(.)", lambda m: ESCAPES.get(m[1], m[1]), inner) + '"'


def as_shell(command: str) -> str:
    out, last = [], 0
    for part in PARTS.finditer(command):
        out.append(_code(command[last : part.start()]))
        out.append("" if part["comment"] else _string(part))
        last = part.end()
    out.append(_code(command[last:]))
    text = LOOP.sub(lambda m: f";for {m[1]} in {m[2].replace(',', ' ')};", "".join(out))
    return STARTS.sub(lambda m: f"{m[1]} {QUOTES.sub(' ', m[2])}", text)
