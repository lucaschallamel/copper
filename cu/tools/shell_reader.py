"""A shell text as the simple commands it runs (US-427, from the SP-134 prototype).

It reads quotes, comments, heredocs, `$(...)`, pipes and redirects as a shell does, and
runs nothing. It knows no program: `shell_walker.py` says what a command starts. What it
cannot read it leaves out, because the guards refuse only what they recognise."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from shell_braces import closing

# around a variable's name in a word; `(2)` between them is the command's third `$(...)`
VAR, END = "\x01", "\x02"  # `VAR` twice: unquoted, so the shell splits the value
NAME = re.compile(r"\$(?:([A-Za-z_]\w*)|\{(\w+|[@*])\}|([@*#?$!0-9-]))")
LIST = re.compile(r"[A-Za-z_]\w*\+?=")  # before the `(` of a list
OPERATOR = re.compile(r"&&|\|\||\|&|;;&?|;&|[;&|()\n]")
REDIRECT = re.compile(r"(\d*|&)(<<<|<<-?|<>|<&|>>|>\||>&|>|<)")
ARITHMETIC = re.compile(r"\$?\(\((?:[^()]|\([^()]*\))*\)\)")
ANSI = re.compile(r"(?:[^'\\]|\\.)*", re.DOTALL)
TICKS = re.compile(r"`((?:[^`\\]|\\.)*)", re.DOTALL)
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"'}
CODES = re.compile(
    r"\\(?:x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|([0-7]{1,3})|(.))",
    re.DOTALL,
)
NO_WORDS = re.compile(r"[ \t]*\)")
BEFORE_CASE = {"then", "do", "else", "{", "!"}
BEFORE_SUM = BEFORE_CASE | {"if", "elif", "while", "until"}  # before `((x))`
WORD_ENDS = " \t\r\n;&|()<>"


@dataclass
class Command:
    words: list[str] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)  # files after `>`, `>>`, `&>`
    fed: str | None = None  # the text of a heredoc or a here-string
    reads: str | None = None  # the file after `<`
    source: Command | None = None  # what is piped into it
    inner: list[list[Command]] = field(default_factory=list)  # `$(...)`: they run first
    level: int = 0  # how many `(` it stands in
    low: int = 0  # the lowest level since the command before: `(a); (b)` leaves one
    adds: bool = False  # `>>`: the file keeps what it held
    function: bool = False  # `f()`: what follows is its body
    operator: str = ""  # what stands before it: `;`, `&&`, `|`


def _opens_case(words: list[str]) -> bool:
    at = next((i for i, w in enumerate(words) if w not in BEFORE_CASE), len(words))
    return words[at : at + 1] == ["case"]


class Reader:
    """`nested`: read from `at` to the `)` that closes a `$(`; `i` is then past it."""

    def __init__(self, text: str, at: int = 0, nested: bool = False) -> None:
        self.text, self.i, self.nested = text, at, nested
        self.found: list[Command] = []
        self.level = self.low = self.cases = 0
        self.pattern = False  # a `case` waits for its pattern: `)` ends that
        self.open = False  # a `${` without an end: no other is looked for
        self.body = False  # a heredoc's: a `\"` stays as it is
        self.now, self.waiting = Command(), []  # heredocs whose body is still to come

    def read(self) -> list[Command]:
        while self.i < len(self.text):
            if self.nested and self._closes():
                self.i += 1
                break
            self._step()
        self._end("")
        return self.found

    def _closes(self) -> bool:
        """The `)` here closes the `$(`: not a `(` read since, not a `case` pattern."""
        words = self.now.words  # `esac)`: the `case` ends before the `)`
        pattern = self.cases > (words == ["esac"]) or _opens_case(words)
        return self.text[self.i] == ")" and not self.level and not pattern

    def _step(self) -> None:
        text, i = self.text, self.i
        redirect, operator = REDIRECT.match(text, i), OPERATOR.match(text, i)
        first = all(word in BEFORE_SUM for word in self.now.words)  # it stops early
        sums = ARITHMETIC.match(text, i) if first else None
        if text[i] in " \t\r" or text.startswith("\\\n", i):
            self.i += 2 if text[i] == "\\" else 1
        elif text[i] == "#":
            stop = text.find("\n", i)
            self.i = len(text) if stop < 0 else stop
        elif sums and text[i] == "(":  # `((x<<2))` opens no heredoc
            self.i = sums.end()
            self.now.words.append("((")
        elif redirect:
            self.i = redirect.end()
            self._redirect(redirect[2])
        elif operator:
            self.i = operator.end()
            self._end(operator[0])
        else:
            self.now.words.append(self._word())

    def _end(self, operator: str) -> None:
        done = self.now
        done.level = self.level
        if operator == "(" and done.words:
            done.function = NO_WORDS.match(self.text, self.i) is not None
        if done.words or done.writes or done.inner or done.reads:
            self.found.append(done)
            done.low, self.low = self.low, self.level
            piped = done if operator in ("|", "|&") else None
            self.now = Command(source=piped, operator=operator)
        elif operator not in ("\n", "("):  # `a |` then a new line still pipes
            self.now = Command(operator=operator)
        self._nest(operator, done.words)
        if operator == "\n" and self.waiting:
            self._bodies()

    def _nest(self, operator: str, words: list[str]) -> None:
        """Count what is open: a `case`, and each `(` that is not of a pattern."""
        opens, ends = _opens_case(words), words[:1] == ["esac"]
        self.cases += opens - bool(self.cases and ends)
        self.pattern = (self.pattern or opens) and not ends
        if self.pattern and operator in ("(", ")"):
            self.pattern = operator == "("
        elif operator in ("(", ")"):
            self.level = max(0, self.level + (1 if operator == "(" else -1))
            self.low = min(self.low, self.level)
        elif self.cases and operator in (";;", ";&", ";;&"):
            self.pattern = True

    def _substitution(self, at: int) -> str:
        """Read `$(...)` from `at`; the mark that stands for it in the word."""
        inner = Reader(self.text, at, nested=True)
        self.now.inner.append(inner.read())
        self.i = inner.i
        return f"{VAR}({len(self.now.inner) - 1}){END}"

    def _redirect(self, operator: str) -> None:
        while self.text[self.i : self.i + 1] in (" ", "\t"):
            self.i += 1
        if self.text.startswith("(", self.i):  # `<(...)`, `>(...)`
            mark = self._substitution(self.i + 1)
            if self.now.reads == "":  # `read f < <(...)`
                self.now.reads, self.now.fed = None, mark
            return
        start = self.i
        target = self._word()
        if operator in ("<<", "<<-"):
            quoted = re.search(r"['\"\\]", self.text[start : self.i]) is not None
            self.waiting.append((self.now, target, operator == "<<-", quoted))
        elif operator == "<<<":
            self.now.fed = target
        elif operator == "<":
            self.now.reads = target
        elif ">" in operator and not (operator == ">&" and re.match(r"\d|-", target)):
            self.now.writes.append(target)
            self.now.adds = operator == ">>"

    def _bodies(self) -> None:
        for command, mark, dashed, quoted in self.waiting:
            lines, goes_on = [], 0
            while self.i < len(self.text):
                stop = self.text.find("\n", self.i)
                stop = len(self.text) if stop < 0 else stop
                line = self.text[self.i : stop]
                self.i = stop + 1
                if goes_on and not quoted:  # `E\` and an empty line end it too
                    line = lines.pop()[:-1] + line
                goes_on = len(line) - len(line.rstrip("\\")) & 1
                shown = line.lstrip("\t") if dashed else line
                if mark in (shown, shown.rstrip("\r")):
                    break
                if self.nested and shown.startswith(mark + ")"):  # bash ends it here
                    self.i = stop - len(shown) + len(mark)
                    break
                lines.append(line)
            command.fed = "\n".join(lines)
            if not quoted:  # the shell runs a body's `$(...)`
                body = Reader(command.fed)
                body.body, body.now.inner = True, command.inner
                command.fed = body._quoted(None)
        self.waiting = []

    def _word(self) -> str:
        out = []
        while self.i < len(self.text):
            c = self.text[self.i]
            if c == "(" and LIST.fullmatch("".join(out)):
                out.append(self._list())
                break
            if c in WORD_ENDS:
                break
            if c == "'":
                stop = self.text.find("'", self.i + 1)
                stop = len(self.text) if stop < 0 else stop
                out.append(self.text[self.i + 1 : stop])
                self.i = stop + 1
            elif c == '"' or self.text.startswith('$"', self.i):
                self.i += 1 if c == '"' else 2
                out.append(self._quoted('"'))
            elif self.text.startswith("$'", self.i):
                out.append(self._ansi())
            else:
                part = self._one(False)
                out.append(VAR + part if part.startswith(VAR) else part)
        return "".join(out)

    def _list(self) -> str:
        """`(a b)` of `A=(a b)`: each word with an `END` before it."""
        self.i += 1
        words = []
        while self.i < len(self.text) and self.text[self.i] != ")":
            if self.text[self.i] == "#":
                stop = self.text.find("\n", self.i)
                self.i = len(self.text) if stop < 0 else stop
            elif self.text[self.i] in WORD_ENDS:
                self.i += 1
            else:
                words.append(END + self._word())
        self.i += 1
        return "".join(words) or END

    def _quoted(self, quote: str | None) -> str:
        """Up to `quote`, or to the end: only `$`, a backtick and `\\` mean anything."""
        out = []
        while self.i < len(self.text):
            if self.text[self.i] == quote:
                self.i += 1
                break
            out.append(self._one(True))
        return "".join(out)

    def _one(self, quoted: bool) -> str:
        text, i = self.text, self.i
        if text[i] == "\\":
            self.i += 2
            after = text[i + 1 : i + 2]
            ends = ("\\", "$", "`", "\n") + (() if self.body else ('"',))
            kept = quoted and after not in ends
            return "\\" + after if kept else after.replace("\n", "")
        if text[i] == "`":
            return self._backticks()
        if text.startswith("${", i):
            braces = self._braces(quoted)
            if braces:
                return braces
        if text.startswith("$(", i):
            sums = ARITHMETIC.match(text, i)
            if sums is None:
                return self._substitution(i + 2)
            self.i = sums.end()
            return sums[0]
        name = NAME.match(text, i)
        if name:
            self.i = name.end()
            return VAR + (name[1] or name[2] or name[3]) + END
        self.i += 1
        return text[i]

    def _braces(self, quoted: bool) -> str:
        """`${...}` as one mark; its `$(...)` run too. Empty: it does not end."""
        i = self.i
        stop = 0 if self.open else closing(self.text, i, quoted)
        if not stop:
            self.open = True
            return ""
        self.i, name = stop, self.text[i + 1 : stop]
        if "$(" in name or "`" in name:
            body = Reader(name)
            body._quoted(None)
            self.now.inner += body.now.inner
        return VAR + (name[1:-1] if NAME.fullmatch("$" + name) else name) + END

    def _backticks(self) -> str:
        body = TICKS.match(self.text, self.i)
        text = re.sub(r"\\([`$\\])", r"\1", body[1])  # one more shell reads it
        self.now.inner.append(Reader(text).read())
        self.i = body.end() + 1
        return f"{VAR}({len(self.now.inner) - 1}){END}"

    def _ansi(self) -> str:
        body = ANSI.match(self.text, self.i + 2)
        self.i = body.end() + 1

        def plain(m: re.Match) -> str:
            if m[5]:
                return ESCAPES.get(m[5], m[5])
            # octal, of which the shell keeps one byte, or hexadecimal
            code = int(m[4], 8) & 0xFF if m[4] else int(m[1] or m[2] or m[3], 16)
            # `?`: a text cannot hold it, or this reader keeps it for itself
            held = code > 0x10FFFF or 0xD800 <= code < 0xE000
            return "?" if held or chr(code) in VAR + END else chr(code)

        # the shell ends the text at a null character
        return CODES.sub(plain, body[0]).partition("\0")[0]


def commands(text: str) -> list[Command]:
    return Reader(re.sub(f"[{VAR}{END}]", "", text)).read()
