#!/usr/bin/env python3
"""What counts as an AI signature: the one definition every check reads (US-433 AC3).

    ai_signatures.py [FILE ...]     (no file: standard input)

A signature is a whole line of a fixed shape: a credit trailer, a "Generated with" line,
a session link or a sign-off. An ordinary sentence passes, even one that says AI was
used, and so does a technical name (US-433 D1, D5, D12).

Each shape is a regular expression that Python and `grep -iE` read alike, because the
git `commit-msg` hook carries them as text: no `\\d`, `\\b`, `(?:` or `'`, and no
character class by name. Text is matched as bytes, as grep does under `LC_ALL=C`.
Standard library only. Exit codes: 0 none found, 1 found (each line is named), 2 a text
is empty or cannot be read, which is never a pass.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SHOWN = 300  # characters of a refused line that a report shows

# Before the text: spaces, list and quote marks, an emoji. Never `#`, a git comment, nor
# a backtick or a quotation mark, which show a signature instead of signing with it. A
# layout tag may stand there too, but not `<code>` or `<pre>`, which show one as well.
# Its end is read in one way only: two ways would double the work with each tag.
TAG = r"</?(sub|sup|small|p|div|span|center|i|em|b|strong|br)( [^<>]*|/)?>"
LEAD = rf'^[^a-z0-9#`"]*({TAG}[^a-z0-9#`"]*)*'
DASHES = "(--+|\u2013|\u2014)"  # a list item, with one hyphen, only names a tool
END = r"([^a-z]|$)"  # after a word, so that `Claude Coder` is no `Claude Code`
# No dot: in `5.6` it separates two numbers. A number that could be cut in more than one
# way would make Python try each of them, which takes for ever on a long line.
NUMBER = r"v?[0-9][a-z0-9]*"
VERSION = rf"{NUMBER}([^a-z0-9]|$)"
MODEL = "opus|sonnet|haiku|fable|instant|pro|flash|ultra|composer|cascade"

# Addresses that belong to a tool, never to a person: not a whole company's domain.
# Seen in our history or in the tool's own source: Claude, Aider, Qwen Code, Mistral
# Vibe, Warp's Oz. Reported by users or the press: Cursor, Codex, Copilot. Seen in
# public commits (2026-12-31): Factory Droid, Amazon Q, CodeRabbit, OpenCode's app, and
# the list from Warp on. Not verified: the rest.
ADDRESSES = "|".join(
    (
        r"noreply@anthropic\.com",
        r"aider@aider\.chat",
        r"cursoragent@cursor\.com",
        r"(noreply|codex)@openai\.com",
        r"copilot@github\.com",
        # GitHub's own `Copilot`, and apps: no person's login can end in `[bot]`.
        r"([0-9]+\+)?(copilot|(copilot|devin-ai|gemini-code|google-labs-jules|chatgpt|"
        r"claude|cursor|factory-droid|amazon-q-developer|coderabbitai|"
        r"opencode-agent)[a-z0-9-]*\[bot\])"
        r"@users\.noreply\.github\.com",
        r"noreply@opencode\.ai",
        r"amp@ampcode\.com",
        r"qwen-coder@alibabacloud\.com",
        r"vibe@mistral\.ai",
        r"(oz-)?agent@warp\.dev",
        r"junie@jetbrains\.com",
        r"crush@charm\.land",
        r"openhands@all-hands\.dev",
        r"v0@vercel\.com",
        r"noreply@augmentcode\.com",
        r"(kimi|noreply)@moonshot\.cn",
        r"noreply@z\.ai",
        r"trae@bytedance\.com",
        r"hermes@nousresearch\.com",
        r"noreply@kiro\.dev",
        r"noreply@cline\.bot",
        r"goose@block\.xyz",
        r"gemini-cli@google\.com",
        r"noreply@x\.ai",
        r"noreply@kilocode\.ai",
        r"noreply@coderabbit\.ai",
    )
)

# A product with its model, version or company: no person has such a name (D6).
NAMED = "|".join(
    (
        rf"claude[ :/(-]+((claude|code|ai|{MODEL}){END}|{VERSION})",
        r"claude[ -]agent *([^a-z -]|$)",  # not the `Claude Agent SDK`, a library
        rf"(github|microsoft)[ -]copilot{END}",
        rf"copilot[ :/-]+((cli|agent|coding|chat|swe|autofix){END}|{VERSION})",
        rf"openai[ -](codex|chatgpt|gpt){END}",
        rf"codex[ :/-]+((cli|agent|gpt){END}|{VERSION})",
        rf"(chatgpt|gpt|llama|mistral|grok|qwen|deepseek)[ :/-]*{VERSION}",
        rf"google[ -](gemini|jules){END}",
        rf"gemini[ :/-]+((cli|code|{MODEL}){END}|{VERSION})",
        rf"cursor[ :/-]+((agent|ai|{MODEL}){END}|{VERSION})",
        rf"aider[ :/-]*(\(|{VERSION})",
        rf"devin[ -]ai{END}",
        rf"windsurf[ -]+(ai|swe|{MODEL}){END}",
        rf"(mistral[ -]vibe|qwen[0-9.]*[ -]coder?|factory[ -]droid|kimi[ -](code|cli)|"
        rf"trae[ -]ai|(hermes|augment)[ -]agent|kilo[ -]code|"
        rf"amazon[ -]q([ -]developer)?){END}",
        r"kimi[ -]k[0-9]",
    )
)

COMPANY = "(anthropic|openai|google|github|microsoft)"
TOOL = (
    rf"({COMPANY}[ -])?(claude|copilot|cursor|codex|chatgpt|gpt|gemini|jules|aider|"
    r"devin|windsurf|opencode|ampcode|amp|junie|openhands|mistral[ -]vibe|"
    r"qwen[0-9.]*[ -]coder?)"
)
# What may follow the tool on such a line: a model, a version, a date, its company, an
# address, a link. Any other word makes it a sentence. After a link, the same parts
# may follow once more, and then one more link.
MONTH = (
    "january|february|march|april|may|june|july|august|september|october|november|"
    "december|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec"
)
WORD = (
    r"(code|cli|agent|ai|assistant|chat|claude|codex|gpt|context|"
    rf"on[ ]+({NUMBER}|{MONTH})|{MONTH}|{MODEL}|{NUMBER})"
)
LINK_END = r"[^ ]*([ ][^a-z0-9]*)?$"  # one way to read it, so that a long one is quick
PARTS = (
    rf"([^a-z0-9]*{WORD})?([^a-z0-9]+{WORD})*"
    rf"([^a-z0-9]*(by )?{COMPANY})?([^a-z0-9]*<[a-z0-9][^<> ]*>)?"
)
AFTER = (
    rf"[^ ]*([ ]{PARTS}([^a-z0-9]*(session[^a-z0-9]+)?https?://{LINK_END}"
    rf"|[^a-z0-9]*$)|$)"
)
REST = rf"{PARTS}([^a-z0-9]*https?://{AFTER}|[^a-z0-9]*({TAG}[^a-z0-9]*)*$)"
MADE = (
    "generated|made|created|written|authored|co-authored|built|produced|drafted|coded|"
    "assisted|powered"
)
AUTO = "(auto[ -]?|automatically )?"
# before a tool's own address, any such key
KEY = r"(co-?authors?|([a-z]+[ -])+(by|with))[ ]*:"
# Before a name, only a key that credits: `Works with: Claude Code` is a fact (D1). Some
# verbs credit only as a trailer, with a hyphen: `Fixed by: Claude Code 2.1.358` is one.
WORK = (
    f"{MADE}|paired|programmed|prepared|refactored|translated|designed|contributed|"
    "documented|reviewed"
)
BUILT = "implemented|developed"
EDIT = "edited|fixed|updated|merged"
CREDIT = (
    rf"(co-?authors?|([a-z]+[ -])*(({WORK}|signed-off|tested|acked|approved|helped|"
    rf"suggested|reported|posted|sent|submitted|committed)[ -]by|"
    rf"({EDIT}|{BUILT}|checked|verified|audited)-by|"
    rf"({WORK}|{BUILT}|collaboration)[ -]with|({EDIT})-with))[ ]*:"
)
SESSIONS = "|".join(
    (
        r"claude\.ai/(code/session|share/|chat/)",
        r"chatgpt\.com/(codex/|share/|c/)",
        r"app\.devin\.ai/sessions/",
        r"ampcode\.com/threads/",
        r"jules\.google\.com/(task|session)",
    )
)

SHAPES = (
    (
        "a credit to an AI tool's address",
        rf"{LEAD}{KEY}(.*[^a-z0-9._+-])?(({ADDRESSES})([^a-z0-9.-]|$)|\(aider\))",
    ),
    ("a credit to an AI tool", rf"{LEAD}{CREDIT}[^a-z0-9]*({NAMED})"),
    (
        "a line that says which AI tool made this",
        rf"{LEAD}{AUTO}({MADE}|{BUILT})[ -](with|using|via)[^a-z0-9]+"
        rf"({TOOL}|{NAMED}){REST}",
    ),
    (
        "a line that says which AI tool made this",
        rf"{LEAD}{AUTO}generated[ -]by[^a-z0-9]+{TOOL}{REST}",
    ),
    (  # its default line only: other things are called Crush too
        "a line that says which AI tool made this",
        rf"{LEAD}generated with[^a-z0-9]+crush{REST}",
    ),
    (
        "a line that says which AI tool made this",
        rf"{LEAD}({MADE}|posted|sent|submitted|reviewed)[ -]by[^a-z0-9]+({NAMED})"
        rf"{REST}",
    ),
    (
        "a link to an AI session",
        rf"{LEAD}([a-z][a-z -]{{0,40}}[^a-z0-9]+)?https?://(www\.)?({SESSIONS})"
        rf"{LINK_END}",
    ),
    (
        "a link to an AI session",
        rf"{LEAD}(agent-logs-url|claude-session|amp-thread-id)[ ]*:",
    ),
    ("an AI tool's sign-off", rf"^[ ]*{DASHES}[ ]*({NAMED}){REST}"),
    ("an AI tool's sign-off", rf"{LEAD}i( a|[^a-z0-9 ]{{1,3}})m[ ]+({NAMED})"),
)


def _bytes(text: str) -> str:
    """One character for each byte, so that Python counts as `LC_ALL=C grep` does."""
    return text.encode("utf-8", "surrogateescape").decode("latin-1")


_COMPILED = [(why, re.compile(_bytes(s), re.I | re.A)) for why, s in SHAPES]


def find(text: str) -> list[tuple[int, str, str]]:
    """Each signature of a text: its line number, the line, and what it is."""
    found = []
    for number, line in enumerate(text.split("\n"), 1):
        plain = _bytes(line.replace("\t", " "))
        why = next((why for why, shape in _COMPILED if shape.search(plain)), None)
        if why:
            found.append((number, line.strip(), why))
    return found


def person(name: str, address: str) -> str | None:
    """Why an author or a committer is an AI tool and no person, or None (D17)."""
    found = find(f"Co-authored-by: {name} <{address}>")
    return found[0][2] if found else None


def printable(line: str) -> str:
    """A line fit to be shown: no control character, which could hide or forge what a
    terminal shows, and no endless line."""
    line = line.replace("\t", " ")[:SHOWN]
    return "".join(c if c.isprintable() else "?" for c in line)


def main(argv: list[str]) -> int:
    status = 0
    sys.stdout.reconfigure(errors="replace")  # a console may lack a character
    try:
        texts = [(name, Path(name).read_bytes()) for name in argv[1:]]
        texts = texts or [("standard input", sys.stdin.buffer.read())]
    except OSError as error:
        print(f"AI signature check: not checked: {error}", file=sys.stderr)
        return 2
    for name, raw in texts:
        if not raw.strip():  # a file nobody wrote is no clean text
            print(f"AI signature check: not checked: {name} is empty", file=sys.stderr)
            return 2
        if b"\0" in raw:  # UTF-16, or no text at all
            print(
                f"AI signature check: not checked: {name} is no text", file=sys.stderr
            )
            return 2
    for name, raw in texts:
        for number, line, why in find(raw.decode("utf-8", "surrogateescape")):
            print(f"{name}:{number}: {why}: {printable(line)}")
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv))
