"""The push guard's reading of command text: quotes, escapes, braces, operators."""

from __future__ import annotations

import re
import sys

# an expansion the shell may empty: `g$()it`, `pu$@sh`, `commi${x}t` (TD-237 S5 run-22)
EXPANSION = re.compile(r"\$(?:\([^()]*\)|\{[^}]*\}|[@*#?$!0-9-]|\w+)")
HEREDOC = re.compile(  # `cat <<'EOF'`: the word before `<<`, the delimiter, the body
    # the body may be empty: a marker where the shell ends it (BUG-428 G2, S5)
    r"(\S*)\s*<<(-)?\s*(['\"]?)(\w+)\3(?![\w'\"])[^\n]*\n"
    r"((?=(?(2)\t*)\4(?:\n|$))|.*?\n)[ \t]*\4[ \t]*(?=\n|$)",
    re.S,
)
RIPGREP = re.compile(r"rg(\.exe)?")


class Refused(Exception):
    """The command may push to a protected branch; the message says why."""


# TD-237 S5 delta #1: bash reads `$'\x67it'` as `git` and `{gi,}t` as `git t`, before
# any word is judged; shlex does neither, so the outer text is rewritten first.
ANSI_ESCAPE = re.compile(
    r"\\(?:x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|([0-7]{1,3})"
    r"|c(.)|(.))",
    re.DOTALL,
)
ANSI_SIMPLE = dict(zip("abeEfnrtv", "\a\b\x1b\x1b\f\n\r\t\v"))
BRACE_SEQUENCE = re.compile(r"(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.(-?\d+))?")
BRACE_MAX = 256  # words one brace word may become; more is refused unread
WORD_END = set(" \t\n;|&()<>")


def _ansi(match: re.Match) -> str:
    hexa, short, long_, octal, control, char = match.groups()
    if hexa or short or long_:
        code = int(hexa or short or long_, 16)
        if code > sys.maxunicode:  # Python 3.9 raises OverflowError (BUG-424 F30)
            raise ValueError("an escape above the last Unicode character")
        return chr(code)
    if octal:
        return chr(int(octal, 8) & 0xFF)
    if control:
        return chr(ord(control) & 31)
    return ANSI_SIMPLE.get(char, char if char in "\\'\"?" else "\\" + char)


def shell_words(text: str, braces: bool = True) -> str:
    """`text` with each `$'...'` decoded into plain quotes and, with `braces`, each
    brace word expanded, read as bash does: never inside quotes or a comment. The
    self guard reads its paths through it too. ValueError: it cannot be read."""
    expand = _braces if braces else (lambda word: [word])
    out, word, quote, i = [], [], None, 0
    while i < len(text):
        c = text[i]
        if c == "\\" and quote != "'" and text.startswith("\n", i + 1):
            i += 2  # a line continuation, gone as bash reads it (run-22)
            continue
        if quote:  # inside '...' or "...": copied as it is
            word.append(c)
            if c == "\\" and quote == '"' and i + 1 < len(text):
                word.append(text[i + 1])
                i += 1
            elif c == quote:
                quote = None
        elif c == "$" and text.startswith("$'", i):
            end = re.compile(r"(?:[^'\\]|\\.)*'", re.DOTALL).match(text, i + 2)
            if end is None:
                raise ValueError("an unclosed `$'...'`")
            body = ANSI_ESCAPE.sub(_ansi, text[i + 2 : end.end() - 1])
            body = body.split("\0", 1)[0]  # bash ends the string at a NUL (run-22)
            word.append("'" + body.replace("'", "'\\''") + "'")
            i = end.end()
            continue
        elif c == "\\" and i + 1 < len(text):
            word += [c, text[i + 1]]
            i += 1
        elif c in "'\"":
            word.append(c)
            quote = c
        elif c == "#" and not word:  # a comment runs to the end of its line
            stop = text.find("\n", i)
            stop = len(text) if stop < 0 else stop
            out.append(text[i:stop])
            i = stop
            continue
        elif c in WORD_END:
            out += [" ".join(expand("".join(word))), c]
            word = []
        else:
            word.append(c)
        i += 1
    out.append(" ".join(expand("".join(word))))
    return "".join(out)


def _braces(word: str) -> list[str]:
    """Bash brace expansion of one raw word: quoted braces and `${...}` stay."""
    if "{" not in word:
        return [word]
    start, depth, quote, commas, k = None, 0, None, [], 0
    while k < len(word):
        c = word[k]
        if quote:
            quote = None if c == quote else quote
        elif c == "\\":
            k += 1
        elif c in "'\"":
            quote = c
        elif c == "{" and k and word[k - 1] == "$" and start is None:
            k = word.find("}", k)  # a parameter, not a brace
            if k < 0:
                return [word]
        elif c == "{":
            start = k if depth == 0 else start
            depth += 1
            commas = [] if depth == 1 else commas
        elif c == "," and depth == 1:
            commas.append(k)
        elif c == "}" and depth:
            depth -= 1
            if depth == 0:
                return _brace_parts(word, start, commas, k)
        k += 1
    return [word]


def _brace_parts(word: str, start: int, commas: list[int], end: int) -> list[str]:
    head, body, tail = word[:start], word[start + 1 : end], word[end + 1 :]
    if commas:
        cuts = [start, *commas, end]
        parts = [word[a + 1 : b] for a, b in zip(cuts, cuts[1:])]
    elif BRACE_SEQUENCE.fullmatch(body):
        parts = _sequence(*BRACE_SEQUENCE.fullmatch(body).groups())
    else:  # `{x}` is not a brace expansion: expand what follows it
        return [head + "{" + body + "}" + w for w in _braces(tail)]
    words = [w for part in parts for w in _braces(head + part + tail)]
    if len(words) > BRACE_MAX:
        raise ValueError(f"a brace expansion of over {BRACE_MAX} words")
    return words


def _sequence(first: str, last: str, step: str | None) -> list[str]:
    by = abs(int(step or 1)) or 1
    if first.lstrip("-").isdigit() and last.lstrip("-").isdigit():
        a, b = int(first), int(last)
        if abs(b - a) // by >= BRACE_MAX:
            raise ValueError(f"a brace expansion of over {BRACE_MAX} words")
        return [
            str(n) for n in range(a, b + (1 if b >= a else -1), by if b >= a else -by)
        ]
    if first.isalpha() and last.isalpha():
        a, b = ord(first), ord(last)
        return [
            chr(n) for n in range(a, b + (1 if b >= a else -1), by if b >= a else -by)
        ]
    return ["{" + first + ".." + last + "}"]
