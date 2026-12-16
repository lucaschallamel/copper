"""PreToolUse push guard: refuse a Bash `git push` to main or master (TD-206).

Core's plugin only, fed by `bin/cu-rules push-guard`; a refusal is exit 2, reason on
stderr. Command text only: a guard, not a guarantee (ADR-053 D14). It refuses what it
cannot resolve (D2), decides an error on the text (D5) and has no off-switch (AC3).
"""

from __future__ import annotations

import functools
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

PROTECTED = ("main", "master")
GIT_TIMEOUT = 5  # seconds per git call; the hook entry allows 15 (D5)
RUN = {"capture_output": True, "text": True, "timeout": GIT_TIMEOUT, "check": False}
RUN["errors"] = "surrogateescape"  # a non-UTF-8 config byte is text, not a crash (S4)
SHELL_TOOLS = {"Bash", "Monitor", "PowerShell"}  # host tools that run a command (S5)
PUSHY = re.compile(r"git|push|send-pack")  # a command without any is never judged
MAY_PUSH = re.compile(r"git\b.*\b(push|send-pack)\b", re.DOTALL)
PUSH_WORD = re.compile(r"\bpush\b|send-pack|\$")  # after git: push, or `$SUB`
QUOTED_HASH = re.compile(r"""['"\\]#""")  # a `#` the shell keeps as text: '#x', \#x
HEREDOC = re.compile(  # `cat <<'EOF'`: the word before `<<`, the delimiter, the body
    r"(\S*)\s*<<-?\s*(['\"]?)(\w+)\2(?![\w'\"])[^\n]*\n(.*?)\n\s*\3[ \t]*(?=\n|$)",
    re.S,
)
HEREDOC_OP = re.compile(r"(?<!<)<<(?!<)")  # every heredoc, read or not (S5 audit)
DASHED = re.compile(r"git-(push|send-pack|http-push)")  # git-core's `git-push`
OPERATOR_CHARS = re.compile(r"[;&|()]+")
OPERATOR = re.compile(r";;|&&|\|\||\|&|[;&|()]")
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
REDIRECT = re.compile(r"^\d*[<>&]*[<>][<>&|]*$")
SEPARATORS = {";", ";;", "&", "&&", "|", "||", "|&", "(", ")"}
KEYWORDS = {"{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while"}
KEYWORDS |= {"until", "for", "case", "esac", "select", "function"}
WRAPPERS = {"command", "exec", "nice", "nohup", "time", "builtin", "sudo", "env"}
WRAPPER_VALUE = {"-n", "-u", "-g", "--user", "--group"}
CHDIR = {"-C", "--chdir", "-D", "--chdir-dir"}  # env -C, sudo -D: a new directory
GIT_PLACE = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR")  # anywhere: like git -C
# Allow-list (S5): a segment naming git and push passes only as a judged push, a
# non-push git command, or one of these, which only print, search or file a PR text.
READERS = {"echo", "printf", "grep", "egrep", "fgrep", "ag", "ack", "cat"}
READERS |= {"head", "tail", "wc", "sort", "uniq", "cut", "tr", "less", "more", "jq"}
GH_READS = {
    "pr",
    "issue",
    "release",
    "search",
    "browse",
}  # not `gh alias`: runs sh (BUG-419)
EXPANDERS = {"eval", "xargs", "source", "."}  # re-read or extend the git words
ELSEWHERE = re.compile(r"\b(cd|pushd)\b|\s(-C|-D|--git-dir|--work-tree|--chdir)\b")
ARITHMETIC = re.compile(r"\(\([^()]*\)\)")
FUNSUB = re.compile(r"\$\{[\s|]")
UNSEEN = re.compile(r"[${}*?\[]")  # filled in by the shell after the guard looks
OUTSIDE_CONFIG = re.compile(r"GIT_CONFIG|--config-env|include(if)?\.", re.IGNORECASE)
# TD-209 S4: HOME or XDG_CONFIG_HOME set in the command moves the global config
HOMES = r"\b(?:HOME|XDG_CONFIG_HOME)\b"
SETS_HOME = re.compile(
    rf"{HOMES}\+?=|\$\{{(?:HOME|XDG_CONFIG_HOME):?=|\b(?:read|export|declare|typeset|"
    rf"local|readonly|printf|mapfile|readarray|unset|for)\b[^;&|\n]*(?<![\w${{]){HOMES}"
)
GIT_WORD = re.compile(r"(?:^|[\s;&|(`'\"])(?:\S*/)?git(?=[\s;&|)`'\"]|$)")
GIT_VALUE = {"-c", "--namespace", "--exec-path", "--config-env", "--attr-source"}
GIT_MOVE = {"-C", "--git-dir", "--work-tree"}
GIT_FLAGS = {"-p", "--paginate", "-P", "--no-pager", "--bare", "--no-replace-objects"}
GIT_FLAGS |= {"--literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs"}
GIT_FLAGS |= {"--icase-pathspecs", "--no-optional-locks", "--no-advice"}
PLUMBING_PUSH = {"send-pack", "http-push"}  # update remote refs without `push`
REF_PLACES = (">", "git-dir", "GIT_DIR", ".git")  # where a ref file may be written
CREATE_FLAGS = {"-b", "-B", "-c", "-C", "--create", "--force-create", "--orphan"}
REF_WRITERS = {"symbolic-ref", "update-ref"}  # can point a branch name at main
REMOTE_WRITES = {"add", "set-url", "rename", "set-head", "set-branches"}
PUSH_VALUE = {"--push-option", "--receive-pack", "--exec", "--recurse-submodules"}
PUSH_EVERY = {"--all", "--mirror", "--branches"}
PUSH_NONE = {"--help", "-h", "--dry-run", "-n"}  # nothing is pushed
SHORT_VALUE = re.compile(r"-[^-=]*o")  # `-o`, `-fo`: o takes the next word
CONFIG_ROUTES = ("push.", "remote.", "branch.")  # -c keys that reroute a push
ROUTE_KEYS = (*CONFIG_ROUTES, "alias.", "include")  # a `git config` write that does too
# Git commands that keep the branch, upstream and push routing; any other earlier in the
# command makes a later bare or HEAD push unresolvable (S7).
GIT_KEEPS = {"status", "log", "diff", "show", "rev-parse", "ls-files", "grep", "blame"}
GIT_KEEPS |= {"fetch", "pull", "add", "commit", "stash", "tag", "rm", "mv", "restore"}
GIT_KEEPS |= {"merge", "revert", "cherry-pick", "apply", "describe", "reflog", "push"}
ALIAS_DEPTH = 10  # alias chains followed before refusing (git stops loops itself)
ALIAS_PUSH = {"!", "push", *PLUMBING_PUSH}  # an alias write naming one is refused
# TD-209 S4: non-push git commands that only file or read text; any other git command
# whose arguments name git push may run them (`rebase --exec`, `bisect run`,
# `submodule foreach`, `fetch --upload-pack`) and is refused.
TEXT_SUBS = {"commit", "tag", "notes", "log", "show", "shortlog", "stash", "merge"}
TEXT_SUBS |= {"revert", "cherry-pick", "status", "diff", "blame", "add", "rm", "mv"}
TEXT_SUBS |= {"restore", "describe", "rev-parse", "ls-files", "grep", "config"}
SECTION_MOVES = {"--rename-section", "--copy-section", "rename-section", "copy-section"}
# BUG-419 AC8: commit's short options that take a value end a cluster (`-mn`: m="n");
# `-S[<key>]` and `-u[<mode>]` take only a joined value, never the next word (S4 #6)
COMMIT_VALUE, COMMIT_JOINED = set("mFcCt"), set("uS")
SKIPPERS = ("push", "commit", "merge", "rebase", "am", "pull")  # each: --no-verify
SKIPS_HOOKS = "`--no-verify` skips the git hooks, the cu pre-push guard among them"
UNRESOLVED = "its destination cannot be determined"
MARK = "'git push'"  # left where hidden text named git push, so it still counts
RULE = (
    "Critical Safety Rule 2 and Rule 07 Control 4: never push directly to main or "
    "master. Push a feature branch by name (git push -u origin <branch>) and open a "
    "pull request."
)


class Refused(Exception):
    """The command may push to a protected branch; the message says why."""


def _git(args: list[str], cwd: str | None) -> str | None:
    done = subprocess.run(["git", *args], cwd=cwd, **RUN)
    return done.stdout.strip() if done.returncode == 0 else None


def _heredocs(command: str, count: bool) -> str:
    """Drop a heredoc body fed to a reader; refuse one naming git push fed elsewhere."""

    def drop(m: re.Match) -> str:
        name = re.sub(r"^\W+", "", m.group(1)).rsplit("/", 1)[-1]
        if name not in READERS and MAY_PUSH.search(m.group(4)):
            raise Refused(f"{UNRESOLVED} (a heredoc naming git push feeds `{name}`)")
        opening = m.group(0)[: m.start(4) - m.start(0)].rstrip("\n")
        return opening + (" " + MARK if MAY_PUSH.search(m.group(4)) else "")

    text, read = HEREDOC.subn(drop, command)
    operators = HEREDOC_OP.findall(ARITHMETIC.sub("", command))  # not `$((1<<2))`
    unread = count and read != len(operators)
    if unread and MAY_PUSH.search(command):
        raise Refused(f"{UNRESOLVED} (a heredoc it cannot read)")  # `<<\A` (S5 audit)
    return text


def _lift(command: str) -> tuple[str, list[str]]:
    """The command with each `$(...)` or backtick span as `$SUB`, and the spans."""
    outer, inner, i = [], [], 0
    while i < len(command):
        tick = command[i] == "`"
        if not (tick or command.startswith("$(", i)):
            outer.append(command[i])
            i += 1
            continue
        j, depth = i + (1 if tick else 2), 1
        while j < len(command) and depth:
            if tick:
                depth -= command[j] == "`"
            else:
                depth += {"(": 1, ")": -1}.get(command[j], 0)
            j += 1
        inner.append(command[i + (1 if tick else 2) : j - (0 if depth else 1)])
        outer.append(MARK if MAY_PUSH.search(inner[-1]) else "$SUB")
        i = j
    return "".join(outer), inner


def _operators(token: str) -> list[str]:
    """shlex lexes `);` or `)&&` as one token: split it into the separators."""
    if token in SEPARATORS or not OPERATOR_CHARS.fullmatch(token):
        return [token]
    return OPERATOR.findall(token)


def _fed(words: list[str], raw: list[str], piped: bool, state: dict) -> bool:
    """An expander reads its git words from a pipe, a file, a here-string (S5 audit)."""
    from_file = any(t.startswith("<") for t in raw) or {"-a", "--arg-file"} & set(words)
    return (piped and state["said"]) or (from_file and state["names_push"])


def _renamed(token: str) -> bool:
    """`exec -agit-push git`, `env --argv0=git-push git`: git run as another name."""
    found = DASHED.search(token)
    return found is not None and not DASHED.fullmatch(token.rsplit("/", 1)[-1])


def _segments(command: str) -> list[tuple[list[str], list[str], bool]]:
    """Per simple command: its words, all its tokens and whether a pipe feeds it."""
    text = command.replace("\\\n", "").replace("\n", " ; ")  # continuations first
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ""  # `fix#12` is a word in bash
    segments, words, raw, comment, piped = [], [], [], False, False
    tokens, i = [p for t in lexer for p in _operators(t)], 0
    while i < len(tokens):
        token = tokens[i]
        if token in SEPARATORS:
            segments.append((words, raw, piped))
            words, raw, comment, piped = [], [], False, token in ("|", "|&")
            i += 1
            continue
        dashed = DASHED.fullmatch(token.rsplit("/", 1)[-1])
        parts = ["git", dashed.group(1)] if dashed else [token]
        raw += parts
        if comment or token.startswith("#"):  # quotes are gone: '#1' looks the same,
            comment = True  # so the allow-list below still sees the hidden words
        elif REDIRECT.match(token):
            if words and words[-1].isdigit():
                words.pop()  # `2>/dev/null` lexes as `2`, `>`: the 2 is no argument
            i += 1  # the target goes with the operator
        else:
            words += parts
        i += 1
    return [s for s in [*segments, (words, raw, piped)] if s[1]]


def _mentions(raw: list[str]) -> bool:
    """`git` (or `$SUB`) then a word naming push, or a spaced string naming both."""
    names = [w.rsplit("/", 1)[-1] for w in raw]
    at = next((i for i, n in enumerate(names) if n == "git" or "$" in n), None)
    if at is not None and PUSH_WORD.search(" ".join(raw[at + 1 :])):
        return True  # a `$SUB push ...` may be git: the shell decides
    return any(" " in t and MAY_PUSH.search(t) for t in raw)


def _is_git(word: str) -> bool:
    return word.rsplit("/", 1)[-1] == "git"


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


def _git_head(words: list[str]) -> tuple[int, dict]:
    """Where the git subcommand is, and where git looks (`-C`, `--git-dir`)."""
    head = {"moved": False, "chdirs": [], "lost": None, "unknown": False}
    i = 1
    while i < len(words) and words[i].startswith("-"):
        name, joined = words[i].split("=")[0], "=" in words[i]
        takes = (name in GIT_VALUE or name in GIT_MOVE) and not joined
        value = words[i + 1] if takes and i + 1 < len(words) else ""
        key = value.lower()
        routes = key.startswith(CONFIG_ROUTES) and "push" in words[i + 2 :]
        if name == "-c" and (routes or key.startswith("alias.")):  # an alias can push
            raise Refused(f"{UNRESOLVED} (a `-c` setting changes where it pushes)")
        if name == "-c" and MAY_PUSH.search(value):  # `core.editor=git push ...`
            raise Refused(f"{UNRESOLVED} (a `-c` command names git push)")
        if name == "-C" and takes:
            head["chdirs"].append(value)
        elif name in GIT_MOVE:
            head["lost"] = "git is pointed at another repository"
        head["unknown"] |= name not in GIT_VALUE | GIT_MOVE | GIT_FLAGS
        head["moved"] |= name in GIT_MOVE
        i += 2 if takes else 1
    return i, head


def _git_args(words: list[str]) -> tuple[list[str], dict] | None:
    """Arguments after `push`, and where git looks; None if not a push."""
    i, head = _git_head(words)
    sub = words[i] if i < len(words) else ""
    if sub == "push":
        return words[i + 1 :], head
    if sub in PLUMBING_PUSH:
        raise Refused(f"{UNRESOLVED} (`git {sub}` updates remote refs directly)")
    if not sub or UNSEEN.search(sub):  # cut short, or `git $SUB`
        raise Refused(f"{UNRESOLVED} (the git command is not visible)")
    if head["unknown"] and "push" in words[i:]:  # `--attr-source HEAD push` (S5 audit)
        raise Refused(f"{UNRESOLVED} (a git option it does not know)")
    return None


def _reads(words: list[str]) -> bool:
    """Only prints, searches or files PR text; `gh` only for its text subcommands."""
    name = words[0].rsplit("/", 1)[-1] if words else ""
    return name in READERS or (name == "gh" and len(words) > 1 and words[1] in GH_READS)


@functools.lru_cache(maxsize=None)  # noqa: UP033 (functools.cache needs 3.9; 3.8+)
def _builtins() -> frozenset:
    """Git's builtins, which an alias of the same name never replaces (TD-209), less
    the deprecated ones (`whatchanged`), which an alias does replace (git help config;
    S5)."""
    names = []
    for kind in ("builtins", "deprecated"):
        try:
            done = subprocess.run(["git", f"--list-cmds={kind}"], **RUN)
        except (OSError, subprocess.SubprocessError):
            return frozenset()  # an alias is then resolved anyway: the safe side
        if done.returncode != 0:
            return frozenset()
        names.append(set(done.stdout.split()))
    return frozenset(names[0] - names[1])


def _corrects(raw: list[str], dirs) -> bool:
    """git runs a misspelt command as the nearest one (`psuh`): help.autocorrect."""
    if any("autocorrect" in w.lower() for w in raw):  # `-c`, GIT_CONFIG_* (S5)
        return True
    off = {None, "", "0", "false", "no", "off", "never", "show"}
    return any(_git(["config", "help.autocorrect"], d) not in off for d in dirs)


@functools.lru_cache(maxsize=None)  # noqa: UP033 (functools.cache needs 3.9; 3.8+)
def _installed() -> frozenset:
    """Git's commands and the `git-<sub>` programs on PATH; empty if git cannot say."""
    try:
        done = subprocess.run(["git", "--list-cmds=main,others"], **RUN)
    except (OSError, subprocess.SubprocessError):
        return frozenset()  # then an unknown subcommand is refused: the safe side
    return frozenset(done.stdout.split()) if done.returncode == 0 else frozenset()


def _alias(name: str, cwd: str | None) -> str | None:
    """The alias git runs for `git <name>` from `cwd`: `alias.<name>` (any case) or
    `[alias "<name>"] command` (exact bytes, S5); None if unset; refused when both
    are set and differ, or on error."""
    plain, sub = _alias_table(cwd)
    values = {v for v in (plain.get(name.lower()), sub.get(name)) if v is not None}
    if len(values) > 1:
        raise Refused(f"{UNRESOLVED} (`{name}` is defined as two aliases)")
    return values.pop() if values else None


def _alias_sub(value: str) -> str:
    """The git subcommand an alias value runs (`!` for a shell alias)."""
    if value.startswith("!"):
        return "!"
    try:
        words = ["git", *shlex.split(value)]
    except ValueError:
        raise Refused(f"{UNRESOLVED} (an alias it cannot read)") from None
    i, _ = _git_head(words)  # an alias may carry git options (`-p log`)
    return words[i] if i < len(words) else ""


def _expand(words: list[str], raw: list[str], start: int, state: dict):
    """A git alias call as git runs it: (words, raw, None or a `!` alias's body and
    the directories it runs in). TD-209."""
    for _ in range(ALIAS_DEPTH):
        i, head = _git_head(words[start:])
        at = start + i
        sub = words[at] if at < len(words) else ""
        if sub and UNSEEN.search(sub):  # `git ?` becomes an alias after we look (S4)
            raise Refused(f"{UNRESOLVED} (the git command is not visible)")
        if not sub or sub.startswith("-") or sub == "push":
            return words, raw, None
        if sub in PLUMBING_PUSH or sub in _builtins():
            return words, raw, None
        dirs, lost = _places(state["dirs"], head["chdirs"])
        if state["lost"] or head["lost"] or lost:  # GIT_DIR, --git-dir, -C "$D" (S4)
            raise Refused(f"{UNRESOLVED} (`git {sub}` may be an alias elsewhere)")
        values = {_alias(sub, d) for d in dirs}
        if values == {None} and sub not in _installed() and _corrects(raw, dirs):
            raise Refused(f"{UNRESOLVED} (git may autocorrect `{sub}`: BUG-419 S5)")
        if values == {None}:
            return words, raw, None  # an external `git-<sub>`, or git's own error
        if len(values) > 1:
            raise Refused(f"{UNRESOLVED} (an alias that differs between directories)")
        (value,) = values
        if value.startswith("!"):  # git runs it with the call's words appended
            body = " ".join([value[1:], shlex.join(words[at + 1 :])])
            return words, raw, (body, dirs)
        _alias_sub(value)  # unreadable quoting is refused
        expansion = shlex.split(value)
        words = [*words[:at], *expansion, *words[at + 1 :]]
        raw = [*raw, *expansion]  # the alias words count as named, as typed ones do
    raise Refused(f"{UNRESOLVED} (an alias chain longer than {ALIAS_DEPTH})")


@functools.lru_cache(maxsize=None)  # noqa: UP033 (3.8); cleared per judge() call
def _alias_table(cwd: str | None) -> tuple[dict, dict]:
    """Every alias git sees from `cwd`: `alias.<name>` keyed lower-case, and the
    subsection form `[alias "<name>"] command` keyed by its exact name (git 2.48+,
    S5). One read for both; refused on error."""
    args = ["git", "config", "--null", "--get-regexp", r"^alias\."]
    try:
        done = subprocess.run(args, cwd=cwd, **RUN)
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is not None and done.returncode == 1:  # none set
        return {}, {}
    if done is None or done.returncode != 0:
        raise Refused(f"{UNRESOLVED} (an alias it could not read)")
    plain, sub = {}, {}
    for entry in done.stdout.split("\0"):
        key, _, value = entry.partition("\n")
        rest = key[len("alias.") :]
        if not entry or not key.startswith("alias."):
            continue
        if "." not in rest:
            plain[rest.lower()] = value
        elif rest.rsplit(".", 1)[1].lower() == "command":  # git lower-cases the key
            sub[rest.rsplit(".", 1)[0]] = value
    return plain, sub


def _pushing(cwd: str | None) -> set[str]:
    """Names of the aliases that may push: a chain ending in push or plumbing, a value
    naming git push or another pushing alias (`rebase --exec 'git p ...'`, S5), an
    unreadable value, or a `!` body naming git (TD-209 indirect calls). Builtin names
    are kept: `git Log` runs `alias.log`, git's builtin lookup is case-sensitive (S5).
    Only a name that appears in the command counts, so an unreadable alias elsewhere
    refuses nothing (S4)."""
    plain, sub = _alias_table(cwd)
    table = {**plain, **sub}
    found: set = set()
    while True:  # to a fixpoint: an alias naming a pushing alias pushes too
        before = len(found)
        for name in table:
            if name not in found and _alias_pushes(name, table, found):
                found.add(name)
        if len(found) == before:
            return found


def _alias_pushes(name: str, table: dict, found: set) -> bool:
    value, seen = table[name], {name}
    while True:
        if _names_alias(value, found):
            return True
        if value.startswith("!"):  # S5 re-review: `!git log` does not push
            return re.search(r"\b(push|send-pack|http-push)\b", value) is not None
        if MAY_PUSH.search(value) or MAY_PUSH.search(_unquoted(value)):  # S4, S5
            return True
        try:
            sub = _alias_sub(value)
        except Refused:  # unreadable: counted, so its name is never waved through
            return True
        if sub in ALIAS_PUSH:
            return True
        nxt = table.get(sub, table.get(sub.lower()))
        if sub in _builtins() or nxt is None or sub in seen:
            return False
        seen.add(sub)
        value = nxt


def _unquoted(value: str) -> str:
    """The words git reads from an alias value (`'g''it push'` is `git push`)."""
    try:
        return " ".join(shlex.split(value))
    except ValueError:
        return value


ALIAS_WORD = r"(?<![\w./-]){}(?![\w./-])"


def _names_alias(text: str, names: set) -> bool:
    """`text` calls one of the aliases `names` (`git [-opts] <name>`), as a command
    git runs for you would (`rebase --exec 'git p ...'`, S5)."""
    for name in names:
        call = r"\bgit(?:\s+-\S+)*\s+(" + ALIAS_WORD.format(re.escape(name)) + ")"
        if any(m.group(1) not in _builtins() for m in re.finditer(call, text, re.I)):
            return True
    return False


def _alias_spots(text: str, name: str) -> list:
    """Where `name` appears as a word, in any case; the exact spelling of a builtin
    runs the builtin, so that spot is not an alias call."""
    found = re.finditer(ALIAS_WORD.format(re.escape(name)), text, re.I)
    return [m for m in found if m.group(0) not in _builtins()]


def _judge_indirect(command: str, cwd: str | None) -> None:
    """An alias reached through text git reads later (`xargs git`, `bash -c`, `<(`):
    judge the command again with each pushing alias name written as `git push`, so
    every text check that refuses a hidden push refuses it too."""
    names = [n for n in _pushing(cwd) if _alias_spots(command, n)]
    if not names:
        return
    text = command  # each name becomes `git push`: no quotes, so any quoting holds
    for name in names:
        for m in reversed(_alias_spots(text, name)):
            text = text[: m.start()] + "git push" + text[m.end() :]
    try:
        judge_command(text, cwd)
    except Refused:
        raise
    except Exception:  # D5: a rewrite it cannot read is no pass
        raise Refused(f"{UNRESOLVED} (an alias call it cannot read)") from None


def _long(name: str, options: set[str]) -> bool:
    """`name` is one of `options` or an abbreviation git accepts (`--al`)."""
    return (
        len(name) > 2
        and name.startswith("--")
        and any(o.startswith(name) for o in options)
    )


def _judge_no_verify(words: list[str]) -> None:
    """`git push|commit|merge|rebase --no-verify` (or commit's `-n`) bypasses the hooks
    (BUG-419 AC8, Rule 07 Control 4). Elsewhere `-n` is `--dry-run` or `--no-stat`."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        name = words[i].split("=")[0]
        takes = name in GIT_VALUE | GIT_MOVE and "=" not in words[i]
        i += 2 if takes else 1
    sub, args = (words[i], words[i + 1 :]) if i < len(words) else ("", [])
    if sub not in SKIPPERS:
        return
    skip = False  # any word, `--` and option values included (S4 re #3: `-m --`)
    for arg in args:
        if skip:
            skip = False
            continue
        name = arg.split("=")[0]
        if len(name) >= 6 and "--no-verify".startswith(name):  # `--no-v` on (am: S4 r3)
            raise Refused(SKIPS_HOOKS)
        if sub == "commit" and re.fullmatch(r"-[A-Za-z]+", arg):
            for k, letter in enumerate(arg[1:]):
                if letter == "n":
                    raise Refused(SKIPS_HOOKS)
                if letter in COMMIT_JOINED:  # the rest of the cluster is its value
                    break
                if letter in COMMIT_VALUE:  # the rest, or the next word, is its value
                    skip = k == len(arg) - 2
                    break


def _parse_push(args: list[str]) -> list[str] | None:
    """Remote, then refspecs; None for `--help` or `--dry-run` in option position."""
    positionals, i = [], 0
    while i < len(args):
        arg = args[i]
        name = arg.split("=", 1)[0]
        if arg == "--":
            return positionals + args[i + 1 :]
        if _long(name, PUSH_EVERY):
            raise Refused(f"`{arg}` pushes every branch, main included")
        if _long(name, {"--repo"}):
            raise Refused(f"{UNRESOLVED} (`--repo` names the remote)")
        if arg in PUSH_NONE:
            return None
        if (_long(name, PUSH_VALUE) and "=" not in arg) or SHORT_VALUE.fullmatch(arg):
            i += 1  # its value is never an option or a refspec
        elif not arg.startswith("-"):
            positionals.append(arg)
        i += 1
    return positionals


def _remotes(cwd: str | None) -> set[str]:
    return set((_git(["remote"], cwd) or "").split())


def _protected(remote: str | None, cwd: str | None) -> set[str]:
    """Lower-cased: a remote on a case-insensitive filesystem takes `MAIN` as main.
    Every remote's default branch counts, whichever remote or URL is named: two remotes
    can share a URL, and only one may have its HEAD recorded (S5 audit)."""
    names = set(PROTECTED)
    for name in _remotes(cwd):
        prefix = f"refs/remotes/{name}/"  # full name: `--short` misleads (S5 audit)
        default = _git(["symbolic-ref", f"{prefix}HEAD"], cwd)
        if default and default.startswith(prefix):
            names.add(default[len(prefix) :])
    return {n.lower() for n in names}


def _routed(remote: str | None, cwd: str | None) -> str | None:  # push or mirror
    if not remote:
        return None
    # pre-config remotes: `git remote` does not list them, `git push` still reads them
    for legacy in (f"remotes/{remote}", f"branches/{remote}"):
        path = _git(["rev-parse", "--git-path", legacy], cwd)
        if path and Path(cwd or ".", path).exists():
            return f"{legacy} file"
    if remote not in _remotes(cwd):
        return None
    push = _git(["config", "--get-all", f"remote.{remote}.push"], cwd)
    return push or _git(["config", "--get", f"remote.{remote}.mirror"], cwd)


def _strip(name: str) -> str:
    for prefix in ("refs/heads/", "heads/"):  # git reads `heads/main` as the branch
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def _source(src: str, cwd: str | None, ctx: dict) -> str:
    """The ref git pushes for a refspec with no destination: what `src` resolves to."""
    if ctx["refs"]:
        raise Refused(f"{UNRESOLVED} (a ref was repointed earlier in the command)")
    full = _git(["rev-parse", "--symbolic-full-name", src], cwd) or ""
    if src in ("HEAD", "@") and (ctx["moved"] or not full.startswith("refs/heads/")):
        raise Refused(f"{UNRESOLVED} (HEAD is not a branch here)")
    if not full:  # not there yet: made by this command, or git refuses it
        if _strip(src) in ctx["created"]:  # `git checkout -b x && git push -u origin x`
            return _strip(src)
        if any(mark in ctx["text"] for mark in REF_PLACES):  # S7 F2
            raise Refused(f"{UNRESOLVED} (`{src}` may be written as a ref first)")
        return _strip(src)
    if full.startswith("refs/tags/"):
        return full  # a tag is no branch
    if not full.startswith("refs/heads/"):
        raise Refused(f"{UNRESOLVED} (`{src}` is not a branch here)")
    return full[len("refs/heads/") :]  # a symbolic ref counts as its target


def _destination(spec: str, cwd: str | None, ctx: dict) -> str:
    dst = spec.lstrip("+")
    if ":" not in dst:
        return _source(dst, cwd, ctx)
    src, dst = dst.split(":", 1)
    if not dst and not src:  # `:` and `+:` push every matching branch
        raise Refused("`:` pushes every matching branch, main included")
    if not dst or dst in ("HEAD", "@"):
        return _source(dst or src, cwd, ctx)
    return _strip(dst)


def _owner(target: str, cwd: str | None) -> str | None:
    """The configured remote whose tracking refs hold `target` (names may hold `/`)."""
    owners = [r for r in _remotes(cwd) if target.startswith(f"refs/remotes/{r}/")]
    return max(owners, key=len) if owners else None


def _judge_bare(remote: str | None, cwd: str | None, moved: bool) -> None:
    if moved:
        raise Refused(f"{UNRESOLVED} (a bare push after a directory change)")
    if _git(["config", "push.default"], cwd) == "matching":
        raise Refused("push.default is `matching`, which pushes main too")
    target = _git(["rev-parse", "--symbolic-full-name", "@{push}"], cwd) or ""
    push_remote = _owner(target, cwd)
    if push_remote is None:
        raise Refused(f"{UNRESOLVED} (no push destination is configured)")
    if remote and remote != push_remote:
        raise Refused(f"{UNRESOLVED} (a bare push to a remote other than its own)")
    if _routed(push_remote, cwd):
        raise Refused(f"{UNRESOLVED} (remote.{push_remote}.push or mirror is set)")
    # Every name git may push to: the tracking ref's, the branch's own, its upstream's;
    # a fetch refspec can rename the tracking ref (S5 audit).
    current = _source("HEAD", cwd, {"refs": False, "moved": False})
    merge = _git(["config", f"branch.{current}.merge"], cwd) or ""
    names = {target[len(f"refs/remotes/{push_remote}/") :], current, _strip(merge)}
    protected = _protected(push_remote, cwd)
    for branch in sorted(n for n in names if n.lower() in protected):
        named = branch if branch.lower() in PROTECTED else "the remote's default branch"
        raise Refused(f"it pushes to {named}")  # never echo a repo's own name


def _judge_push(args: list[str], ctx: dict) -> None:
    positionals = _parse_push(args)
    if positionals is None:
        return
    if any(UNSEEN.search(p) for p in positionals):  # filled in after we look
        raise Refused(f"{UNRESOLVED} (the shell fills in the remote or branch)")
    if ctx["lost"]:
        raise Refused(f"{UNRESOLVED} ({ctx['lost']})")
    remote, specs = (positionals[0], positionals[1:]) if positionals else (None, [])
    if not specs:
        _judge_bare(remote, ctx["dirs"][0], ctx["moved"])
        return
    for cwd in ctx["dirs"]:  # every repository the push may run in (S5 audit)
        if _routed(remote, cwd):
            raise Refused(f"{UNRESOLVED} (remote.{remote}.push or mirror is set)")
        protected = _protected(remote, cwd)
        for spec in specs:
            dst = _destination(spec, cwd, ctx)
            if dst.lower() in protected:
                raise Refused(f"it pushes to {dst}")


def _places(
    dirs: list, targets: list[str], home_set: bool = False
) -> tuple[list, str | None]:
    """The directories `cd` or `git -C` may lead to from each of `dirs`."""
    for target in targets:
        if UNSEEN.search(target) or target == "-":
            return dirs, "a directory the shell fills in"
        if target.startswith("~") and home_set:  # `HOME=x; cd ~` (S7 F4)
            return dirs, "HOME is changed in the command"
        try:
            found = {Path(d or Path.cwd()) / Path(target).expanduser() for d in dirs}
        except RuntimeError:  # `~nosuchuser` (S4): no such home
            return dirs, "a home directory that does not exist"
        if len(found) > 64:  # S5 audit: candidates multiply with each target
            return dirs, "too many directories to follow"
        dirs = sorted(str(d) for d in found if d.is_dir())
        if not dirs:
            return dirs, "a directory that does not exist yet"
    return dirs, None


def _track(words: list[str], state: dict) -> None:
    """What a git command changes for the segments after it (S7)."""
    i, _ = _git_head(words)
    sub, rest = (words[i] if i < len(words) else ""), words[i + 1 :]
    pushes = sub == "push" or sub in PLUMBING_PUSH or (sub and sub not in _builtins())
    if state["rerouted"] and pushes:  # S5: a later push or alias call, not every git
        raise Refused(f"{UNRESOLVED} (git config changed push routing earlier)")
    runs = sub not in TEXT_SUBS or (sub == "grep" and _runs_pager(rest))
    if runs and _names_alias(" ".join(rest), _pushing(state["dirs"][0])):  # S5
        raise Refused(f"{UNRESOLVED} (`git {sub}` may run a pushing alias)")
    keys = [j for j, w in enumerate(rest) if w.lower().startswith("alias.")]
    for j in keys if sub == "config" else []:  # TD-209 decision 3; every key (S5)
        if j + 1 < len(rest) and _alias_sub(rest[j + 1]) in ALIAS_PUSH:
            raise Refused(f"{UNRESOLVED} (it writes an alias that pushes)")
    # S4 F2: `--rename-section x alias` makes an alias no `alias.` write names
    if sub == "config" and SECTION_MOVES & set(rest):
        if any(w.lower() == "alias" or w.lower().startswith("alias.") for w in rest):
            raise Refused(f"{UNRESOLVED} (it moves a config section into alias)")
    if sub == "config" and any(MAY_PUSH.search(w) for w in rest):  # core.editor too
        raise Refused(f"{UNRESOLVED} (it writes a config value that names git push)")
    if sub == "config" and _config_write(rest, ROUTE_KEYS):
        state["rerouted"] = True  # `git config alias.p push`, `push.default matching`
    elif sub == "remote" and REMOTE_WRITES & set(rest):
        state["rerouted"] = True  # `git remote set-url --push origin ...`
    elif sub not in GIT_KEEPS:
        state["moved"] = True  # `git checkout main && git push`
    state["refs"] |= (
        sub in REF_WRITERS
    )  # `git symbolic-ref refs/heads/x refs/heads/main`
    if sub == "branch":
        state["created"] |= {w for w in rest if not w.startswith("-")}
    for flag, name in zip(rest, rest[1:]):  # checkout -b, switch -c, worktree add -b
        if sub != "branch" and flag in CREATE_FLAGS:
            state["created"].add(name)


CONFIG_READS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"}
CONFIG_READS |= {"get", "list", "--show-origin", "--show-scope", "--name-only"}


def _config_write(rest: list[str], keys: tuple) -> bool:
    """`git config` arguments that set a key starting with one of `keys`: a key
    followed by a value, not a read (`--get remote.origin.url`, S5 re-review)."""
    if CONFIG_READS & set(rest):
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


def _judge_mention(words: list[str], raw: list[str], start, state) -> None:
    """A non-reader segment naming git and push: allowed only if understood."""
    before = {w.rsplit("/", 1)[-1] for w in words[: start or 0]}
    if start is None or before & EXPANDERS:
        raise Refused(f"{UNRESOLVED} (a command it cannot read names git push)")
    found = _git_args(words[start:])
    if found is None and start == 0:
        i, _ = _git_head(words)
        sub, args = (words[i] if i < len(words) else ""), words[i + 1 :]
        runs = sub not in TEXT_SUBS or (sub == "grep" and _runs_pager(args))
        if runs and MAY_PUSH.search(" ".join(args)):  # S4 F1: `rebase --exec`
            raise Refused(
                f"{UNRESOLVED} (`git {sub}` may run a command naming git push)"
            )
        return  # a visible git command that only files text: `commit -m "#12 push"`
    if found is None:
        raise Refused(f"{UNRESOLVED} (git behind a command it cannot read)")
    if state["hidden"] and any(w[:1] == "#" for w in raw):
        raise Refused(f"{UNRESOLVED} (a quoted `#` hides part of the push)")
    args, head = found
    dirs, lost = _places(state["dirs"], head["chdirs"])
    moved = state["moved"] or head["moved"] or start > 0
    lost = state["lost"] or head["lost"] or lost
    ctx = {"dirs": dirs, "moved": moved, "lost": lost, "refs": state["refs"]}
    _judge_push(args, {**ctx, "text": state["text"], "created": state["created"]})


def _start(cwd: str | None, outer: str, inherited: dict) -> dict:
    """The state before the first segment."""
    lost = inherited["lost"]
    if any(name in outer for name in GIT_PLACE):  # `export GIT_DIR=` too
        lost = "GIT_DIR or GIT_WORK_TREE points git elsewhere"
    return {
        "dirs": [cwd],
        "moved": inherited["moved"] or lost is not None,
        "lost": lost,
        "hidden": QUOTED_HASH.search(outer) is not None,
        "fed": False,
        "said": False,  # an earlier segment's text names push
        "names_push": re.search(r"\bpush\b|send-pack", outer) is not None,
        "rerouted": False,
        "refs": inherited["refs"],
        "text": outer,
        "created": set(),
    }


def _inherit(outer: str, inherited: dict) -> dict:
    """A `$(...)` may run after any outer segment: what it must assume (S5 audit)."""
    lost = "a push in a command substitution after a directory change"
    return {
        "moved": True,  # no bare or HEAD push: the branch may have changed
        "lost": inherited["lost"] or (lost if ELSEWHERE.search(outer) else None),
        "refs": inherited["refs"] or any(w in outer for w in REF_WRITERS),
    }


def judge_command(command: str, cwd: str | None, inherited: dict | None = None) -> None:
    """Raise Refused unless every segment naming git and push is understood as safe."""
    if OUTSIDE_CONFIG.search(command) and re.search(r"\bgit\b", command):
        raise Refused(f"{UNRESOLVED} (git config set from the environment or a file)")
    if SETS_HOME.search(command) and GIT_WORD.search(command):
        raise Refused(f"{UNRESOLVED} (HOME or XDG_CONFIG_HOME is set: another config)")
    if MAY_PUSH.search(command) and ("<(" in command or ">(" in command):
        raise Refused(f"{UNRESOLVED} (a process substitution with git push in it)")
    if MAY_PUSH.search(command) and FUNSUB.search(command):  # bash 5.3 `${ cmd; }`
        raise Refused(f"{UNRESOLVED} (a `${{ ...; }}` runs in this shell: S7 F3)")
    # heredoc bodies are all in the top-level text; a span holds only their openings
    outer, inner = _lift(_heredocs(command, count=inherited is None))
    inherited = inherited or {"moved": False, "lost": None, "refs": False}
    for span in inner:  # `echo "$(git push origin main)"` runs that push too
        judge_command(span, cwd, _inherit(outer, inherited))
    state = _start(cwd, outer, inherited)
    for words, raw, piped in _segments(outer):
        assigned = [w.split("=", 1)[1] for w in words if ASSIGNMENT.match(w)]
        if any(MAY_PUSH.search(v) for v in assigned):  # `GIT_EDITOR="git push ..."`
            raise Refused(
                f"{UNRESOLVED} (a variable set in the command names git push)"
            )
        # S5 re-review: another user's global config, as with `HOME=`
        as_other = {w.rsplit("/", 1)[-1] for w in words} & {"sudo", "doas", "runuser"}
        # unwrapped first: `builtin cd`, `if cd x; then`, `{ cd x; }` (S5 audit)
        words, wrapper_moved = _unwrap(words)
        if words and words[0] in ("cd", "pushd"):
            state["moved"] = True
            if "CDPATH" in outer:
                state["lost"] = "CDPATH changes where `cd` goes"
            target = [w for w in words[1:] if not w.startswith("-") or w == "-"]
            home = "HOME=" in outer  # the shell's `~`, not the guard's
            dirs, lost = _places(state["dirs"], target[:1] or ["~"], home)
            state["dirs"] = sorted(
                set(state["dirs"]) | set(dirs)
            )  # a subshell undoes it
            state["lost"] = state["lost"] or lost
            continue
        start = next((i for i, w in enumerate(words) if _is_git(w)), None)
        reader = _reads(words)  # S4: grep git *
        if start is not None and not reader:  # TD-209: an alias call is what it runs
            moved = "a wrapper changes the directory" if wrapper_moved else None
            moved = moved or ("git runs as another user" if as_other else None)
            alias_state = {**state, "lost": state["lost"] or moved}  # `env -C` (S4)
            words, raw, shell = _expand(words, raw, start, alias_state)
            if shell is not None:
                kept = {k: state[k] for k in ("moved", "lost", "refs")}
                body, dirs = shell
                for here in dirs:  # git runs a `!` alias from the top level (S4 F6)
                    top = _git(["rev-parse", "--show-toplevel"], here) or here
                    judge_command(body, top, kept)
                state["moved"] = True  # its body may change the branch
                continue
        if start is not None and not reader:
            _judge_no_verify(words[start:])
        name = words[0].rsplit("/", 1)[-1] if words else ""
        mentions, carried = _mentions(raw), piped and state["fed"]
        if carried and not _reads(words):
            raise Refused(f"{UNRESOLVED} (text naming git push is piped onward)")
        state["fed"] = (mentions and _reads(words)) or carried
        if name in EXPANDERS and start is not None and _fed(words, raw, piped, state):
            raise Refused(f"{UNRESOLVED} (`{name}` runs git with words fed to it)")
        if start is not None and any(_renamed(t) for t in raw):
            raise Refused(f"{UNRESOLVED} (git started under another name)")
        state["said"] |= any(PUSH_WORD.search(t) and "$" not in t for t in raw)
        if mentions and not _reads(words):
            moved = "a wrapper changes the directory" if wrapper_moved else None
            _judge_mention(words, raw, start, {**state, "lost": state["lost"] or moved})
        if start is not None:
            _track(words[start:], state)


def judge(raw: str) -> str | None:
    """The refusal reason for one hook input, or None to let the call run."""
    command = None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("tool_name") not in SHELL_TOOLS:
            return None
        command = (data.get("tool_input") or {}).get("command")
        if not isinstance(command, str) or not PUSHY.search(command):
            return None
        _alias_table.cache_clear()  # config may change between calls
        judge_command(command, data.get("cwd") or None)
        _judge_indirect(command, data.get("cwd") or None)
        return None
    except Refused as refused:
        return str(refused)
    except Exception:  # D5 (a): never let a broken guard wave a push through
        # the command alone once read: a folder named git/push-x must not refuse `ls`
        text = command if isinstance(command, str) else raw
        # TD-209 S4: an alias names no push, so any text naming git counts, as the
        # launchers' own pre-filter does
        may_push = MAY_PUSH.search(text) or "git" in text  # `\git` too (S5)
        return "the guard could not check this command" if may_push else None


def main() -> int:
    reason = judge(sys.stdin.read())
    if reason is None:
        return 0
    what = "a git hook bypass" if reason == SKIPS_HOOKS else "`git push`"  # S4 #9
    print(f"cu push guard: refused {what}: {reason}. {RULE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
