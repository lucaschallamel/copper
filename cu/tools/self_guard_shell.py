"""The shell words behind the cu self guard (TD-208): splits, readers, paths. Stdlib."""

from __future__ import annotations

import glob
import os
import re
import shlex
from fnmatch import fnmatch
from functools import lru_cache
from itertools import islice
from pathlib import Path
from typing import NamedTuple

PLUGIN_WORDS = {"plugin", "plugins"}
PLUGIN_OFF = {"disable", "uninstall", "remove", "rm"}
CU_KEY = re.compile(r"^cu(@.+)?$")
EVERY = re.compile(r"--all|-[A-Za-z]*a[A-Za-z]*")  # `disable -a`: every plugin
UNKNOWN = re.compile(r"[$`{}*?\[]")  # the shell fills these in after the guard looks
NOT_RUN = re.compile(UNKNOWN.pattern + "|guard_inst", re.I)  # `{cp,a,b}`, installer
GLOB = re.compile(r"[*?\[]")
VARIABLE = re.compile(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})")
BRACES = re.compile(r"\{[^{}]*(,|\.\.)[^{}]*\}")  # `{a,b}`, `{1..3}`; never `{}`
SCOPE = {"-s", "--scope"}  # `plugin disable -s user <name>`: a value, not the name
GIT_RUNS = ("-O", "--open-files-in-pager")  # `git grep -O<cmd>` runs <cmd> (S4 re #2)
REDIRECT = re.compile(r"[<>&]*>[<>&|]*")
MESSAGE = re.compile(r"-[A-Za-z]*m|--message")  # `-m`, `-am`: the next word is text
MESSAGED = {"commit", "tag", "merge", "stash", "notes"}  # git verbs whose -m is text
LAUNCHERS = {"env", "timeout", "nice", "nohup", "sudo", "exec", "command", "time"}
LAUNCHERS |= {"uvx", "npx", "pipx", "poetry", "uv", "run", "xargs"}  # `uv run python`
ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
READERS = {"cat", "head", "tail", "less", "more", "grep", "egrep", "jq", "wc"}
READERS |= {"diff", "ls", "stat", "cd", "pushd"}
LESS_LOG = re.compile(r"--log|-[A-Za-z]*o", re.I)  # `-o f`, `--log-file=f` (BUG-424)
TRACES = re.compile(r"GIT_TRACE\w*=")  # git writes to the file it names (BUG-424 S5)
KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "}"}
KEYWORDS |= {"done", "fi", "esac"}
MOVES = {"cd", "pushd"}  # `walk` follows them: later words resolve from there
# an inline program may assemble a path from parts (S5 #3): judged on its whole text
INTERPRETERS = {"python", "python3", "node", "perl", "ruby", "php", "deno", "bun"}
INTERPRETERS |= {"pwsh", "powershell", "osascript", "lua", "Rscript"}
GIT_READS = {"diff", "log", "show", "status", "blame", "add", "commit", "ls-files"}
GIT_READS |= {"grep"}  # none writes the file it names (add and commit write .git)
SED_E = {"-e", "--expression"}
SED_SAFE = {"--quiet", "--silent", "--regexp-extended", "--separate", "--posix", *SED_E}
SED_SAFE |= {"--unbuffered", "--null-data", "--debug", "--sandbox"}  # print only
SED_WRITES = re.compile(r"[wWe]")  # sed `w file`, `e cmd`: judged, never a reader


SUBSTITUTION = re.compile(r"\$\(((?:[^()]|\([^()]*\))*)\)|`([^`]*)`")


class End(NamedTuple):
    """How a command ends. True when a `cd` in it may not last (for `walk`); the rest
    says where it runs, for `reached`: how deep in parentheses, and the least deep
    since the command before."""

    may_not_last: bool
    token: str
    depth: int
    least: int

    def __bool__(self) -> bool:
        return self.may_not_last


def lex(command: str) -> list[tuple[list[str], End]]:
    """Words per command, split at ; & | ( ) and newlines (coarse, by design), each
    with whether a `cd` in it may not last: inside parentheses, or before `|`, `&`
    or `||` (S7 delta #5: a `cd x && ...` lasts, a pipe later in the line does not
    change that). A git commit message is dropped as text, but the substitutions in
    it (`$(...)`, backticks) still run, so they are judged as commands (S7 #4)."""
    lexer = shlex.shlex(
        command.replace("\n", " ; "), posix=True, punctuation_chars=True
    )
    lexer.whitespace_split = True
    found, words, depth, start, least = [], [], 0, 0, 0
    for token in lexer:
        if not re.fullmatch(r"[;&|()]+", token):
            words.append(token)
            continue
        loose = token in ("|", "&", "||", "|&") or start > 0
        found.append((words, End(loose, token, start, least)))
        least = start if words else least
        for c in token:
            depth += (c == "(") - (c == ")")
            least = min(least, max(depth, 0))
        words, start = [], max(depth, 0)
    found.append((words, End(start > 0, "", start, least)))
    out = []
    for seg, end in found:
        kept, inner = _drop_message(seg)
        out += [(kept, end)] if kept else []
        apart = End(False, ";", end.depth + 1, end.depth)
        out += [(w, apart) for text in inner for w, _ in lex(text) if w]
    return out


def _drop_message(seg: list[str]) -> tuple[list[str], list[str]]:
    git = [w for w in seg if not w.startswith("-")][:3]  # run-6 #12: git only
    if not (git and Path(git[0]).name == "git" and MESSAGED & set(git)):
        return seg, []
    drop = {i + 1 for i, w in enumerate(seg) if MESSAGE.fullmatch(w)}
    texts = [seg[i] for i in drop if i < len(seg)]
    texts += [w for w in seg if w.startswith("--message=")]
    kept = [w for i, w in enumerate(seg) if i not in drop and w not in texts]
    inner = [m[0] or m[1] for t in texts for m in SUBSTITUTION.findall(t)]
    return kept, [t for t in inner if not re.match(r"\s*cat\s*<<", t)]  # a heredoc


def split_segments(command: str) -> list[list[str]]:
    return [words for words, _ in lex(command)]


def _command(words: list[str]) -> list[str]:
    return [w for w in words if not ASSIGNMENT.match(w)]


def launched(words: list[str]) -> list[str]:
    """The command a segment runs, past assignments and launchers (run-7 #5, #12)."""
    rest = _command(words)
    while rest and (
        Path(rest[0]).name in LAUNCHERS
        or rest[0].startswith("-")
        or re.fullmatch(r"\d+(\.\d+)?[smhd]?", rest[0])
    ):
        rest = rest[1:]
    return rest


def reads_only(words: list[str]) -> bool:
    if any(REDIRECT.fullmatch(w) for w in words) or "tee" in words:
        return False
    if any(w.startswith(("--output", "--pre")) for w in words):  # S4 #1: they write
        return False
    if any(TRACES.match(w) for w in words):
        return False
    rest = _command(words)
    head = Path(rest[0]).name if rest else ""
    if head == "sed":
        return _sed_reads(rest[1:])
    if head == "git":
        if any(w.startswith(GIT_RUNS) for w in rest):
            return False
        verbs = [w for w in rest[1:] if not w.startswith("-")]
        return bool(verbs) and verbs[0] in GIT_READS
    if head in ("less", "more") and any(LESS_LOG.match(w) for w in rest[1:]):
        return False
    return head in READERS


def _sed_reads(args: list[str]) -> bool:
    """`sed` prints only: safe options (no `-i` in a cluster, no `-f`, no joined
    `-e`) and no `w`/`e` command in its script (S4 #3)."""
    taken = {i + 1 for i, a in enumerate(args) if a in SED_E}  # the -e scripts
    opts = [a for i, a in enumerate(args) if a.startswith("-") and i not in taken]
    if any(not (re.fullmatch(r"-[nErsuz]+", a) or a in SED_SAFE) for a in opts):
        return False
    scripts = [args[i] for i in taken if i < len(args)]
    scripts = scripts or [a for a in args if not a.startswith("-")][:1]
    unseen = any(
        UNKNOWN.search(s) for s in scripts
    )  # `"$X"`: filled in later (S4 re #2)
    return (
        bool(scripts) and not unseen and not any(SED_WRITES.search(s) for s in scripts)
    )


def run_positions(words: list[str]) -> set[int]:
    """The program: run there, not written (BUG-419 AC2); never a folder or an option's
    value (`env -C <dir>`: S4 #4). Not an interpreter's script: `LUA_INIT`, `PERL5OPT`
    and the like run code that writes it (S5 delta 3)."""
    at = 0  # as `launched`, on the words: a later `A=1` must not shift the index
    while at < len(words) and (
        ASSIGNMENT.match(words[at])
        or Path(words[at]).name in LAUNCHERS
        or words[at].startswith("-")
        or re.fullmatch(r"\d+(\.\d+)?[smhd]?", words[at])
    ):
        at += 1
    if at >= len(words) or (at and words[at - 1].startswith("-")):
        return set()
    word = words[at]
    unsafe = NOT_RUN.search(word) or os.path.isdir(os.path.expanduser(word))
    return set() if unsafe else {at}


def plugin_off(words: list[str], markets: set[str]) -> bool:
    """A `plugin` command that may disable or re-point cu, whatever runs it
    (`claude`, `$(which claude)`, a versioned binary, `node cli.js`: run-6 #10)."""
    rest = _command(words)
    at = [i for i, w in enumerate(rest) if w in PLUGIN_WORDS]
    claude = any(Path(w).name in ("claude", "claude-code") for w in rest)
    if not at:
        return claude and "xargs" in words  # S7 #8: xargs supplies the whole verb
    named = any(Path(w).name in ("claude", "claude-code") for w in rest[: at[0]])
    hidden = at[0] == 0 or any(UNKNOWN.search(w) for w in rest[: at[0]])
    tail = rest[at[0] + 1 :]
    if (named or hidden) and any(UNKNOWN.search(w) for w in tail):
        return True  # a verb or name the shell fills in later may be a disable (S4 #8)
    verb = next((w for w in tail if not w.startswith("-")), "")
    if not verb and "xargs" in words:
        return (
            True  # the verb comes from stdin: `echo disable cu | xargs claude plugin`
        )
    if verb == "marketplace":
        sub = [w for w in tail[1:] if not w.startswith("-")]
        if sub[:1] == ["add"]:
            return True  # a marketplace added may replace cu's source (run-5)
        return sub[:1] in (["remove"], ["rm"], ["update"]) and any(
            w in markets for w in sub
        )
    if verb in ("install", "update", "i"):  # run-6 #14: cu re-sourced or updated
        return any(CU_KEY.match(w) for w in tail)
    if verb not in PLUGIN_OFF:
        return False
    after = tail[tail.index(verb) + 1 :]
    values = {i + 1 for i, w in enumerate(after) if w in SCOPE}
    names = [
        w for i, w in enumerate(after) if i not in values and not w.startswith("-")
    ]
    if not names or "xargs" in words:
        return True  # the name comes from stdin or elsewhere (S4 re #3)
    return any(CU_KEY.match(w) or EVERY.fullmatch(w) for w in after)


def _forms(paths: set[Path], cwd: str) -> set[str]:
    """How a command may name each path: absolute, relative, and every tail of two
    parts or more (`hooks/pre-push`); never a bare one-part tail (S4 re #10)."""
    forms = set()
    for path in paths:
        parts = path.parts
        tails = {"/".join(parts[i:]) for i in range(1, len(parts) - 1)}
        forms |= {str(path), os.path.relpath(path, cwd)} | tails
    return forms


def names_path(word: str, paths: set[Path], cwd: str, deep: bool = True) -> bool:
    """`deep`: the path itself, or text holding it (`sed -i x .git/hooks/pre-push`);
    otherwise only the path itself (a folder: `rm -rf .husky`, not `.husky/x`)."""
    forms, bare = _forms(paths, cwd), os.path.expanduser(word.rstrip("/"))  # run-6 #13
    if bare in forms or (deep and any(f in word for f in forms if "/" in f)):
        return True
    pattern = BRACES.sub("*", bare)  # braces as a glob (S4 re #9); `{}` is text
    if GLOB.search(pattern) and re.sub(r"[*?/\[\]]", "", pattern):  # never bare `*`
        return any(fnmatch(f, pattern) for f in forms)
    try:
        return same(Path(cwd, os.path.expanduser(bare)).resolve(), paths)
    except (OSError, ValueError):
        return False


def same(path: Path, paths: set[Path]) -> bool:
    """`path` is one of `paths`, in any case where the file system may (run-5 #8)."""
    if path in paths:
        return True
    if os.name == "nt" or os.uname().sysname == "Darwin":
        return str(path).casefold() in {str(p).casefold() for p in paths}
    return False


COPIERS = {"cp", "mv", "rsync", "ln", "install", "ditto", "rclone"}


def copies_over(words: list[str], homes: set[Path], cwd: str) -> bool:
    """A copy or move of a `.claude` folder (also through a glob or braces) onto a
    settings home or the folder that holds one (S7 delta #6: `cp -r x/.claude ~`;
    `cp -r templates/.claude out/` passes)."""
    rest = launched(words)
    if not rest or Path(rest[0]).name not in COPIERS:
        return False
    args = [w for w in rest[1:] if not w.startswith("-")]
    target = next((rest[i + 1] for i, w in enumerate(rest[:-1]) if w == "-t"), None)
    sources, dest = (args, target) if target else (args[:-1], args[-1] if args else "")

    def named(w: str) -> bool:
        base = BRACES.sub("*", os.path.basename(w.rstrip("/")))
        return (
            fnmatch(".claude", base.casefold())
            if GLOB.search(base)
            else base.casefold() == ".claude"
        )

    if not any(named(w) for w in sources):
        return False
    place = Path(cwd, os.path.expanduser(dest)).resolve()
    return place in homes or place in {h.parent for h in homes}


def inline_program(words: list[str]) -> str:
    """The text of a segment that runs an interpreter, or "" when it does not."""
    rest = launched(words)  # `env python3 -c ...`, `uv run python ...` (run-6 #11)
    head = Path(rest[0]).name if rest else ""
    named = re.sub(r"\d+(\.\d+)*$", "", head) in INTERPRETERS  # python3.12
    return " ".join(rest).lower() if named else ""


def assigned(segments: list[list[str]]) -> str:
    """Every value the command assigns to a shell variable (`h=.git/hooks`)."""
    return " ".join(
        w.partition("=")[2] for s in segments for w in s if ASSIGNMENT.match(w)
    )


def walk(segments: list[list[str]], cwd: str, transient: list[bool] | None = None):
    """Each command with the folder it runs in: a `cd` or `pushd` earlier in the
    same command moves it (S4 re2 #1); a folder the guard cannot know is None: a
    name the shell fills in, `cd -`, `popd`, a folder that does not exist, or a `cd`
    that may not last (`transient`, from `lex`: run-6 #15, S7 delta #5)."""
    here: str | None = cwd
    for i, words in enumerate(segments):
        yield words, here
        rest = _command(words)
        head = rest[0] if rest else ""
        if head in MOVES:
            target = _target(rest)
            known = here is not None and not UNKNOWN.search(target) and target != "-"
            moved = Path(here or ".", os.path.expanduser(target)).resolve()
            lasts = not (transient and i < len(transient) and transient[i])
            here = str(moved) if known and moved.is_dir() and lasts else None
        elif head == "popd":
            here = None
        elif head == "eval" and re.search(r"\b(cd|pushd|popd)\b", " ".join(rest)):
            here = None  # `eval "cd x"` moves this shell


def _target(rest: list[str]) -> str:
    """The folder word of a `cd`: `-` is the folder before, not an option."""
    args = [w for w in rest[1:] if w == "-" or not w.startswith("-")]
    return args[0] if args else "~"


def _filled(text: str, here: str, given: dict[str, str]) -> str:
    """Variables filled in: the call's own, `$PWD`, `$HOME` and where the settings live,
    nothing else from outside the call."""
    config = os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"
    known = {"HOME": "~", "CLAUDE_CONFIG_DIR": config, **given, "PWD": here}
    return VARIABLE.sub(lambda m: known.get(m[1] or m[2], m[0]), text)


def _spelt_out(target: str, here: str, given: dict[str, str]) -> str:
    """Variables filled in and the first of each `{a,b}`: macOS's bash 3.2 follows the
    first folder a `cd` is given."""
    target = _filled(target, here, given)
    for _ in range(4):
        target = re.sub(r"\{([^{},]*),[^{}]*\}", r"\1", target)
    return os.path.expanduser(target)


def _goes_to(typed: str, here: str, given: dict[str, str]) -> str | None:
    """The one folder a `cd` with this target leads to now, else None."""
    target = _spelt_out(typed, here, given)
    if not GLOB.search(target):
        moved = Path(here, target)
        return str(moved.resolve()) if moved.is_dir() else None
    if len(GLOB.findall(target)) > 8 or typed.count("/") > 8:
        return None  # shortcut: a deep pattern would search the disk; not followed
    pattern = os.path.join(glob.escape(here), target.rstrip("/"), "")
    folders = list(islice(glob.iglob(pattern), 2))
    return str(Path(folders[0]).resolve()) if len(folders) == 1 else None


def reached(segments: list[list[str]], cwd: str, ends: list[End]) -> list:
    """Each command with the folder it runs in when every `cd` works, read as a shell
    does: a `cd` in parentheses lasts until they close, one before `|` or `&` moves
    nothing after it, one before `||` lasts. `walk` gives None there. Judged as well as
    `walk`, never instead (BUG-424 D7)."""
    out, stack, given, before = [], [cwd], {}, cwd
    for words, end in zip(segments, ends):
        del stack[end.least + 1 :]
        stack += [stack[-1]] * (end.depth + 1 - len(stack))
        here = stack[-1]
        out.append((words, here))
        for name, _, value in (w.partition("=") for w in words if ASSIGNMENT.match(w)):
            given[name] = _filled(value, here, given)
        rest = words
        while rest and (rest[0] in KEYWORDS or rest[0] in ("builtin", "command")):
            rest = rest[1:]
        rest = _command(rest)
        if rest[:1] == ["popd"]:
            stack[-1] = cwd
        elif rest and rest[0] in MOVES and end.token not in ("|", "|&", "&"):
            typed = _target(rest)
            to = before if typed == "-" else _goes_to(typed, here, given)
            stack[-1], before = to or here, here
    return out


@lru_cache(maxsize=4)
def call_facts(command: str) -> tuple[frozenset[tuple[str, ...]], bool]:
    """Writers and whether text runs (`$(..)`, `<(..)`), once per call (S5)."""
    found = frozenset(tuple(w) for w, _ in lex(command) if not reads_only(w))
    return found, re.search(r"[$`]|[<>]\(", command) is not None
