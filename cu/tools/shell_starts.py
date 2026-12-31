"""What a program starts: the texts that a shell, `ssh` or `trap` runs, and the programs
that `xargs`, `parallel` and `find -exec` start (US-427)."""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field

from shell_state import WAYS, State
from shell_wrappers import name_of, options, unwrap

REAL_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish", "csh", "tcsh"}
SHELLS = REAL_SHELLS | {"su", "script", "powershell", "pwsh", "cmd"}  # `-c <text>` too
RUN_WORDS = {"eval", "watch", "iex", "invoke-expression"}  # they run their words
TEXT_OPTION = re.compile(r"-[a-z]*c|--?command|//?[ck]", re.IGNORECASE)
OTHER_VALUE = {"-o", "-O", "+o", "+O", "--rcfile", "--init-file"}
SSH_VALUE = {"-p", "-i", "-l", "-o", "-J", "-F", "-L", "-R", "-D", "-b", "-c", "-E"}
SSH_VALUE |= {"-e", "-I", "-m", "-O", "-Q", "-S", "-W", "-w", "-B"}
XARGS_VALUE = {"-I", "-n", "-P", "-L", "-d", "-a", "-s", "-E", "-J", "-R", "-S"}
XARGS_VALUE |= {"--max-args", "--max-procs", "--max-chars", "--delimiter"}
XARGS_VALUE |= {"--arg-file", "--process-slot-var"}
PARALLEL_VALUE = {
    "-I",
    "-n",
    "-P",
    "-L",
    "-d",
    "-a",
    "-s",
    "-E",
    "-j",
    "-N",
    "-C",
    "-S",
}
PARALLEL_VALUE |= {"--jobs", "--max-args", "--max-procs", "--delimiter", "--arg-file"}
PARALLEL_VALUE |= {"--colsep", "--delay", "--joblog", "--load", "--nice", "--results"}
PARALLEL_VALUE |= {"--retries", "--sshlogin", "--tagstring", "--timeout", "--workdir"}
PARALLEL_VALUE |= {"--wd", "--halt", "--memfree", "--tmpdir", "--max-chars"}
FINDS = ("-exec", "-execdir", "-ok", "-okdir", "-x")
SHEBANG = re.compile(r"#!\s*(?:\S*/env\s+(?:-\S+\s+)*)?(\S+)")
LANGUAGES = {"py": "python", "js": "node", "mjs": "node", "cjs": "node", "ts": "node"}
LANGUAGES.update({"rb": "ruby", "pl": "perl", "php": "php"})


@dataclass
class Run:
    """One program start. A `$` left in a word is one the text does not explain."""

    words: list[str]
    writes: list[str]
    fed: str | None  # by a heredoc, a here-string or a pipe
    state: State
    env: dict[str, list[str]]  # the variables it sees, those before its name included
    state_here: str = ""  # the folder, kept: `state` moves on
    folders: tuple = ()  # and each one it may start in
    failed: bool = False  # a guard says so; its notes are still those of a success,
    undone: list = field(default_factory=list)  # and these those of the failure

    def __post_init__(self) -> None:
        self.state_here = self.state.here
        self.folders = tuple(self.state.folders)


def language(run: Run) -> str:
    """The interpreter of a file that the text wrote and that runs by its own name; ""
    for a shell's, or for a file not written here."""
    text = run.state.files.get(run.state.path(run.words[0]))
    if text is None:
        return ""
    named = SHEBANG.match(text)
    ending = run.words[0].rpartition(".")[2].lower()
    name = name_of(named[1]) if named else LANGUAGES.get(ending, "")
    return "" if name in SHELLS else name


def texts(run: Run) -> list[tuple[str, list[str] | None]]:
    """The texts this program runs as shell commands, each with its own `$1`, `$2`;
    None: it has none of its own."""
    name, rest = name_of(run.words[0]), run.words[1:]
    written = run.state.files.get(run.state.path(run.words[0]))
    if written is not None:  # `./f.sh`, written earlier in this text
        return [] if language(run) else [(_named(written, run.words[0]), rest)]
    if name in RUN_WORDS:
        return [(" ".join(rest[options(rest, 0, {"-n", "--interval"}) :]), None)]
    if name in ("trap", "-c", "--call"):  # `flock <file> -c <text>`, `npx -c <text>`
        return [(text, None) for text in rest[rest[:1] == ["--"] :][:1]]
    if name == "ssh":  # the host, then what its shell runs
        at = options(rest, 0, SSH_VALUE) + 1
        return [(" ".join(rest[options(rest, at, SSH_VALUE) :]), None)]
    if name in REAL_SHELLS:
        return _shell_texts(rest, run)
    return _other_texts(name, rest, run) if name in SHELLS | {"source", "."} else []


PLAIN = re.compile(r"[\w./~+-]+")
OWN_NAME = re.compile(r"\$(?:0(?!\d)|\{0\}|\{BASH_SOURCE(?:\[0\])?\}|BASH_SOURCE\b)")


def _named(text: str, name: str) -> str:
    """The text of a script, with its own name for `$0`."""
    return OWN_NAME.sub(lambda _: name, text) if PLAIN.fullmatch(name) else text


def _shell_texts(rest: list[str], run: Run) -> list:
    """`bash [options] [-c <text> | -s | <file>] [arguments]`."""
    i, letters = 0, ""
    while i < len(rest) and rest[i][:1] in ("-", "+") and len(rest[i]) > 1:
        word, i = rest[i], i + 1
        if word == "--":
            break
        if word.startswith("--"):
            i += word in OTHER_VALUE
            continue
        letters += word[1:] if word[0] == "-" else ""
        i += "o" in word or "O" in word
    if "n" in letters:  # it only checks the text
        return []
    if "c" in letters:  # the word after the text is `$0`
        own = "".join(rest[i + 1 : i + 2])
        return [(_named(text, own), rest[i + 2 :]) for text in rest[i : i + 1]]
    if "s" in letters or not rest[i:] or rest[i] == "-":
        return [(run.fed, rest[i:])] if run.fed else []
    text = run.state.files.get(run.state.path(rest[i]))
    return [(_named(text, rest[i]), rest[i + 1 :])] if text else []


def _other_texts(name: str, rest: list[str], run: Run) -> list:
    if name in SHELLS:
        if name == "cmd":  # it runs all the words after `/c`
            rest = [*rest[:1], " ".join(rest[1:])]
        for i, word in enumerate(rest):
            if TEXT_OPTION.fullmatch(word):
                return [(text, rest[i + 3 :]) for text in rest[i + 1 : i + 2]]
    at = options(rest, 0, OTHER_VALUE)
    if at >= len(rest):
        return [(run.fed, [])] if run.fed else []
    written = run.state.files.get(run.state.path(rest[at]))
    text = run.fed if rest[at] == "/dev/stdin" else written
    given = rest[at + 1 :]
    return [(text, given if given or name in SHELLS else None)] if text else []


def handed(run: Run) -> list[Run]:
    """The programs it starts, each without its wrappers."""
    found = []
    for program in _started(run):
        words = unwrap(program)[1]
        if words:
            found.append(Run(words, [], None, run.state, run.env))
    return found


def _started(run: Run) -> list[list[str]]:
    name, rest = name_of(run.words[0]), run.words[1:]
    if name in ("find", "fd"):
        at = [i for i, w in enumerate(rest) if w in FINDS]
        ends = (";", "+")  # what closes an `-exec`
        after = (rest[i + 1 :] for i in at)
        return [list(itertools.takewhile(lambda w: w not in ends, a)) for a in after]
    if name == "script":  # macOS: `script <file> <program>`
        return [rest[options(rest, 0, {"-t", "-c"}) + 1 :]]
    name = "xargs" if name == "gxargs" else name
    if name not in ("xargs", "parallel"):
        return []
    at = options(rest, 0, XARGS_VALUE if name == "xargs" else PARALLEL_VALUE)
    program = rest[at:]
    fed = _fed(rest[:at], run)
    given = _items(rest[:at], fed)
    if name == "parallel" and ":::" in program:
        given = program[program.index(":::") + 1 :]
        program = program[: program.index(":::")]
        if "{}" in program:
            return [[w.replace("{}", v) for w in program] for v in given[:WAYS]]
    mark = _mark(rest[:at])
    if mark:
        lines = fed.splitlines()[:WAYS] or [mark]
        return [[w.replace(mark, line) for w in program] for line in lines]
    return [program + given] if program else []


def _fed(given: list[str], run: Run) -> str:
    """What `xargs` reads: its input, or the file of `-a`."""
    for word, after in zip(given, [*given[1:], ""]):
        if word in ("-a", "--arg-file") or word.startswith("--arg-file="):
            name = word.partition("=")[2] or after
            return run.state.files.get(run.state.path(name)) or ""
    return run.fed or ""


def _items(given: list[str], fed: str) -> list[str]:
    """The words that `xargs` makes of its input: with `-0`, `-d` a blank ends none."""
    for word, after in zip(given, [*given[1:], ""]):
        if word == "--null" or re.fullmatch(r"-[rtpx]*0[rtpx]*", word):
            return fed.splitlines()
        own = re.match(r"-d(.*)|--delimiter(?:=(.*))?", word, re.DOTALL)
        if own:
            by = own[1] or own[2] or after
            return [
                w
                for w in fed.split({"\\n": "\n", "\\0": "\n"}.get(by, by or None))
                if w
            ]
    return fed.split()


def _mark(given: list[str]) -> str:
    """What stands for each line in the program that `xargs -I {}` starts."""
    for word, after in zip(given, [*given[1:], ""]):
        if word == "-i" or word.startswith("--replace"):
            return word.partition("=")[2] or "{}"
        if re.match(r"-[a-zA-Z]*I", word):
            return word.partition("I")[2] or after
    return ""
