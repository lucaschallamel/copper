"""A command as the push guard judges it: its segments, heredocs and fed text."""

from __future__ import annotations

import re
import shlex

from push_guard_git import UNRESOLVED
from push_guard_push import EXPANDERS
from push_guard_skip import SKIP_HINT, SKIPPER_WORD, SKIPS_HOOKS
from push_guard_text import (
    MARK,
    MAY_PUSH,
    QUOTE_CHARS,
    SEPARATORS,
    SKIP_MARK,
    Refused,
    _operators,
    _says_skip,
)
from push_guard_words import (
    ASSIGNMENT,
    DASHED,
    READERS,
    SHELL_RUNNERS,
    _may_push,
    _names_glob_git,
    _runs_text,
    _unwrap,
    name_of,
)

# a heredoc that only files text: `git commit|tag|notes ... -F -` (TD-237)
TEXT_SINK = re.compile(
    r"(?:^|[;&|(\n])\s*(?:\S*/)?(?i:git)\s+(?:-\S+\s+)*(?:commit|tag|notes)\b[^;&|\n]*$"
)
CONTINUATION = re.compile(r"(?<!\\)((?:\\\\)*)\\\n")  # an odd `\` then newline
XARGS_PIPE = re.compile(r"\|[^;&\n]*\bxargs\b")  # a pipe into xargs on any line
HEREDOC = re.compile(  # `cat <<'EOF'`: the word before `<<`, the delimiter, the body
    # the body may be empty: a marker where the shell ends it (BUG-428 G2, S5)
    r"(\S*)\s*<<(-)?\s*(['\"]?)(\w+)\3(?![\w'\"])[^\n]*\n"
    r"((?=(?(2)\t*)\4(?:\n|$))|.*?\n)[ \t]*\4[ \t]*(?=\n|$)",
    re.S,
)
HEREDOC_OP = re.compile(r"(?<!<)<<(?!<)")  # every heredoc, read or not (S5 audit)
SUBTREE = re.compile(r"git-(subtree)")  # it runs `git push` (BUG-428 G4)
REDIRECT = re.compile(r"^\d*[<>&]*[<>][<>&|]*$")
ARITHMETIC = re.compile(r"\(\([^()]*\)\)")


def _heredocs(command: str, count: bool) -> str:
    """Drop a heredoc body fed to a reader; refuse one naming git push fed elsewhere."""

    def drop(m: re.Match) -> str:
        name = re.sub(r"^\W+", "", m.group(1)).rsplit("/", 1)[-1]
        body, head = m.group(5), command[: m.start(0)] + m.group(1)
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
        opening = m.group(0)[: m.start(5) - m.start(0)].rstrip("\n")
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
        name = token.rsplit("/", 1)[-1]
        dashed = DASHED.fullmatch(name) or SUBTREE.fullmatch(name)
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


def _runs_skip(text: str, quoted: bool = False) -> bool:
    """`text`, read as a command, runs a hook skip (TD-237 AC3): the same judge, so
    `sh -c "g''it commit -n"` and nested runners are read as the shell reads them.
    `quoted`: no shell is seen to run it, so only git's own skip counts (S7)."""
    from push_guard_command import judge_command  # they call each other

    if not SKIP_HINT.search(text):
        return False
    try:
        judge_command(text, None, quoted=quoted)
    except Refused as refused:  # another refusal may come first (BUG-424 S5)
        return str(refused).startswith(SKIPS_HOOKS) or _says_skip(text)
    except re.error:  # a glob range Python 3.9 cannot read: `judge` refuses (BUG-423)
        raise
    except Exception:  # D5: text it cannot read that may skip a hook
        # in a shell git may have any name there: `g?t`, `./mygit` (BUG-428 G7)
        bare = QUOTE_CHARS.sub("", text)
        hidden = SKIPPER_WORD.search(bare) and SKIP_HINT.search(bare)
        return _says_skip(text) or (not quoted and hidden is not None)
    return False
