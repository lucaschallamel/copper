"""The push guard's judgement of one command, segment by segment."""

from __future__ import annotations

import re

from push_guard_alias import _expand
from push_guard_git import UNRESOLVED, _git, _git_head, _places
from push_guard_push import EXPANDERS, TEXT_SUBS, _judge_mention
from push_guard_segments import _heredocs, _runs_skip, _segments
from push_guard_skip import (
    EXPANDS,
    SKIP_HINT,
    SKIPPER_WORD,
    SKIPS_HOOKS,
    _judge_no_verify,
    _judge_unseen_head,
    _spells_skip,
)
from push_guard_state import _inherit, _start, _track
from push_guard_text import (
    HASHED,
    MAY_PUSH,
    QUOTE_CHARS,
    SKIP_MARK,
    Refused,
    _lift,
    _plain_hashes,
    _says_skip,
    shell_words,
)
from push_guard_words import (
    ASSIGNMENT,
    PUSH_WORD,
    READERS,
    SHELL_RUNNERS,
    _fed,
    _is_git,
    _mentions,
    _names_glob_git,
    _reads,
    _renamed,
    _runs_text,
    _unwrap,
    name_of,
    redefines,
)

# BUG-419 AC8 values: `--no-v` on, or a short cluster holding `n` (`-n`, `-an`)
SKIP_VALUE = re.compile(r"--no-v(?:e(?:r(?:i(?:f(?:y)?)?)?)?)?|-[A-Za-z]*n[A-Za-z]*")
EXEMPT = READERS | {"gh", "cd", "pushd"}  # what `judge_command` does not read as git
FUNSUB = re.compile(r"\$\{[\s|]")
OUTSIDE_CONFIG = re.compile(r"GIT_CONFIG|--config-env|include(if)?\.", re.IGNORECASE)
# TD-209 S4: HOME or XDG_CONFIG_HOME set in the command moves the global config
HOMES = r"\b(?:HOME|XDG_CONFIG_HOME)\b"
SETS_HOME = re.compile(
    rf"{HOMES}\+?=|\$\{{(?:HOME|XDG_CONFIG_HOME):?=|\b(?:read|export|declare|typeset|"
    rf"local|readonly|printf|mapfile|readarray|unset|for)\b[^;&|\n]*(?<![\w${{]){HOMES}"
)
GIT_WORD = re.compile(r"(?:^|[\s;&|(`'\"])(?:\S*/)?(?i:git)(?=[\s;&|)`'\"]|$)")
TEXT_MAX = 20_000  # characters of text that runs it reads; longer naming git: refused
# a shell alias or function naming git, then a skip word: the call is git (AC4)
GIT_RENAMED = re.compile(
    r"\b(?:alias|Set-Alias|New-Alias|sal|nal)\b[^;&|\n]*\bgit\b"
    r"|\(\)\s*\{[^}]*\bgit\b|\bfunction\b[^{]*\{[^}]*\bgit\b",
    re.IGNORECASE,
)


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
    inherited = inherited or dict.fromkeys(("moved", "refs", "switched"), False)
    inherited.setdefault("lost", None)
    # G1, BUG-428: apostrophes in two comments quoted the lines between them. As well as
    # the text itself, never instead of it, and first: that text may not be readable
    bare = HASHED.sub(lambda m: "" if m[0][0] == "#" else m[0], text)
    if bare != text:
        judge_command(bare, cwd, inherited, quoted)
    outer, inner = _lift(text)
    try:  # after the heredoc bodies are lifted (S5 delta #1)
        outer = shell_words(outer)
    except ValueError as error:
        raise Refused(f"{UNRESOLVED} ({error})") from None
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
                kept = {k: state[k] for k in ("moved", "lost", "refs", "switched")}
                body, dirs = shell
                for here in dirs:  # git runs a `!` alias from the top level (S4 F6)
                    top = _git(["rev-parse", "--show-toplevel"], here) or here
                    judge_command(body, top, kept)
                state["moved"] = state["switched"] = True  # its body may change it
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
