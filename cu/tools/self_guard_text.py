"""A call's text past its comments, for the cu self guard (BUG-421 S5). Its lexer drops
everything after a `#`, in a word or not, once the lines are joined, so the guard also
judges the texts given here: always as well as the call itself, never instead of it.
Pure functions, standard library only."""

from __future__ import annotations

import re
import shlex
from bisect import bisect_right
from collections.abc import Callable
from functools import lru_cache

SINGLE = re.compile(r"'[^']*'")
DOUBLE = re.compile(r'"(?:[^"\\]|\\.)*"', re.DOTALL)
ANSI_QUOTED = re.compile(r"\$'(?:[^'\\]|\\.)*'", re.DOTALL)
OPERATORS = re.compile(r"[;&|()<>]+")
PARTS = re.compile(r"&>>?|[<>]+&?\|?|[;&|()]+")  # `)>`, `;>`, `>(` are two operators
WORD = re.compile(
    rf"(?:{ANSI_QUOTED.pattern}|{SINGLE.pattern}|{DOUBLE.pattern}"
    r"|\\.|[^\s;&|()<>'\"\\])+",
    re.DOTALL,
)
# zsh, or bash in part, reads a `#` inside one of these as text and runs what follows
OPENS = (("${", "}"), ("((", "))"), ("$[", "]"), ("<<<", "\n"))
# `cat > notes.md <<'EOF'`: the body is what the file will hold; no shell reads it.
FILE = r"(?:\"[\w./~${} -]+\"|[\w./~$][\w./~${}-]*)"
TO_FILE = re.compile(rf">>?[ \t]*({FILE})")
DOCUMENT = re.compile(
    rf"cat(?:[ \t]|{TO_FILE.pattern})*<<-?[ \t]*(?P<quote>['\"]?)(?P<end>[\w.-]+)"
    rf"(?P=quote)(?=[\s>;&])(?:[ \t]|{TO_FILE.pattern})*"
    r"(?:(?:&&|;)[^\n|()`\\'\"<#]*)?\n"
    r"(?P<body>.*?\n)??[ \t]*(?P=end)[ \t]*(?=\n|\Z)",
    re.DOTALL,
)
# Any of these outside the body may give it to a shell: a renamed `cat`, a file that is
# an open descriptor, a program that runs the files it is given.
RUNS_FILES = re.compile(
    r"\bcat['\"]?\s*\(|\balias\b|\bfunctions?\b|\bhash\b|\benable\b|\bpath=|\bPATH\b"
    r"|\b(?:std(?:in|out|err)|fd|tty\w*|mkfifo)\b|\b(?:dev|proc)/*(?=[\s\"';&|]|\Z)"
    r"|\b(?:source|eval|exec|xargs|chmod)\b|\$\{?SHELL\b|(?:^|[\s;&|(/])\w*sh(?=\s|\Z)"
    r"|(?:^|[\n;&|])[ \t]*(?:\.[ \t]|\.{0,2}/)|\|\s*(?:python|node|perl|ruby)",
    re.IGNORECASE,
)
KEEPS_FILES = re.compile(
    r"\s*(?:git (?:add|commit|diff|log|show|status)"
    r"|ls|cat|head|tail|wc|grep|diff|echo)\s"
)
SUBSTITUTES = re.compile(r"(?=\$\(|`)")
EXPANDED = re.compile(r'[${}"]')  # `"$S/${F}"` and `$S/$F` name the same file
BODY = re.compile(  # a quote in one is text, and may pair with one after it
    r"(<<-?[ \t]*['\"\\]?([\w.-]+)['\"]?[^\n]*\n)(?:.*?\n)??[ \t]*\2[ \t]*(?=\n|\Z)",
    re.DOTALL,
)
# How a shell may read a `#`: it ends the line there; so too with no heredoc body in the
# text; not where OPENS may hold it as text; or, in a quoted word such as
# `"(#12) $(..)"`, anew from each substitution
DROPPED, NO_BODIES, KEPT, AFRESH = "dropped", "no bodies", "kept", "afresh"
MAX_BODIES = 50  # each pattern rescans the text for each opening
MAX_DEPTH = 3  # `bash -c "bash -c '# note..'"`: as deep as the guard judges


def past_comments(command: str) -> tuple[list[str], str]:
    """The texts to judge besides the call. A shell may read a `#` in more than one way,
    and another shell may read a quoted word in it, so each way is tried outside with
    each inside. Then the reading that keeps a `#` in doubt as text, if there is one."""
    outside = [DROPPED]
    if 0 < command.count("<<") <= MAX_BODIES:
        outside.append(NO_BODIES)
    if "#" in command and any(opening in command for opening, _ in OPENS):
        outside.append(KEPT)
    inside = outside + [AFRESH] * bool(SUBSTITUTES.search(command))
    past = lru_cache(maxsize=None)(_past)  # the same word comes back in each text
    texts = dict.fromkeys(past(command, o, i, past) for o in outside for i in inside)
    kept = past(command, KEPT, KEPT, past) if KEPT in outside else ""
    in_doubt = kept if kept != past(command, DROPPED, KEPT, past) else ""
    return [text for text in texts if text != command], in_doubt


def readable(text: str) -> bool:
    """Whether every quote in it is closed."""
    try:
        shlex.split(text)
    except ValueError:
        return False
    return True


def _past(text: str, way: str, inside: str, past: Callable, depth: int = 0) -> str:
    """`text` with its comments read one `way`, and those in its quoted words, each of
    which may be a command that another shell reads, `inside`."""
    if way == NO_BODIES:
        text = BODY.sub(r"\1", text)
    text = _plain(text, _doubts(text) if way == KEPT else None)
    if depth == MAX_DEPTH or "#" not in text:
        return text

    def inner(value: str) -> str:
        return past(value, inside, inside, past, depth + 1)

    return WORD.sub(lambda word: _past_word(word[0], inside == AFRESH, inner), text)


def _past_word(source: str, afresh: bool, inner: Callable) -> str:
    if "#" not in source or not re.search(r"\s", source):
        return source
    try:
        value = shlex.split(source)[0]
    except ValueError:
        return source
    single = f"'{value}'" in source  # no shell expands it before the inner one
    if afresh and not single:
        first, *rest = SUBSTITUTES.split(value)
        past = first + "".join(map(inner, rest))
    else:
        past = inner(value)
    if past == value:
        return source
    past = " " + past  # the guard reads a word that holds a space as a command
    if single:
        return shlex.quote(past)
    return '"' + re.sub(r'(["\\])', r"\\\1", past) + '"'


def _plain(text: str, doubts: list | None, comments: list | None = None) -> str:
    """No `#` outside quotes, no document body, and a space between two operators.
    `doubts`: where a `#` may be text, and is then kept as a word."""
    out, i, opens = [], 0, True  # opens: a `#` here opens a comment
    ticked = False  # inside backticks, whose end also ends a comment
    documents, command = text.count("<<") <= MAX_BODIES, True  # command: one may start
    while i < len(text):
        if text[i] == "#":
            drop = opens and not (doubts and _in_doubt(doubts, i))
            out.append("" if drop else "_")
            start, i = i, _comment_end(text, i, ticked) if drop else i + 1
            opens = False
            if drop and comments is not None:
                comments.append((start, i))
            continue
        found = DOCUMENT.match(text, i) if documents and command else None
        if found and _only_kept(text, found):
            out.append(text[i : found.start("body")] if found["body"] else found[0])
            i, opens, command = found.end(), False, False
            continue
        run = _run(text, i)
        i += len(run)
        ticked ^= run == "`"
        documents &= not run.startswith("<<") or run == "<<<"  # the text may be a body
        out.append(" ".join(PARTS.findall(run)) if OPERATORS.fullmatch(run) else run)
        if run != "\\\n":  # the next line goes on with this word
            opens = run[0] in " \t\n;&|()<>`"
            command = run in ("\n", ";", "&&", "||") or (command and run in " \t")
    return "".join(out)


def _only_kept(text: str, document: re.Match) -> bool:
    """The document goes to a file, and nothing in the call may run it."""
    body = (document["body"] or "").replace("\\\n", "")
    if not document["quote"] and re.search(r"\$\(|`", body):
        return False  # with no quote round its delimiter, its substitutions run
    start = document.start("body") if document["body"] else document.end()
    head, after = text[document.start() : start], text[document.end() :]
    names = {
        EXPANDED.sub("", to).rstrip("/").rsplit("/", 1)[-1]
        for to in TO_FILE.findall(head)
    }
    around = (text[: document.start()], head, after)
    if not names or not all(names) or any(map(RUNS_FILES.search, around)):
        return False
    rest = EXPANDED.sub("", TO_FILE.sub(" ", head.partition("<<")[2]) + after)
    named = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, names))})(?!\w)")
    parts = re.split(r"[;&|\n]", rest)
    return not any(named.search(p) and not KEEPS_FILES.match(p) for p in parts)


def _doubts(text: str) -> list[tuple]:
    """Where each construct that takes `#` as text opens and closes, outside the
    comments that none of them holds (`# ${x` opens nothing)."""
    for _ in range(3):  # each comment left out can settle a later one
        comments: list[tuple[int, int]] = []
        _plain(text, _places(text), comments)
        blank = text
        for start, end in comments:
            blank = blank[:start] + "." * (end - start) + blank[end:]
        if blank == text:
            break
        text = blank
    return _places(text)


def _places(text: str) -> list[tuple]:
    """Every place each construct opens and closes, then those a left-to-right count
    takes."""

    def ends(mark: str) -> tuple[list[int], list[int]]:
        places = re.finditer(f"(?={re.escape(mark)})", text)
        counted = re.finditer(re.escape(mark), text)
        return [m.start() + len(mark) for m in places], [m.end() for m in counted]

    return [(len(o), len(c), ends(o), ends(c), c == "\n") for o, c in OPENS]


def _in_doubt(doubts: list[tuple], i: int) -> bool:
    """Whether a construct that takes `#` as text may still be open at `i`."""

    def last(places: list[int], size: int) -> int:
        found = bisect_right(places, i)
        return places[found - 1] - size if found else -1

    return any(
        last(opened[0], size) > last(closed[0], closing)
        or (not line and bisect_right(opened[1], i) > bisect_right(closed[1], i))
        for size, closing, opened, closed, line in doubts
    )


def _comment_end(text: str, i: int, ticked: bool) -> int:
    found = re.compile(r"\n|`" if ticked else r"\n").search(text, i)
    return found.start() if found else len(text)


def _run(text: str, i: int) -> str:
    """What the shell reads as one piece at `i`: an escape, a quoted string, a run of
    operators, or one character (a quote never closed too)."""
    if text[i] == "\\":
        return text[i : i + 2]
    kinds = {"'": SINGLE, '"': DOUBLE, "$": ANSI_QUOTED}
    found = kinds.get(text[i], OPERATORS).match(text, i)
    return found[0] if found else text[i]


PRINTED = re.compile(r"\$\((?:[^()]|\([^()]*\))*\)")
PRINTS = 20  # `$(...)` in one another; deeper ones stay as they are


def in_words(command: str) -> str:
    """Each `$(...)` as a variable: `rm -rf $(pwd)/.claude` is one command, which the
    lexer cuts at the parentheses (BUG-428 S4)."""
    for _ in range(PRINTS):
        command, changed = PRINTED.subn("$cu_printed_", command)
        if not changed:
            break
    return command
