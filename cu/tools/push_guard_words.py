"""The push guard's reading of words: which one is git, a shell, a wrapper, a glob."""

from __future__ import annotations

import fnmatch
import re

from push_guard_text import MAY_PUSH

SHELL_RUNNERS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "busybox", "eval"}
SHELL_RUNNERS |= {"ssh"}  # the remote shell runs its text
# whose quoted text counts for `_spells_skip` (BUG-424 S7)
TEXT_RUNNERS = SHELL_RUNNERS | {"trap", "watch", "su", "csh", "tcsh", "fish"}
PUSH_WORD = re.compile(r"\bpush\b|send-pack|\$")  # after git: push, or `$SUB`
DASHED = re.compile(r"git-(push|send-pack|http-push)")  # git-core's `git-push`
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
KEYWORDS = {"{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while"}
KEYWORDS |= {"until", "for", "case", "esac", "select", "function"}
WRAPPERS = {"command", "exec", "nice", "nohup", "time", "builtin", "sudo", "env"}
WRAPPER_VALUE = {"-n", "-u", "-g", "--user", "--group"}
CHDIR = {"-C", "--chdir", "-D", "--chdir-dir"}  # env -C, sudo -D: a new directory
# Allow-list (S5): a segment naming git and push passes only as a judged push, a
# non-push git command, or one of these, which only print, search or file a PR text.
READERS = {"echo", "printf", "grep", "egrep", "fgrep", "ag", "ack", "cat"}
READERS |= {"head", "tail", "wc", "sort", "uniq", "cut", "tr", "less", "more", "jq"}
READERS |= {"tee"}  # TD-237 S4 #9: files its input, as `cat >`
GH_READS = {
    "pr",
    "issue",
    "release",
    "search",
    "browse",
}  # not `gh alias`: runs sh (BUG-419)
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


def _fed(words: list[str], raw: list[str], piped: bool, state: dict) -> bool:
    """An expander reads its git words from a pipe, a file, a here-string (S5 audit)."""
    from_file = any(t.startswith("<") for t in raw) or {"-a", "--arg-file"} & set(words)
    return (piped and state["said"]) or (from_file and state["names_push"])


def _renamed(token: str) -> bool:
    """`exec -agit-push git`, `env --argv0=git-push git`: git run as another name."""
    found = DASHED.search(token)
    return found is not None and not DASHED.fullmatch(token.rsplit("/", 1)[-1])


def _mentions(raw: list[str]) -> bool:
    """`git` (or `$SUB`) then a word naming push, or a spaced string naming both."""
    names = [w.rsplit("/", 1)[-1] for w in raw]
    at = next((i for i, n in enumerate(names) if _is_git(n) or "$" in n), None)
    if at is not None and PUSH_WORD.search(" ".join(raw[at + 1 :])):
        return True  # a `$SUB push ...` may be git: the shell decides
    return any(" " in t and _may_push(t) for t in raw)


def _runs_text(words: list[str]) -> bool:
    """A shell, or a program that hands its text to one, is among the words."""
    return any(name_of([w]) in TEXT_RUNNERS for w in words)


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


def _names_glob_git(text: str) -> bool:
    return any(map(glob_git, re.split(r"[\s;&|()'\"`]+", text)))


def _may_push(text: str) -> bool:
    """Names git, plain or as a glob (BUG-424 F1), then a push."""
    if MAY_PUSH.search(text):
        return True
    return _names_glob_git(text) and re.search(r"\bpush\b|send-pack", text) is not None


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


def _unwrap(words: list[str]) -> tuple[list[str], bool]:
    """The command under keywords, assignments and wrappers; True if git moves."""
    moved, i = False, 0
    while i < len(words):
        word = words[i]
        if word in KEYWORDS:
            i += 1
        elif ASSIGNMENT.match(word):
            i += 1
        elif word in WRAPPERS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                moved = moved or words[i].split("=", 1)[0] in CHDIR
                takes = words[i] in WRAPPER_VALUE or words[i] in CHDIR
                # never take `git` itself as an option's value (`sudo -n git`)
                takes = takes and i + 1 < len(words) and not _is_git(words[i + 1])
                i += 2 if takes else 1
        else:
            break
    return words[i:], moved


def _reads(words: list[str]) -> bool:
    """Only prints, searches or files PR text; `gh` only for its text subcommands."""
    name = words[0].rsplit("/", 1)[-1] if words else ""
    return name in READERS or (name == "gh" and len(words) > 1 and words[1] in GH_READS)


def _long(name: str, options: set[str]) -> bool:
    """`name` is one of `options` or an abbreviation git accepts (`--al`)."""
    return (
        len(name) > 2
        and name.startswith("--")
        and any(o.startswith(name) for o in options)
    )


CONFIG_READS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"}
# not `--show-scope`: git stores the value after it (measured, BUG-428 S4)
CONFIG_READS |= {"get", "list", "--show-origin", "--name-only"}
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


def _config_write(rest: list[str], keys: tuple) -> bool:
    """`git config` arguments that set a key starting with one of `keys`: a key
    followed by a value, not a read (`--get remote.origin.url`, S5 re-review)."""
    if reads_config(rest, CONFIG_READS):
        return False
    return any(
        w.lower().startswith(keys) and j + 1 < len(rest) for j, w in enumerate(rest)
    ) or any(w in ("--unset", "--unset-all", "unset") for w in rest)


def _runs_pager(args: list[str]) -> bool:
    """`git grep -O`, `-iOvim`, `--open=x`: a command, not a search."""
    for arg in args:
        if arg == "--":
            return False
        name = arg.split("=", 1)[0]
        if not arg.startswith("--") and arg.startswith("-") and "O" in arg[1:]:
            return True  # `-O`, `-iO'cmd'`: O may close a bundle (S5 audit)
        if len(name) >= 4 and "--open-files-in-pager".startswith(name):
            return True  # git accepts `--open=`, `--op=` (S5 audit)
    return False
