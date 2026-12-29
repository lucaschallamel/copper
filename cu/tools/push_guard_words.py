"""The push guard's reading of words: which one is git, a shell, a wrapper, a glob."""

from __future__ import annotations

import fnmatch
import re

SHELL_RUNNERS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "busybox", "eval"}
SHELL_RUNNERS |= {"ssh"}  # the remote shell runs its text
GLOB_CHARS = re.compile(r"[*?\[]")
BRACKET = re.compile(r"\[[!^]?\]?(?:\[([:.=])[^\]]+\1\]|[^\]])*\]")
CLASSED = re.compile(r"\[[!^]?\]?[^\[\]]*(?:\[([:.=])[^\]]+\1\][^\[\]]*)+\]")
WINDOWS_EXE = re.compile(r"\.(?:exe|cmd|bat|com)$")  # S4 #2: `git.exe`
# BUG-424 F24: a definition gives a reader's name to another program. A quoted text is
# cut to its first word, so a pattern such as 'cat() {' defines nothing.
QUOTED = re.compile(r"\\.|'([^']*)'|\"((?:[^\"\\]|\\.)*)\"", re.DOTALL)
PUNCTUATION = re.compile(r"([;&|(){}\n])")
ALIASED = re.compile(r"\balias\s([^;&|\n]*)")
TABLE = re.compile(r"\b(?:functions|aliases|BASH_ALIASES)\[([^]\s]{0,64})\]")


def name_of(words: list[str]) -> str:
    return words[0].rsplit("/", 1)[-1] if words else ""


def spells_git(word: str) -> bool:
    """git by any name the shell runs it by, `=git` too, never a bare `*`."""
    return glob_git(word) or (_is_git(word) and not GLOB_CHARS.search(word))


def globs(pattern: str) -> set[str]:
    """The pattern as Python reads it, and as a shell does: `[^x]` is `[!x]`, and a
    bracket that holds a class such as `[:alpha:]` may be any one (BUG-428 G10)."""
    return {pattern, CLASSED.sub("?", pattern).replace("[^", "[!")}


def _is_git(word: str) -> bool:
    name = WINDOWS_EXE.sub("", word.rsplit("/", 1)[-1].lower())  # `GIT`, `git.exe`
    name = name[1:] if name.startswith("=") else name  # zsh: `=git` is git's path
    if name == "git":
        return True
    if not GLOB_CHARS.search(name):
        return False
    # no letter outside its brackets, `[^"]*`: a regex in a text, not a program's name
    ways = globs(name) if re.search(r"\w", BRACKET.sub("", name)) else {name}
    return any(fnmatch.fnmatchcase("git", p) for p in ways)  # `g?t`


def glob_git(word: str) -> bool:
    """A glob that spells git (`g?t`, `/usr/bin/g[i]t`), never a bare `*`."""
    name = word.rsplit("/", 1)[-1]
    spelt = GLOB_CHARS.search(name) and re.search(r"[A-Za-z]", name)
    return bool(spelt) and _is_git(name)


def _first_word(quoted: re.Match) -> str:
    if quoted[0][0] == "\\":  # an escaped quote opens nothing
        return quoted[0]
    text = quoted[1] or quoted[2] or ""
    if re.search(
        r"^[^{(].*[;&|\n]", text, re.DOTALL
    ):  # `alias grep='grep x f; env'` runs two (S4 #7)
        return "several"
    return (text.split() or [""])[0]


def redefines(text: str, names: set[str]) -> set[str]:
    """Those of `names` that `text` gives to a function or an alias, so each is not
    the program it says any more (BUG-424 F24). `alias ls='ls -G'` keeps it."""
    plain = QUOTED.sub(_first_word, text)
    plain = re.sub(r"\\\n|[\\'\"]", "", plain)
    # one pass over the pieces: a pattern that looks back took a minute on long text
    pieces = [w for w in PUNCTUATION.split(plain) if w.strip()]
    given = [m[1] for m in TABLE.finditer(plain)]
    for i, piece in enumerate(pieces):
        after = "".join(pieces[i + 1 : i + 4])
        if after in ("(){", "()("):  # `cat() {..}`; zsh: `a cat() {..}` names both
            given.append(piece)
        elif after[:1] == "{" and "function" in piece.split():
            given.append(piece)
        elif after[:2] == "()" and re.match(r"\s+[\w/$]", after[2:]):
            said = [w for w in piece.split() if w != "function"]
            given += said if len(said) == 1 else []  # zsh: `cat() env x`
    pairs = [w.partition("=") for m in ALIASED.finditer(plain) for w in m[1].split()]
    given += [n for n, eq, to in pairs if eq and name_of([to]) != n]
    return names & {w for words in given for w in words.split()}


def _long(name: str, options: set[str]) -> bool:
    """`name` is one of `options` or an abbreviation git accepts (`--al`)."""
    return (
        len(name) > 2
        and name.startswith("--")
        and any(o.startswith(name) for o in options)
    )


CONFIG_VALUE = {"-f", "--file", "--blob", "--type", "--default", "--comment"}


def reads_config(rest: list[str], reads: set[str]) -> bool:
    """One of `reads` stands before the key: git takes any word after it as a value, so
    `git config core.hooksPath x --get` writes (measured, BUG-428 G11)."""
    for before, word in zip(["", *rest], rest):
        if before in CONFIG_VALUE or _long(before, CONFIG_VALUE):  # `--fil`
            continue
        if word in reads:
            return True
        if not word.startswith("-"):
            return False
    return False


def read_options(
    args: list[str], short: str, long: dict[str, str]
) -> dict[str, list[str]]:
    """The arguments as git reads them. Under "": those that are no option. Under each
    option that takes a value, its values: a letter of `short` by itself, one of `long`
    by the name it has there."""
    found: dict[str, list[str]] = {"": []}
    i = 0
    while i < len(args):
        arg, i = args[i], i + 1
        if arg == "--":
            found[""] += args[i:]
            break
        if arg == "-" or not arg.startswith("-"):
            found[""].append(arg)
            continue
        key, value = _option(arg, short, long)
        if key and value is None:
            value, i = "".join(args[i : i + 1]), i + 1
        if key:
            found.setdefault(key, []).append(value)
    return found


def _option(arg: str, short: str, long: dict[str, str]) -> tuple[str, str | None]:
    """The option of `arg` that takes a value, and that value; None: the next word."""
    if arg.startswith("--"):
        name, joined, value = arg.partition("=")
        full = next((o for o in sorted(long) if _long(name, {o})), "")
        return long.get(full, ""), value if joined else None
    for at, letter in enumerate(arg):
        if at and letter in short:
            return letter, arg[at + 1 :] or None
    return "", None
