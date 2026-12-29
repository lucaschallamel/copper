"""The self guard on commands that print names of files: what they hand to a writer."""

from __future__ import annotations

import re
from fnmatch import fnmatch
from pathlib import Path

from push_guard_text import RIPGREP
from self_guard_cd import KEYWORDS
from self_guard_paths import GLOB
from self_guard_shell import launched, reads_only

FOLDERS = {".git", ".claude", ".husky"}  # they hold the guarded files
PIPES = ("|", "|&")
GREPS = {"grep", "egrep"}  # they print names of files with `-l`; ripgrep too
GIT_LISTS = {"ls-files", "ls-tree", "status", "grep", "diff", "log", "show"}
NAMES_ONLY = re.compile(r"-[a-zA-Z]*[lL][a-zA-Z]*|--files\S*|--name-(?:only|status)")
RECURSES = re.compile(r"-[a-zA-Z]*[rRH][a-zA-Z]*|--recursive|--with-filename")
LEAVES_OUT = {"--exclude", "--exclude-dir", "-E", "-g", "--glob"}  # with a value
# a guarded folder in a regex, its backslashes dropped
INSIDE = (".claude/plugins", ".husky/_")  # the plugin cache, husky's runner
FOLDER_TEXT = re.compile(r"\.git/hooks|\.husky|\.claude/?(?:\.?[*+]|$)")
# they make words of what they are fed; `gxargs` too, but not `npm test --parallel`
FEEDS = re.compile(r"xargs|(?<![\w-])(?:env_)?parallel(?![\w-])")
PRINTERS = {"echo", "printf", "test", "[", "[[", "basename", "dirname", "realpath"}
PRINTERS |= {"readlink", "file", "tr", "cut", "for", "read"}  # not `sort -o`
FILTERS = {"grep", "egrep", "fgrep", "ag", "ack"}  # they pick lines, as ripgrep does
PROGRAMS = {"awk", "gawk", "sed", "perl"}  # so may these
GUARDED = (".git/hooks/pre-push", ".husky/pre-push", ".claude/settings.json")
GUARDED += (".claude/settings.local.json",)
# a pattern that picks one of these too is about a kind of file: `grep json`
ORDINARY = ("src/hooks/use.json", "tests/test_a.py", "docs/readme.md", "bin/run.sh")
# a part that starts with a dot, or that only the shell knows
DOTTED = re.compile(r"[$`]|(?:^|[/{,(|])\.(?!\.?(?:/|$))")
FDS = {"fd", "fdfind"}
LISTERS = FDS | {"ls", "tree", "du", "stat", "tar", "locate", "plocate", "compgen"}
LISTERS |= {"cat", "echo", "printf"}  # `cat list | grep pre-push | xargs rm`
LISTING = re.compile(r"find|\b(?:git|ls|e?grep|rg|fd|du)\b")
PIPED_LIST = re.compile(r"\b(?:tree|stat|tar|p?locate|compgen|cat|echo|printf)\b")
TO_FILTER = re.compile(r"\|\s*(?:\w+\s+)?(?:[ef]?grep|rg|ag|ack|g?awk|sed|perl)\b")
FD_RUNS = {"-x", "-X", "--exec", "--exec-batch"}
# a settings file holds them
CU_KEYS = re.compile(r"enabledPlugins|\bcu@|disableAllHooks", re.IGNORECASE)
DROPS = re.compile(r"-[a-zA-Z]*v[a-zA-Z]*|--inv\S*")  # `grep -v`: all but those


def may_list(command: str) -> bool:
    """The text may print names of files; `cat x` only where a filter follows."""
    piped = PIPED_LIST.search(command) and TO_FILTER.search(command)
    return bool(piped or LISTING.search(command))


def handed(found: list, placed: list) -> list[tuple[list[str], str | None]]:
    """`git ls-files .claude | xargs rm` as `rm .claude`: the writer with the paths its
    reader was given, for the rules that judge a command by its words."""
    out, given, before, reader = [], [], "", ""
    for (words, end), (_, here) in zip(found, placed):
        given = given if before in PIPES else []
        before = end.token
        fed = next((i for i, w in enumerate(words) if FEEDS.search(w)), None)
        if fed is not None and given:
            typed = " ".join(words[fed:]).split()  # `sh -c 'xargs rm'` too
            at = next(i for i, w in enumerate(typed) if FEEDS.search(w))
            run = launched(typed[at + 1 :])
            if run and run[0] not in PRINTERS and not reads_only(run):
                out.append((run + _named_by(given, reader, here), here))
        if not given:
            rest = past_keywords(words)
            given, reader = given_to(rest, here), "".join(rest[:1])
    return out


def _named_by(given: list[str], reader: str, here: str | None) -> list[str]:
    """The paths a reader prints for its patterns, from their text alone: the disk may
    be a slow mount. A shell's `*` gives no name that starts with a dot, so `*.json`
    names no guarded file outside their folders; what names one (`~/.claude/*`), or
    only the shell knows (`$D/*`), stays. Git's `*.json` does enter `.claude`, but is
    about a kind of file (`ORDINARY`)."""
    out: list[str] = []
    for w in given:
        if not GLOB.search(w) or DOTTED.search(w) or here is None:
            out.append(w)
        elif Path(reader).name == "git":
            out += [] if any(fnmatch(f, w) for f in ORDINARY) else [w]
        elif _inside(here):
            out.append(w)
    return out


def _inside(here: str) -> bool:
    return bool(FOLDERS & {Path(here).name, Path(here).parent.name})


def given_to(rest: list[str], here: str | None = None) -> list[str]:
    """The paths a command that prints names of files was given, without grep's pattern;
    in a guarded folder and given none, that folder (`cd .claude && ls | xargs rm`)."""
    if not rest:
        return []
    names = _prints_names(rest)
    kept = [w for a, w in zip(["", *rest], rest) if a not in LEAVES_OUT]
    plain = [w for w in kept if not w.startswith("-")]
    verb = next((w for w in plain[1:] if w in GIT_LISTS), "")
    head = Path(rest[0]).name
    greps = _is_grep(head)
    if head == "git" and (
        verb.startswith("ls-") or verb == "status" or (verb and names)
    ):
        paths = plain[plain.index(verb) + 1 + (verb == "grep") :]
    elif head in ("ls", "stat") or (greps and names):
        paths = plain[1 + greps :]
    else:
        return []
    return paths or ([str(here)] if here and _inside(here) else [])


def past_keywords(words: list[str]) -> list[str]:
    rest = launched(words)
    while rest and rest[0] in KEYWORDS:
        rest = launched(rest[1:])
    return rest


def is_find(rest: list[str]) -> bool:
    return bool(rest) and Path(rest[0]).name in ("find", "gfind")


def _prints_names(rest: list[str]) -> bool:
    """With `-l` or `--name-only`; `grep -r x .claude` prints them before each line."""
    if any(map(NAMES_ONLY.fullmatch, rest)):
        return True
    head = Path(rest[0]).name
    recurses = head in GREPS and any(map(RECURSES.fullmatch, rest))
    return recurses or bool(RIPGREP.fullmatch(head))


def _is_grep(head: str) -> bool:
    return head in GREPS or bool(RIPGREP.fullmatch(head))


def lists(rest: list[str]) -> bool:
    """It prints names of files, whatever they are."""
    head = Path(rest[0]).name if rest else ""
    names = any(map(NAMES_ONLY.fullmatch, rest))
    if head == "git":
        return any(w.startswith("ls-") or w == "status" for w in rest) or names
    prints = is_find(rest) or head in LISTERS
    return prints or (_is_grep(head) and names)


def _fits(pattern: str) -> bool:
    """A grep pattern for a guarded path by a part of it (`claude`, `pre-pus[h]`)."""
    if "(" in pattern or len(re.findall(r"[*+{]", pattern)) > 3:
        return False  # shortcut: not tried, as it may take very long to match
    try:
        found = re.compile(pattern, re.IGNORECASE).search
    except re.error:
        return False
    return any(map(found, GUARDED)) and not any(map(found, ORDINARY))


def searches(rest: list[str], names: set[str]) -> bool:
    """`fd pre-push`: a guarded file by its name."""
    if not rest or Path(rest[0]).name not in FDS:
        return False
    at = next((i for i, w in enumerate(rest) if w in FD_RUNS), len(rest))
    kept = [w for a, w in zip(rest, rest[1:at]) if a not in LEAVES_OUT]
    return picks(["grep", *kept], names)


def holds_keys(rest: list[str]) -> bool:
    """`grep -rl enabledPlugins`: a settings file by what it holds."""
    if rest[:1] == ["git"] and "grep" in rest:  # `git grep -l` prints them too
        rest = rest[rest.index("grep") :]
    greps = bool(rest) and _is_grep(Path(rest[0]).name)
    return greps and _prints_names(rest) and any(map(CU_KEYS.search, rest))


def picks(rest: list[str], names: set[str]) -> bool:
    """A filter that keeps the lines naming a guarded file (`| grep pre-push`)."""
    head = Path(rest[0]).name if rest else ""
    greps = head in FILTERS or bool(RIPGREP.fullmatch(head))
    if not greps and head not in PROGRAMS:
        return False
    if greps:
        if any(map(DROPS.fullmatch, rest)):
            return False
        if any(_fits(w) for w in rest[1:] if not w.startswith("-")):
            return True
    text = " ".join(rest[1:]).replace("\\", "").casefold()
    if "!/" in text:  # `awk '!/pre-push/'`
        return False
    found = any(n.casefold() in text for n in names) or FOLDER_TEXT.search(text)
    return bool(found) or any(w.strip("^$/") in FOLDERS for w in text.split())
