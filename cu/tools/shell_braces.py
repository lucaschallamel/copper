"""Where a `${...}` of a shell text ends (US-427)."""

from __future__ import annotations

CLOSES = {"{": "}", "(": ")", '"': '"', "`": "`"}


def closing(text: str, i: int, quoted: bool) -> int:
    """The place after the `}` that closes the `${` at `i`; 0: nothing does. Quotes,
    `$(...)` and another `${...}` may stand in it, each with a `}` of its own."""
    opened = ["" if quoted else "'"]  # what is open; where `'` quotes, it ends in one
    while i < len(text):
        c, now = text[i], opened[-1]
        if text.startswith(("${", "$("), i):
            quotes = "'" if text[i + 1] == "(" or now[-1:] == "'" else ""
            opened.append(text[i + 1] + quotes)
            i += 1
        elif c == "\\":
            i += 1
        elif c == CLOSES.get(now[:1]):
            opened.pop()
            if len(opened) == 1:
                return i + 1
        elif c in '"`' or (c == "(" and now[:1] == "("):
            opened.append(c + ("'" if c == "(" else ""))
        elif c == "'" and now[-1:] == "'":
            i = text.find("'", i + 1)
            if i < 0:
                return 0
        i += 1
    return 0
