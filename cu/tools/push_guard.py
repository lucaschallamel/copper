"""PreToolUse push guard: refuse a Bash `git push` to main or master (TD-206).

Core's plugin only, fed by `bin/cu-rules push-guard`; a refusal is exit 2, reason on
stderr. Command text only: a guard, not a guarantee (ADR-053 D14). It refuses what it
cannot resolve (D2), decides an error on the text (D5) and has no off-switch (AC3).
"""

from __future__ import annotations

import fnmatch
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
PUSHY = re.compile(r"(?i:git)|push|send-pack")  # a command without any is never judged
# TD-237: a hook skip with git out of sight (`$x commit -n`), and git spelt in quotes
SKIP_PUSHY = re.compile(r"no-v|commit")
QUOTE_CHARS = re.compile(r"[\"'\\]")
# text that may run a hook skip: `--no-v`, or a short-option word holding `n`
SKIP_HINT = re.compile(r"no-v|(?<![\w-])-[A-Za-z]*n")
# text that names one once quotes are gone (`git ... commit ... -n`): fails closed
# `git`, then `--no-v` after any skipper or `-..n..` after commit: found as first
# positions, as one nested lazy regex took minutes on long text (S7 delta #3)
SAID_GIT = re.compile(r"\b(?i:git)\b")
SAID_STEPS = (
    (re.compile(r"\b(?:push|commit|merge|rebase|am|pull)\b"), re.compile("--no-v")),
    (re.compile(r"\bcommit\b"), re.compile(r"(?<![\w-])-[A-Za-z]*n")),
)
# S4 r3: in text a shell runs, a skip is named within one command (`&& ls -ln` is
# another); other runners keep the wide match, as `;` may sit in a message there
SHELL_COMMAND_END = re.compile(r"[;&|\n]")
SHELL_RUNNERS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "busybox", "eval"}
SHELL_RUNNERS |= {"ssh"}  # the remote shell runs its text
# whose quoted text counts for `_spells_skip` (BUG-424 S7)
TEXT_RUNNERS = SHELL_RUNNERS | {"trap", "watch", "su", "csh", "tcsh", "fish"}
SKIP_MARK = "'git commit --no-verify'"  # left where hidden text names a hook skip
# BUG-419 AC8 values: `--no-v` on, or a short cluster holding `n` (`-n`, `-an`)
SKIP_VALUE = re.compile(r"--no-v(?:e(?:r(?:i(?:f(?:y)?)?)?)?)?|-[A-Za-z]*n[A-Za-z]*")
SKIPPER_WORD = re.compile(r"\b(?:push|commit|merge|rebase|am|pull)\b")
# a heredoc that only files text: `git commit|tag|notes ... -F -` (TD-237)
TEXT_SINK = re.compile(
    r"(?:^|[;&|(\n])\s*(?:\S*/)?(?i:git)\s+(?:-\S+\s+)*(?:commit|tag|notes)\b[^;&|\n]*$"
)
CONTINUATION = re.compile(r"(?<!\\)((?:\\\\)*)\\\n")  # an odd `\` then newline
XARGS_PIPE = re.compile(r"\|[^;&\n]*\bxargs\b")  # a pipe into xargs on any line
MAY_PUSH = re.compile(r"(?i:git)\b.*\b(push|send-pack)\b", re.DOTALL)  # `GIT`: D12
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
READERS |= {"tee"}  # TD-237 S4 #9: files its input, as `cat >`
EXEMPT = READERS | {"gh", "cd", "pushd"}  # what `judge_command` does not read as git
GH_READS = {
    "pr",
    "issue",
    "release",
    "search",
    "browse",
}  # not `gh alias`: runs sh (BUG-419)
EXPANDERS = {"eval", "xargs", "source", "."}  # re-read or extend the git words
EXPANDERS |= {"parallel"}  # GNU parallel: `parallel git push ::: main` (BUG-424 F5)
RIPGREP = re.compile(r"rg(\.exe)?")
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
GIT_WORD = re.compile(r"(?:^|[\s;&|(`'\"])(?:\S*/)?(?i:git)(?=[\s;&|)`'\"]|$)")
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
# TD-237 AC4: an option the shell builds (`--no-$(echo verify)`, `-$(echo n)`,
# `--no-verif{y,}`) may be a hook skip; the values below stay values (`-m "$(...)"`)
EXPANDS = re.compile(r"[$`{*?\[]")
SHORT_VALUES = {  # one literal: dict `|=` needs 3.9 and the guard runs on 3.8
    "commit": COMMIT_VALUE,
    "merge": set("mFsX"),
    "pull": set("mFsX"),
    "rebase": set("sXx"),
    "push": set("o"),
}
LONG_VALUES = {"--message", "--file", "--template", "--author", "--date", "--trailer"}
LONG_VALUES |= {"--reuse-message", "--reedit-message", "--fixup", "--squash"}
LONG_VALUES |= {"--cleanup", "--strategy", "--strategy-option", "--onto", "--exec"}
LONG_VALUES |= {"--into-name", "--pathspec-from-file", "--push-option", "--repo"}
LONG_VALUES |= {"--receive-pack", "--patch-format", "--resolvemsg"}
BUILT = f"{SKIPS_HOOKS} (an option the shell builds may be one)"
# TD-237 D10, the PowerShell tool: what calls a program, and arguments it builds
PS_BUILT = re.compile(r"[+(]|\$")
# S4 #1: text PowerShell builds into a command, a name or a path, whoever runs it
PS_ASSEMBLED = re.compile(
    r"""['"]\s*\+|\+\s*['"]|-join\b|\[char\]|::(?:create|concat|new)\b"""
    r"""|['"]\s*-(?:f|replace)\s|(?:^|[\s;|(])[&.]\s*[($]"""
    r"""|\$[\w:]+\$|\w\$\(|\$\(\s*['"]""",  # "$a$b", com$(...), $("mit") (S4 r2 F4)
    re.IGNORECASE,
)
GLOB_CHARS = re.compile(r"[*?\[]")
BRACE_WORD = re.compile(r"\{[^\s{}]*(?:,|\.\.)[^\s{}]*\}")  # `{gi,}t`, `{g..g}it`
TEXT_MAX = 20_000  # characters of text that runs it reads; longer naming git: refused
WINDOWS_EXE = re.compile(r"\.(?:exe|cmd|bat|com)$")  # S4 #2: `git.exe`
# a shell alias or function naming git, then a skip word: the call is git (AC4)
GIT_RENAMED = re.compile(
    r"\b(?:alias|Set-Alias|New-Alias|sal|nal)\b[^;&|\n]*\bgit\b"
    r"|\(\)\s*\{[^}]*\bgit\b|\bfunction\b[^{]*\{[^}]*\bgit\b",
    re.IGNORECASE,
)
# BUG-424 F24: a definition gives a reader's name to another program. A quoted text is
# cut to its first word, so a pattern such as 'cat() {' defines nothing.
QUOTED = re.compile(r"\\.|'([^']*)'|\"((?:[^\"\\]|\\.)*)\"", re.DOTALL)
# a comment stays; a quoted text or an escape that starts with `#` is a plain word
HASHED = re.compile(
    r"(?<![^\s;&|()])#[^\n]*|\\.|'[^']*'|\"(?:[^\"\\]|\\.)*\"", re.DOTALL
)
PUNCTUATION = re.compile(r"([;&|(){}\n])")
ALIASED = re.compile(r"\balias\s([^;&|\n]*)")
TABLE = re.compile(r"\b(?:functions|aliases|BASH_ALIASES)\[([^]\s]{0,64})\]")
UNRESOLVED = "its destination cannot be determined"
NUL_HELD = "it holds a NUL, where a shell may end the command (S7)"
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
        body, head = m.group(4), command[: m.start(0)] + m.group(1)
        seg = re.split(r"[;&|(\n]", head)[-1].split()  # its command, not `>> x`
        seg = [w for w in seg if not ASSIGNMENT.match(w)]
        cmd = seg[0].rsplit("/", 1)[-1] if seg else ""
        fed = f"git {body}" if cmd in EXPANDERS else body  # `xargs git <<EOF` (S7)
        # `sudo bash <<E`, `bash 2>&1 <<E`
        line = re.split(r"[;|(\n]|&&|(?<![<>])&(?!>)", head)[-1].split()
        runs = any(name_of([w]) in SHELL_RUNNERS for w in line)
        if (runs and _may_push(fed)) or (name not in READERS and MAY_PUSH.search(fed)):
            raise Refused(f"{UNRESOLVED} (a heredoc naming git push feeds `{name}`)")
        piped = XARGS_PIPE.search(command)
        if name in READERS and piped and MAY_PUSH.search(f"git {body}"):
            raise Refused(f"{UNRESOLVED} (a heredoc piped to xargs names git push)")
        quoted = not _runs_text(line)
        if not TEXT_SINK.search(head) and _runs_skip(fed, quoted):  # TD-237 AC3
            if cmd not in READERS:
                raise Refused(SKIPS_HOOKS)
        opening = m.group(0)[: m.start(4) - m.start(0)].rstrip("\n")
        # a glob git counts where a pipe may run what a reader prints (BUG-424 S5)
        globbed = name in READERS and _names_glob_git(body)
        marked = MAY_PUSH.search(body) or (globbed and _may_push(body))
        opening += " " + MARK if marked else ""
        skip = _says_skip(f"git {body}" if name in READERS else body)  # `| xargs git`
        skip = skip or (globbed and _runs_skip(body))
        return opening + (" " + SKIP_MARK if skip else "")

    text, read = HEREDOC.subn(drop, command)
    operators = HEREDOC_OP.findall(ARITHMETIC.sub("", command))  # not `$((1<<2))`
    unread = count and read != len(operators)
    if unread and MAY_PUSH.search(command):
        raise Refused(f"{UNRESOLVED} (a heredoc it cannot read)")  # `<<\A` (S5 audit)
    return text


# TD-237 S5 delta #1: bash reads `$'\x67it'` as `git` and `{gi,}t` as `git t`, before
# any word is judged; shlex does neither, so the outer text is rewritten first.
ANSI_ESCAPE = re.compile(
    r"\\(?:x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|([0-7]{1,3})"
    r"|c(.)|(.))",
    re.DOTALL,
)
ANSI_SIMPLE = dict(zip("abeEfnrtv", "\a\b\x1b\x1b\f\n\r\t\v"))
BRACE_SEQUENCE = re.compile(r"(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.(-?\d+))?")
BRACE_MAX = 256  # words one brace word may become; more is refused unread
WORD_END = set(" \t\n;|&()<>")
# an expansion the shell may empty: `g$()it`, `pu$@sh`, `commi${x}t` (TD-237 S5 run-22)
EXPANSION = re.compile(r"\$(?:\([^()]*\)|\{[^}]*\}|[@*#?$!0-9-]|\w+)")


def _ansi(match: re.Match) -> str:
    hexa, short, long_, octal, control, char = match.groups()
    if hexa or short or long_:
        code = int(hexa or short or long_, 16)
        if code > sys.maxunicode:  # Python 3.9 raises OverflowError (BUG-424 F30)
            raise ValueError("an escape above the last Unicode character")
        return chr(code)
    if octal:
        return chr(int(octal, 8) & 0xFF)
    if control:
        return chr(ord(control) & 31)
    return ANSI_SIMPLE.get(char, char if char in "\\'\"?" else "\\" + char)


def shell_words(text: str, braces: bool = True) -> str:
    """`text` with each `$'...'` decoded into plain quotes and, with `braces`, each
    brace word expanded, read as bash does: never inside quotes or a comment. The
    self guard reads its paths through it too. ValueError: it cannot be read."""
    expand = _braces if braces else (lambda word: [word])
    out, word, quote, i = [], [], None, 0
    while i < len(text):
        c = text[i]
        if c == "\\" and quote != "'" and text.startswith("\n", i + 1):
            i += 2  # a line continuation, gone as bash reads it (run-22)
            continue
        if quote:  # inside '...' or "...": copied as it is
            word.append(c)
            if c == "\\" and quote == '"' and i + 1 < len(text):
                word.append(text[i + 1])
                i += 1
            elif c == quote:
                quote = None
        elif c == "$" and text.startswith("$'", i):
            end = re.compile(r"(?:[^'\\]|\\.)*'", re.DOTALL).match(text, i + 2)
            if end is None:
                raise ValueError("an unclosed `$'...'`")
            body = ANSI_ESCAPE.sub(_ansi, text[i + 2 : end.end() - 1])
            body = body.split("\0", 1)[0]  # bash ends the string at a NUL (run-22)
            word.append("'" + body.replace("'", "'\\''") + "'")
            i = end.end()
            continue
        elif c == "\\" and i + 1 < len(text):
            word += [c, text[i + 1]]
            i += 1
        elif c in "'\"":
            word.append(c)
            quote = c
        elif c == "#" and not word:  # a comment runs to the end of its line
            stop = text.find("\n", i)
            stop = len(text) if stop < 0 else stop
            out.append(text[i:stop])
            i = stop
            continue
        elif c in WORD_END:
            out += [" ".join(expand("".join(word))), c]
            word = []
        else:
            word.append(c)
        i += 1
    out.append(" ".join(expand("".join(word))))
    return "".join(out)


def _braces(word: str) -> list[str]:
    """Bash brace expansion of one raw word: quoted braces and `${...}` stay."""
    if "{" not in word:
        return [word]
    start, depth, quote, commas, k = None, 0, None, [], 0
    while k < len(word):
        c = word[k]
        if quote:
            quote = None if c == quote else quote
        elif c == "\\":
            k += 1
        elif c in "'\"":
            quote = c
        elif c == "{" and k and word[k - 1] == "$" and start is None:
            k = word.find("}", k)  # a parameter, not a brace
            if k < 0:
                return [word]
        elif c == "{":
            start = k if depth == 0 else start
            depth += 1
            commas = [] if depth == 1 else commas
        elif c == "," and depth == 1:
            commas.append(k)
        elif c == "}" and depth:
            depth -= 1
            if depth == 0:
                return _brace_parts(word, start, commas, k)
        k += 1
    return [word]


def _brace_parts(word: str, start: int, commas: list[int], end: int) -> list[str]:
    head, body, tail = word[:start], word[start + 1 : end], word[end + 1 :]
    if commas:
        cuts = [start, *commas, end]
        parts = [word[a + 1 : b] for a, b in zip(cuts, cuts[1:])]
    elif BRACE_SEQUENCE.fullmatch(body):
        parts = _sequence(*BRACE_SEQUENCE.fullmatch(body).groups())
    else:  # `{x}` is not a brace expansion: expand what follows it
        return [head + "{" + body + "}" + w for w in _braces(tail)]
    words = [w for part in parts for w in _braces(head + part + tail)]
    if len(words) > BRACE_MAX:
        raise ValueError(f"a brace expansion of over {BRACE_MAX} words")
    return words


def _sequence(first: str, last: str, step: str | None) -> list[str]:
    by = abs(int(step or 1)) or 1
    if first.lstrip("-").isdigit() and last.lstrip("-").isdigit():
        a, b = int(first), int(last)
        if abs(b - a) // by >= BRACE_MAX:
            raise ValueError(f"a brace expansion of over {BRACE_MAX} words")
        return [
            str(n) for n in range(a, b + (1 if b >= a else -1), by if b >= a else -by)
        ]
    if first.isalpha() and last.isalpha():
        a, b = ord(first), ord(last)
        return [
            chr(n) for n in range(a, b + (1 if b >= a else -1), by if b >= a else -by)
        ]
    return ["{" + first + ".." + last + "}"]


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
        mark = MARK if MAY_PUSH.search(inner[-1]) else "$SUB"
        outer.append(mark + (" " + SKIP_MARK if _says_skip(inner[-1]) else ""))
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
    text = CONTINUATION.sub(r"\1", command)  # a shell fed this text joins them (S7)
    text = text.replace("\n", " ; ")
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
            if "<<<" in token and i + 1 < len(tokens):  # `bash <<< "git push ..."` (S7)
                raw[-1:] = _herestring(words, tokens[i + 1]) or raw[-1:]  # S7
            i += 1  # the target goes with the operator
        else:
            words += parts
        i += 1
    return [s for s in [*segments, (words, raw, piped)] if s[1]]


def _mentions(raw: list[str]) -> bool:
    """`git` (or `$SUB`) then a word naming push, or a spaced string naming both."""
    names = [w.rsplit("/", 1)[-1] for w in raw]
    at = next((i for i, n in enumerate(names) if _is_git(n) or "$" in n), None)
    if at is not None and PUSH_WORD.search(" ".join(raw[at + 1 :])):
        return True  # a `$SUB push ...` may be git: the shell decides
    return any(" " in t and _may_push(t) for t in raw)


def _herestring(words: list[str], text: str) -> list[str]:
    """A here-string is a one-line heredoc: fed to anything but a reader (or to a
    command not yet named, `<<< x sh`), its text runs and is judged as one. A
    reader prints it, so it joins what the reader says (`cat <<< x | sh`, S7)."""
    if TEXT_SINK.search(" ".join(words)):  # `git commit -F - <<< msg` (S7 delta #4)
        return []
    head = name_of(_unwrap(words)[0][:1])  # `LANG=C cat <<<`, `command cat <<<`
    if words and head in READERS:  # marked: `| xargs git` runs it
        return [text, SKIP_MARK] if _says_skip(f"git {text}") else [text]
    fed = f"git {text}" if head in EXPANDERS else text  # `xargs git <<<`
    if _may_push(fed):
        raise Refused(f"{UNRESOLVED} (a here-string naming git push)")
    if _runs_skip(fed, not _runs_text(words)) or _says_skip(fed, shell=True):
        raise Refused(SKIPS_HOOKS)
    return []


def _runs_text(words: list[str]) -> bool:
    """A shell, or a program that hands its text to one, is among the words."""
    return any(name_of([w]) in TEXT_RUNNERS for w in words)


def name_of(words: list[str]) -> str:
    return words[0].rsplit("/", 1)[-1] if words else ""


def spells_git(word: str) -> bool:
    """git by any name the shell runs it by, `=git` too, never a bare `*`."""
    return glob_git(word) or (_is_git(word) and not GLOB_CHARS.search(word))


def _is_git(word: str) -> bool:
    name = WINDOWS_EXE.sub("", word.rsplit("/", 1)[-1].lower())  # `GIT`, `git.exe`
    name = name[1:] if name.startswith("=") else name  # zsh: `=git` is git's path
    if name == "git":
        return True
    return bool(GLOB_CHARS.search(name)) and fnmatch.fnmatchcase("git", name)  # `g?t`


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


def _plain_hashes(text: str) -> str:
    """`-m "#12 fix"` holds no comment: with the quotes gone, the words after it were
    read as one (BUG-424 S5)."""

    def plain(m: re.Match) -> str:
        return m[0][0] + "_" + m[0][2:] if m[0][1:2] == "#" and m[0][0] != "#" else m[0]

    return HASHED.sub(plain, text)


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
    # `git com$(echo mit) -n`, `$g "$x$y" "$n$v"`: a subcommand the shell builds (S4 r2)
    if EXPANDS.search(sub) and any(
        SKIP_HINT.search(a) or EXPANDS.match(a) for a in args
    ):
        raise Refused(BUILT)
    if sub == "config":
        _judge_alias_write(args)
    if sub not in SKIPPERS:
        return
    skip = ended = False  # any word, `--` and option values included (S4 re #3)
    for arg in args:
        if skip:
            skip = False
            continue
        if ended:  # after `--`: pathspecs, never an option the shell builds (S4 #8)
            if arg.startswith("--no-v"):  # the literal still refuses, as before
                raise Refused(SKIPS_HOOKS)
            continue
        if arg == "--":
            ended = True
            continue
        name = arg.split("=")[0]
        if len(name) >= 6 and "--no-verify".startswith(name):  # `--no-v` on (am: S4 r3)
            raise Refused(SKIPS_HOOKS)
        if arg.startswith("--"):
            if EXPANDS.search(name):  # `--no-$(echo verify)`, `--no-verif{y,}`
                raise Refused(BUILT)
            skip = "=" not in arg and _long(name, LONG_VALUES)
        elif arg.startswith("-") and len(arg) > 1:
            skip = _judge_cluster(sub, arg[1:])
        elif sub != "push" and EXPANDS.match(arg):  # `$(printf -- --no-ver)ify`
            raise Refused(BUILT)  # a push refuses `$` on its own path


def _spells_skip(words: list[str]) -> bool:
    """`commit --no-verify` given to any program: `./mygit`, `xargs {}` (BUG-424 F6)."""
    searches = RIPGREP.fullmatch(name_of(words)) is not None
    if searches and not any(w.startswith("--pre") for w in words):
        return False  # it searches for the words
    at = next((i for i, w in enumerate(words) if w in SKIPPERS), len(words))
    options = [w.split("=")[0] for w in words[at + 1 :]]
    return any(len(o) >= 6 and "--no-verify".startswith(o) for o in options)


def _judge_unseen_head(words: list[str]) -> None:
    """A command word the shell fills in may be git: judge its words as git's, and
    refuse a skip near a skipper the word itself may spell (S4 #3)."""
    _judge_no_verify(["git", *words[1:]])
    if SKIPPER_WORD.search(words[0]) and SKIP_HINT.search(" ".join(words)):
        raise Refused(BUILT)


def _judge_alias_write(args: list[str]) -> None:
    """`git config alias.ci 'commit -n'`, then `git ci`: refuse the write (S4 #7)."""
    for i, arg in enumerate(args):
        key, joined, value = arg.partition("=")
        if not key.lower().startswith("alias."):
            continue
        value = value if joined else (args[i + 1] if i + 1 < len(args) else "")
        if _says_skip("git " + value.lstrip("!")) or _says_skip(value.lstrip("!")):
            raise Refused(f"{SKIPS_HOOKS} (an alias that skips the hooks)")


def _judge_cluster(sub: str, letters: str) -> bool:
    """A short-option cluster; True when the next word is its value."""
    values = SHORT_VALUES.get(sub, set())
    for k, letter in enumerate(letters):
        if EXPANDS.match(letter):  # `-$(echo n)`
            raise Refused(BUILT)
        if sub == "commit" and letter == "n":
            raise Refused(SKIPS_HOOKS)
        if sub == "commit" and letter in COMMIT_JOINED:  # the rest is its value
            return False
        if letter in values:  # the rest, or the next word, is its value
            return k == len(letters) - 1
    return False


def _says_skip(text: str, shell: bool = False) -> bool:
    """Text naming a hook skip once quotes are gone (output whose words are unknown)."""
    text = QUOTE_CHARS.sub("", text)
    pieces = SHELL_COMMAND_END.split(text) if shell else [text]
    return any(_names_skip(p) for p in pieces)


def _names_skip(text: str) -> bool:
    git = SAID_GIT.search(text)
    for skipper, option in SAID_STEPS if git else ():
        step = skipper.search(text, git.end())
        if step and option.search(text, step.end()):
            return True
    return False


def _runs_skip(text: str, quoted: bool = False) -> bool:
    """`text`, read as a command, runs a hook skip (TD-237 AC3): the same judge, so
    `sh -c "g''it commit -n"` and nested runners are read as the shell reads them.
    `quoted`: no shell is seen to run it, so only git's own skip counts (S7)."""
    if not SKIP_HINT.search(text):
        return False
    try:
        judge_command(text, None, quoted=quoted)
    except Refused as refused:  # another refusal may come first (BUG-424 S5)
        return str(refused).startswith(SKIPS_HOOKS) or _says_skip(text)
    except re.error:  # a glob range Python 3.9 cannot read: `judge` refuses (BUG-423)
        raise
    except Exception:  # D5: text it cannot read that may skip a hook
        return _says_skip(text)
    return False


def _judge_skip_text(words: list[str], raw: list[str], start, reader: bool) -> None:
    """A segment that runs its text (`sh -c`, `eval`, `python3 -c`, `rebase --exec`)
    refuses a hook skip in it; a reader, or a git command that only files text
    (`commit -m "..."`), keeps it as text (TD-237 AC3, D3)."""
    if reader:
        return
    texts = raw
    if start == 0:
        i, _ = _git_head(words)
        if i < len(words) and words[i] in TEXT_SUBS:
            texts = words[1:i]  # global options still run (`-c core.editor=...`)
    shell = any(name_of([w]) in SHELL_RUNNERS for w in words)  # `docker exec c sh -c`
    for text in texts:
        if len(text) > TEXT_MAX and GIT_WORD.search(text):  # S4 r3: quadratic below
            raise Refused(f"{UNRESOLVED} (text that runs is too long to read)")
        if shell and _names_glob_git(text):  # `bash -c 'g?t push ...'` (BUG-424 F1)
            judge_command(text, None)
        if " " in text and "$" in text:  # `eval "git pu$(echo sh)"`: spans are $SUB
            judge_command(text, None)  # S4 r2: built text that runs, judged in full
        # S4 #5: `subprocess.run(['git','commit','-n'])` reads as text
        if (" " in text or "\n" in text or "," in text) and (
            _runs_skip(text, not _runs_text(words)) or _says_skip(text, shell)
        ):
            raise Refused(SKIPS_HOOKS)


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
        "fed_skip": False,  # a reader's output piped onward runs a hook skip (TD-237)
        "said_skip": False,  # an earlier reader printed a hook-skip word (TD-237)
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


def judge_command(
    command: str,
    cwd: str | None,
    inherited: dict | None = None,
    quoted: bool = False,
) -> None:
    """Raise Refused unless every segment naming git and push is understood as safe."""
    if OUTSIDE_CONFIG.search(command) and re.search(r"\bgit\b", command):
        raise Refused(f"{UNRESOLVED} (git config set from the environment or a file)")
    if SETS_HOME.search(command) and GIT_WORD.search(command):
        raise Refused(f"{UNRESOLVED} (HOME or XDG_CONFIG_HOME is set: another config)")
    if MAY_PUSH.search(command) and ("<(" in command or ">(" in command):
        raise Refused(f"{UNRESOLVED} (a process substitution with git push in it)")
    if ">(" in command and _says_skip(command):  # `echo git commit -n > >(sh)`
        raise Refused(f"{SKIPS_HOOKS} (text fed to a process substitution)")
    if GIT_RENAMED.search(command) and SKIP_HINT.search(command):  # TD-237 AC4
        raise Refused(f"{SKIPS_HOOKS} (git renamed by an alias or a function)")
    if MAY_PUSH.search(command) and FUNSUB.search(command):  # bash 5.3 `${ cmd; }`
        raise Refused(f"{UNRESOLVED} (a `${{ ...; }}` runs in this shell: S7 F3)")
    # heredoc bodies are all in the top-level text; a span holds only their openings
    text = _heredocs(command, count=inherited is None)
    outer, inner = _lift(text)
    try:  # after the heredoc bodies are lifted (S5 delta #1)
        outer = shell_words(outer)
    except ValueError as error:
        raise Refused(f"{UNRESOLVED} ({error})") from None
    inherited = inherited or {"moved": False, "lost": None, "refs": False}
    for span in inner:  # `echo "$(git push origin main)"` runs that push too
        judge_command(span, cwd, _inherit(outer, inherited), quoted)
    state = _start(cwd, outer, inherited)
    skipper = SKIPPER_WORD.search(outer) is not None  # once, not per segment (run-22)
    for words, raw, piped in _segments(outer):
        assigned = [w.split("=", 1)[1] for w in words if ASSIGNMENT.match(w)]
        if any(MAY_PUSH.search(v) for v in assigned):  # `GIT_EDITOR="git push ..."`
            raise Refused(
                f"{UNRESOLVED} (a variable set in the command names git push)"
            )
        if skipper and any(  # `F=-n; git commit $F` (TD-237)
            SKIP_VALUE.fullmatch(v) or _runs_skip(v, True) for v in assigned
        ):
            raise Refused(SKIPS_HOOKS)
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
        elif not reader and not quoted and _spells_skip(words):
            raise Refused(SKIPS_HOOKS)
        elif words and EXPANDS.search(words[0]) and not reader:
            _judge_unseen_head(words)  # `$x commit -n`, `{git,commit} -n`
        _judge_skip_text(words, raw, start, reader)
        at = raw.index(words[0]) + 1 if words and words[0] in raw else 1
        said = " ".join(raw[at:])  # what a reader prints, past `command`, `LANG=C`
        fed_skip = state["fed_skip"] if piped else None
        if fed_skip and not reader and (fed_skip != "quoted" or _runs_text(words)):
            raise Refused(SKIPS_HOOKS)
        state["fed_skip"] = None
        if reader:  # "quoted": a skip only where a shell runs it (S7)
            own = "git" if _runs_skip(said, True) else None
            state["fed_skip"] = own or fed_skip
            if not state["fed_skip"] and not quoted and _runs_skip(said):
                state["fed_skip"] = "quoted"
        runs_git = start is not None or any(EXPANDS.search(w) for w in words[1:])
        if name_of(words) in EXPANDERS and runs_git and piped and state["said_skip"]:
            raise Refused(SKIPS_HOOKS)  # `echo commit -n | xargs git` (S4 #4)
        prints = name_of(words) in ("echo", "printf") or SKIP_MARK[1:-1] in said
        state["said_skip"] = reader and prints and SKIP_HINT.search(said) is not None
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
    plain = _plain_hashes(outer)
    if plain != outer:
        judge_command(plain, cwd, inherited, quoted)
    # last, so that a hook skip is named as one (S5); as the shell reads the words (F24)
    unquoted = QUOTE_CHARS.sub("", outer)
    if GIT_WORD.search(unquoted) or _names_glob_git(unquoted):
        if redefines(text, EXEMPT) or redefines(outer, EXEMPT):
            raise Refused(f"{UNRESOLVED} (it redefines a command that only reads)")


def _powershell(command: str) -> str:
    """PowerShell text with its backtick escapes dropped (``g`it`` is git), refused
    when it builds text into a call, or may skip a hook in a form the bash reading
    cannot follow, whoever the caller is (D10, S4 #1: no list of callers)."""
    plain = re.sub(r"`(.)", r"\1", command, flags=re.DOTALL)
    if PS_ASSEMBLED.search(plain):
        raise Refused(f"{SKIPS_HOOKS} (PowerShell text that builds a call)")
    built = SKIP_HINT.search(plain) or PS_BUILT.search(plain)
    if SKIPPER_WORD.search(plain) and built:
        raise Refused(f"{SKIPS_HOOKS} (a PowerShell call it cannot read may hide one)")
    return plain


def judge(raw: str) -> str | None:
    """The refusal reason for one hook input, or None to let the call run."""
    command = None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("tool_name") not in SHELL_TOOLS:
            return None
        command = (data.get("tool_input") or {}).get("command")
        if not isinstance(command, str):
            return None
        if data.get("tool_name") == "PowerShell":
            command = _powershell(command)
        if "\0" in command and _judged(command.replace("\0", "")):
            raise Refused(NUL_HELD)
        if not _judged(command):
            return None
        _alias_table.cache_clear()  # config may change between calls
        judge_command(command, data.get("cwd") or None)
        _judge_indirect(command, data.get("cwd") or None)
        return None
    except Refused as refused:
        return str(refused)
    except re.error:  # `[e-d]` on Python 3.9: it may name any program (BUG-423)
        return "the guard could not check this command"
    except Exception:  # D5 (a): never let a broken guard wave a push through
        # the command alone once read: a folder named git/push-x must not refuse `ls`
        text = command if isinstance(command, str) else raw
        # TD-209 S4: an alias names no push, so any text naming git counts; TD-237 S5:
        # so does any text the pre-gate sent here (`x=g; ${x}it commit -n # don't`)
        words = re.split(r"[\s;|&()<>]+", QUOTE_CHARS.sub("", text))  # a glob only
        try:
            named = any(map(_is_git, words))  # if git: S5
        except re.error:  # as above
            named = True
        judged = named or _judged(text, globs=False)
        return "the guard could not check this command" if judged else None


def _judged(text: str, globs: bool = True) -> bool:
    """The pre-gate: text that may name git, a push or a hook skip once the shell has
    read it: quotes gone (`g''it`), a glob (`g?t`), ANSI-C (`$'\\x67it'`) or braces
    (`{gi,}t`) (TD-237 S5)."""
    bare = QUOTE_CHARS.sub("", text)
    spliced = EXPANSION.sub("", bare)  # `g$()it pu$()sh` runs as git push (run-22)
    return bool(
        PUSHY.search(spliced)
        or SKIP_PUSHY.search(spliced)
        or PUSHY.search(bare)
        or SKIP_PUSHY.search(bare)
        or MAY_PUSH.search(spliced)
        or (globs and GLOB_CHARS.search(bare))
        or MAY_PUSH.search(text)
        or "$'" in text
        or BRACE_WORD.search(bare)
    )


def main() -> int:
    reason = judge(sys.stdin.read())
    if reason is None:
        return 0
    bypass = reason.startswith(SKIPS_HOOKS)
    what = "a git hook bypass" if bypass else "`git push`"  # S4 #9
    what = "a command it cannot read" if reason == NUL_HELD else what
    print(f"cu push guard: refused {what}: {reason}. {RULE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
