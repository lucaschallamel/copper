"""An inline program without its comments, by its language (US-428).

`//` divides in Python and opens a comment in Node; a quote in `/"/g` opens none. Where
a pattern or a string may hold the sign of a comment, the text is read in two ways: one
without each comment, one without those only that are one for sure. A write that either
shows counts."""

from __future__ import annotations

import re

STRINGS = (
    r"'''[\s\S]*?'''|\"\"\"[\s\S]*?\"\"\"|`(?:\\[\s\S]|[^`\\])*`"
    r"|'(?:\\[\s\S]|[^'\\\n])*'|\"(?:\\[\s\S]|[^\"\\\n])*\""
)
SLASHES = r"//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)"
# a regular expression stands where a value may start; a longer one is not read
VALUE = r"(?:(?<=[(,=~:\[!&|?{};>\n])|(?<=return))[ \t]*"
BODY = r"/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n]){0,200}\]|[^/\\\n\[]){1,500}/[a-z]*"
PATTERN = VALUE + BODY
SPACED = r"(?<![^\s;,)}\]])#(?!\{)[^\n]*"  # Perl's `$#list`, `s#a#b#` are none
STRING = re.compile(STRINGS)
HASHED = re.compile(rf"{STRINGS}|(?P<drop>#[^\n]*)")
SCRIPT = re.compile(rf"{STRINGS}|(?P<drop>{SLASHES}|{PATTERN})")
PHP = re.compile(rf"{STRINGS}|(?P<drop>{SLASHES}|{SPACED})")
SPARE = re.compile(rf"{STRINGS}|(?P<drop>{SPACED})")
BY_NAME = {"node": SCRIPT, "deno": SCRIPT, "bun": SCRIPT, "php": PHP}
BY_NAME.update({"perl": SPARE, "ruby": SPARE})
NO_LINE_END = re.compile(r"[^\n]")
TWO_WAYS = {
    "php": PHP,
    **dict.fromkeys(("perl", "ruby"), SPARE),
    **dict.fromkeys(
        ("node", "deno", "bun"), re.compile(rf"{STRINGS}|(?P<drop>{SLASHES})")
    ),
}
# what may stand before a comment that is one for sure: no quote, no `/`, no `%`
CLEAR = re.compile(r"[\w\s.,;()\[\]{}=+*$@<>-]*")
# a word of Perl that opens a pattern or a string with any sign: `s= #==`
OPENS = re.compile(r"(?<![\w$@])(?:s|y|m|tr|qr|q[qwx]?)\s*[^\w\s;.)]")
SETS = re.compile(r"(?<![=!<>])=(?![=>~])")
NEAR = 500  # characters of the line before a comment


def _sure(text: str, part: re.Match, name: str) -> bool:
    """It is a comment: no string and no pattern is open where it starts."""
    start = max(text.rfind("\n", 0, part.start()) + 1, part.start() - NEAR)
    before = STRING.sub("x", text[start : part.start()])
    even = all(part[0].count(quote) % 2 == 0 for quote in "'\"`")
    if name == "perl" and OPENS.search(before):
        return False
    return even and CLEAR.fullmatch(before) is not None


def readings(text: str, name: str) -> list[str]:
    """The program that `name` runs, its comments blanked, at equal length."""

    def dropped(part: re.Match) -> str:
        return NO_LINE_END.sub(" ", part[0]) if part["drop"] else part[0]

    def surely(part: re.Match) -> str:
        """What may be a comment sets no name, but a call in it counts."""
        if not part["drop"] or _sure(text, part, name):
            return dropped(part)
        return SETS.sub(lambda at: " " * len(at[0]), part[0])

    found = [BY_NAME.get(name, HASHED).sub(dropped, text)]
    if name in TWO_WAYS:
        found.append(TWO_WAYS[name].sub(surely, text))
    return list(dict.fromkeys(found))
