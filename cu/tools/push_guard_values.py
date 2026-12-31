"""The strings that a call of an inline program is given: those written there, those
that a name stands for, and each item of a loop's list (US-427)."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

STRING = (
    r"'''(?:[^\\]|\\[\s\S])*?'''|\"\"\"(?:[^\\]|\\[\s\S])*?\"\"\""
    r"|'(?:[^'\\]|\\[\s\S])*'|\"(?:[^\"\\]|\\[\s\S])*\"|`(?:[^`\\]|\\[\s\S])*`"
)
# `for a in`, `for i, c in`, `for (const c of`; Perl's `for my $c (`
LOOP = (
    r"(?<!\w)for\s+\(?\s*(?:(?:const|let|var|my)\s+)?\$?"
    r"(?P<each>\w+(?:\s*,\s*\w+)*)\)?\s+(?:in|of)\s"
    r"|(?<!\w)for(?:each)?\s+(?:my\s+)?\$(?P<perl>\w+)\s*(?=\()"
)
NAMED = re.compile(r"(\w*)['\"]?\s*[=:]\s*$")  # `cwd=` before a string
COMMANDS = {"args", "cmd", "command"}
ARGS = re.compile(r"\s*args\s*:")  # `new Deno.Command("git", {args: [...]})`
PART = re.compile(STRING + r"|[\[\](){}\n]|(?<![\w$&:])(?:#|//)[^\n]*")
HOLE = re.compile(r"[$#]?\{(\w+)\}|\$(\w+)")  # `{b}` of an f-string, `${b}`, `$b`
AROUND = re.compile(r"\s*(?:(enumerate)|sorted|reversed|list|tuple|set)\s*\(")
LIST = re.compile(r"\s*\(?\s*\$?@?(\w+)")
VALUE = re.compile(rf"\s*(?:shutil\.which\(\s*)?[fFrRbBuU]{{0,2}}({STRING})")
ALONE = re.compile(VALUE.pattern + r"\)?[ \t]*(?:;|\n|\Z)")  # nothing is added to it
# `Path("x")` alone; `Path("x") / "y"` is not read here
PATH = re.compile(rf"\s*(?:pathlib\.)?Path\(\s*({STRING})\s*\)[ \t]*(?:;|\n|\Z)")
# `str(hook)`, `os.fspath(hook)`: the word is the name's
SAID = re.compile(r"(?:\A|[\s,(\[])(?:str|String|(?:os\.)?fspath)\s*\Z")
INSIDE = re.compile(r"\s*(\w+)\s*\)")
OTHER = re.compile(r"\s*\$?([A-Za-z_]\w*)[ \t]*(?:;|\n|\Z)")  # `b = main`
LISTED = re.compile(r"\s*[\[(]")
DEFAULT = re.compile(r"\s*(?:\|\||\?\?|or)\s*")  # `argv[1] || "."`
DEEP = 3  # names for names
FILLED = 1000  # of them, in one program
SPENT = " filled"  # in what is known: how many there were
REACH = 2000  # characters read of what a call is given
# by name: where its last `name =` ends, or the words that a loop gives it now; under
# "for " and its name, where a loop's list stands, and the names it fills
Known = dict


def _parts(text: str, at: int) -> Iterator[re.Match]:
    """Strings, brackets and line ends; no comment, whose quotes open nothing."""
    for part in PART.finditer(text, at, at + REACH):
        if part[0][0] not in "#/":
            yield part


def end_of(text: str, at: int) -> int:
    """Where the `)` stands that ends the call whose words start at `at`."""
    depth = 1
    for part in _parts(text, at):
        depth += (part[0] in ("(", "[")) - (part[0] in (")", "]"))
        if depth <= 0:
            return part.start()
    return min(len(text), at + REACH)


def note_loop(step: re.Match, known: Known) -> None:
    names = re.findall(r"\w+", step["each"] or step["perl"])
    for name in names:
        known["for " + name] = (step.end(), names)


def readings(text: str, used: str, known: Known) -> Iterator[Known]:
    """What is known, once for each item of each loop whose name stands in `used`."""
    words = re.findall(r"\w+", used)
    name = next((word for word in words if "for " + word in known), None)
    if name is None:
        yield known
        return
    at, names = known["for " + name]
    rest = {k: v for k, v in known.items() if k[:4] != "for " or k[4:] not in names}
    read = False
    for item in _items(text, at, len(names), rest):
        read = True
        yield from readings(text, used, {**rest, **_filled(names, item)})
    if not read:  # a list that the text does not hold
        yield from readings(text, used, rest)


def _filled(names: list[str], item: list[str]) -> Known:
    """`for name, c in [("a", "b c")]`: each name its word, the last one the rest."""
    last = len(names) - 1
    return {name: item[i : i + 1 if i < last else None] for i, name in enumerate(names)}


def _items(text: str, at: int, names: int, known: Known) -> Iterator[list[str]]:
    around = AROUND.match(text, at)
    counts = bool(around and around[1])  # `for i, c in enumerate(...)`
    for item in _each(text, around.end() if around else at, known):
        yield ["$i", *item] if counts and names > 1 else item


def _each(text: str, at: int, known: Known) -> Iterator[list[str]]:
    """Each item of the list at `at`, or of the list that the name there stands for."""
    named = LIST.match(text, at)
    at = known.get(named[1], at) if named else at
    if isinstance(at, list):  # an outer loop's item
        yield from ([word] for word in at)
        return
    depth = 0
    for part in _parts(text, at):
        sign = part[0]
        if sign in ("(", "["):
            depth += 1
            if depth == 2:
                yield given_from(text, part.end(), 1, known)
        elif sign in (")", "]"):
            depth -= 1
            if depth <= 0:
                return
        elif sign == "\n" and not depth:
            return
        elif sign not in ("{", "}", "\n") and depth < 2:
            yield [_value(sign)]


def held(name: str, text: str, known: Known) -> list[str]:
    """The words that a name stands for."""
    at = known.get(name)
    if at is None or isinstance(at, list):
        return at or []
    alone = ALONE.match(text, at)
    if alone:
        return [_with_names(_value(alone[1]), text, known, 1)]
    return given_from(text, at, 0, known, 1)


def given_from(
    text: str, at: int, depth: int, known: Known, deep: int = 0
) -> list[str]:
    """The strings from `at` to the end of the first list, the call or the line; `$name`
    stands for a variable among them."""
    found: list[str] = []
    before, last, skipped = "(", at, 0
    for part in _parts(text, at):
        sign, between = part[0], text[last : part.start()]
        last = part.end()
        depth += (sign in ("(", "[")) - (sign in (")", "]"))
        if skipped:  # inside `str(repo)`: one word, already counted
            skipped = 0 if depth < skipped else skipped
            before = sign if not skipped else before
            continue
        found += _names(between, before, sign, text, known, deep)
        word = _of_a_word(between, before) if sign in ("(", "[") else None
        if word is not None and any(found):
            inside = INSIDE.match(text, last) if SAID.search(between) else None
            found += _words_of(inside[1], text, known, deep) if inside else word
            skipped = depth
        elif sign[0] in "'\"`":
            named = NAMED.search(between[-20:])
            if before in (")", "]") and found and DEFAULT.fullmatch(between):
                found.pop()
            if not named or (not found and named[1] in COMMANDS):
                found.append(_with_names(_value(sign), text, known, deep))
        before = sign
        past = depth < 0 or (depth == 0 and sign in (")", "\n"))
        ends = sign == "]" or (sign == "{" and not ARGS.match(text, last))
        if past or (ends and any(found)):
            break
    return found


def _of_a_word(between: str, before: str) -> list[str] | None:
    """What a bracket adds that belongs to a word, `str(`, `r[`; None: a list's own."""
    if not between.strip():  # `f(x)[0]`
        return [] if before in (")", "]") else None
    if not re.search(r"[\w\]]\s*$", between):
        return None
    return [] if between.lstrip().startswith(".") else ["$_"]


def _names(
    between: str, before: str, sign: str, text: str, known: Known, deep: int
) -> list[str]:
    """The words that are no strings between two parts of a list: `, repo,`."""
    parts = re.sub(r"(?:#|//).*", "", between).split(",")
    whole = parts[1:-1]
    if before in ("(", "[", "\n") and len(parts) > 1:
        whole = parts[:-1]
    if sign in (")", "]", "\n") and (len(parts) > 1 or before in ("(", "[", "\n")):
        whole = [*whole, parts[-1]]
    # `*args`, `...args`: the words of a list
    names = [re.sub(r"\A(?:\*|\.\.\.)", "", name.strip()) for name in whole]
    return [
        word
        for name in names
        if re.match(r"[$@]?\w", name) and not re.search(r"[=:]", name)
        for word in _words_of(name, text, known, deep)
    ]


def _words_of(name: str, text: str, known: Known, deep: int) -> list[str]:
    """What stands for a name among words: its text, or each word of its list."""
    word = text_of(name, text, known, deep)
    at = known.get(name.lstrip("$@"))
    words = at if isinstance(at, list) else []
    if not word and at and not words and LISTED.match(text, at) and _more(known, deep):
        words = given_from(text, at, 0, known, deep + 1)
    return [word] if word else words or ["$" + re.sub(r"\W", "", name)]


def _more(known: Known, deep: int) -> bool:
    """Whether a name that stands in the value of a name is still read."""
    spent = known[SPENT]
    spent[0] += deep > 0
    return deep <= DEEP and spent[0] <= FILLED


def text_of(name: str, text: str, known: Known, deep: int = 0) -> str:
    """The text of a string, or of the string that the name was given."""
    if name[:1] in ("'", '"', "`"):
        return _with_names(_value(name), text, known, deep)
    at = known.get(name.lstrip("$@"))
    if isinstance(at, list):
        return at[0] if len(at) == 1 else ""
    if at is None or not _more(known, deep):
        return ""
    found = VALUE.match(text, at) or PATH.match(text, at)
    if found:
        return _with_names(_value(found[1]), text, known, deep + 1)
    other = OTHER.match(text, at)
    return text_of(other[1], text, known, deep + 1) if other else ""


def _with_names(string: str, text: str, known: Known, deep: int) -> str:
    """`git push origin {b}` with what `b` stands for, when that is known."""

    def fill(hole: re.Match) -> str:
        name = hole[1] or hole[2]
        return (text_of(name, text, known, deep) if name in known else "") or hole[0]

    return HOLE.sub(fill, string)


def _value(string: str) -> str:
    try:
        return ast.literal_eval(string)
    except (ValueError, SyntaxError, RecursionError):
        quote = 3 if string[:3] in ("'''", '"""') and len(string) > 5 else 1
        return string[quote:-quote]
