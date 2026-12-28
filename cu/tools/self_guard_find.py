"""The self guard's rules for `find`: a guarded file found by name, then deleted, given
to a program that may write, or printed into the words of one (BUG-428 G9)."""

from __future__ import annotations

import re
import sys
from fnmatch import fnmatch
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from push_guard_words import SHELL_RUNNERS, globs  # noqa: E402
from self_guard_cd import MOVES  # noqa: E402
from self_guard_lists import (  # noqa: E402
    FD_RUNS,
    FEEDS,
    FOLDER_TEXT,
    FOLDERS,
    INSIDE,
    PIPES,
    PRINTERS,
    given_to,
    holds_keys,
    is_find,
    lists,
    may_list,
    past_keywords,
    picks,
    searches,
)
from self_guard_shell import (  # noqa: E402
    INTERPRETERS,
    REDIRECT,
    expanded,
    lex,
    reads_only,
    split_segments,
)

FIND_NAMES = {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename"}
FIND_REGEX = {"-regex", "-iregex"}
FIND_WRITES = {"-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
FIND_RUNS = {"-exec", "-execdir", "-ok", "-okdir"}
FIND_ACTS = FIND_WRITES | FIND_RUNS | {"-print", "-print0", "-printf", "-ls"}
RUN_INPUT = SHELL_RUNNERS | INTERPRETERS | {"csh", "tcsh", "fish"}
TESTED = re.compile(r"\./.*[*?\[]")
NESTED = 20  # substitutions in one another; deeper ones are judged as they stand
# `\( -name x \)` groups tests; to a shell reader the parenthesis would end the command
GROUP = re.compile(r"(?<!\\)\\[()]|'[()]'|\"[()]\"")
# `(find ..) | sh`, `{ find ..; } | sh`: what a pipe takes from a group
PIPED = re.compile(r"(?<![$<>=\w])\(([^()]*)\)(?=\s*\|[^|])")
PIPED_BRACES = re.compile(r"\{\s([^{}]*?);?\s*\}(?=\s*\|[^|])")
# `rm $(find ..)`, `< <(find ..)`: the innermost, then the one around it
PRINTED = re.compile(r"([$<]?)\(([^()]*)\)|`([^`]*)`")
FILLED = {"read", "mapfile", "readarray"}  # they put what they are given in a name
DECLARES = {"export", "local", "declare", "typeset", "readonly"}
# `$(git rev-parse --git-path hooks)/pre-commit`: another hook than the guarded one
OTHER_HOOK = re.compile(r"\S*/(?:pre-commit|commit-msg|prepare-commit-msg|post-\w+)")
FOUND = "cu_found_"  # stands for what a `find` prints
OTHER = "cu_other_"  # stands for what another command prints


class Sought(NamedTuple):
    """The guarded files' own names, and the folders the call runs in."""

    names: set[str]
    places: set[str]


def tested(words: list[str]) -> set[int]:
    """Where a `find` is given a `./` glob to test names with: it does not write to
    those, and `acts_on_found` judges them (`-not -path './.git/*' -delete` passes)."""
    first = words[1:2] if words[:1] in (["!"], ["-not"]) else words[:1]
    if not is_find(past_keywords(words)) and not FIND_NAMES & set(first):
        return set()  # `\\( -path ..` starts a segment of its own; `! rm ..` is none
    runs = next((i for i, w in enumerate(words) if w in FIND_RUNS), len(words))
    found = enumerate(zip(["", *words], words[:runs]))  # past `-exec` a program's words
    return {i for i, (a, w) in found if a in FIND_NAMES and TESTED.match(w)}


def acts_on_found(command: str, names: set[str], places: set[str]) -> bool:
    """A `find` for a guarded file deletes it, or a program that may write gets it."""
    if not may_list(command):
        return False
    sought = Sought(names, places)
    plain = GROUP.sub(" ", command)
    piped = PIPED_BRACES.sub(r"\1", PIPED.sub(r"\1", plain))
    texts = dict.fromkeys((command, plain, piped))
    return any(_acts(t, sought) or _prints(t, sought) for t in texts)


def _acts(command: str, sought: Sought) -> bool:
    """`-delete`, a program after `-exec`, a pipe into `xargs` or a shell. `;` ends an
    `-exec`: what follows it is a segment of its own, which starts with the next option.
    The `find` counts past a `;` for `xargs` (`find .. > l; xargs rm < l`)."""
    found = piped = False
    before = flow = ""  # `flow`: what the pipe holds, names or a guarded one
    for words, end in lex(command):
        rest = past_keywords(words)
        flow = flow if before in PIPES else ""
        flow = "picked" if flow and picks(rest, sought.names) else flow
        flow = flow or ("lists" if lists(rest) else "")
        flow = "picked" if _named(rest, sought) else flow
        piped = is_find(rest) or (piped and before in PIPES) or flow == "picked"
        before = end.token
        fed = any(map(FEEDS.search, words))  # `sh -c 'xargs rm'` too
        fed = fed or (piped and bool(rest) and Path(rest[0]).name in RUN_INPUT)
        if is_find(rest):
            found = _finds(rest, sought)
        elif not (words[0].startswith("-") or fed or searches(rest, sought.names)):
            continue
        if not (found or flow == "picked"):
            continue
        verbs = FIND_RUNS if is_find(rest) or not rest else FIND_RUNS | FD_RUNS
        runs = [words[i + 1 :] for i, w in enumerate(words) if w in verbs]
        runs += [rest[1:] if rest[:1] == ["parallel"] else rest] if fed else []
        if FIND_WRITES & set(words) or not all(map(reads_only, runs)):
            return True
    return False


def _prints(command: str, sought: Sought) -> bool:
    """What the `find` prints is in the words of a program that may write, through
    `$(...)`, a loop or a variable. The order of the commands is not followed: a name
    filled anywhere counts everywhere."""
    files = _files(command, sought)

    def marked(m: re.Match) -> str:
        inside = m[2] if m[3] is None else m[3]
        if m[3] is None and not m[1]:
            return f" ; {inside} ; "  # `(a; b)` runs what it holds
        try:
            held = _names_found(inside, sought, files)
        except ValueError:  # no shell text: the call is judged as it stands
            return OTHER
        return FOUND if held or FOUND in inside else OTHER

    for _ in range(NESTED):
        command, changed = PRINTED.subn(marked, command)
        if not changed:
            break
    if command.strip() == FOUND:
        return False  # the word of `cd "$(..)"`, judged alone: it is given to nothing
    segments = split_segments(command)
    if not _names_found(command, sought, set()) and FOUND not in command:
        return False
    told: set[str] = set()
    for _ in range(3):  # `f=$(find ..); g=$f; rm $g`: any number in the order written
        for words in segments:  # shortcut: against it, in a loop, 3; more is contrived
            told |= _filled_by(words, told)
    return any(_writes_one(words, told) for words in segments)


def _flows(command: str, sought: Sought):
    """Each segment, and whether it prints a guarded name: a `find` for it, a reader
    given it, or a filter that picks it (`find . | grep pre-push`), and what follows
    in the same pipe."""
    prints, listed, before = False, False, ""
    for words, end in lex(command):
        rest, fed = past_keywords(words), before in PIPES
        listed = listed and fed
        picked = listed and picks(rest, sought.names)
        prints = _finds_one(words, sought) or picked or (prints and fed)
        listed = listed or lists(rest)
        before = end.token
        yield words, prints


def _names_found(command: str, sought: Sought, files: set[str]) -> bool:
    return any(prints or files & set(w) for w, prints in _flows(command, sought))


def _files(command: str, sought: Sought) -> set[str]:
    """The files a guarded name is written to (`find .. > l`, `| tee l`)."""
    out: set[str] = set()
    for words, prints in _flows(command, sought):
        if prints:
            out |= {b for a, b in zip(words, words[1:]) if REDIRECT.fullmatch(a)}
            out |= set(words[1:]) if words[0] == "tee" else set()
    return {f for f in out if not f.isdigit() and f != "/dev/null"}  # `2>&1`


def _finds_one(words: list[str], sought: Sought) -> bool:
    """It prints the name of a guarded file."""
    rest = past_keywords(words)
    if is_find(rest):
        return _finds(rest, sought)
    return _named(rest, sought) or any(
        "/" in w and _is_one(w, rest, sought) or w in FOLDERS for w in given_to(rest)
    )


def _named(rest: list[str], sought: Sought) -> bool:
    """`fd pre-push`, `git rev-parse --git-path hooks`, or `grep -rl enabledPlugins`
    where the settings may be."""
    asked = [b for a, b in zip(rest, rest[1:]) if a == "--git-path"]
    if any(re.fullmatch(r"hooks/?(?:pre-push)?", w) for w in asked):
        return True
    holds = holds_keys(rest) and _reaches(["", *given_to(rest)], sought.places)
    return holds or searches(rest, sought.names)


def _finds(rest: list[str], sought: Sought) -> bool:
    """A `find` for a guarded name, and not to leave it out (`! -name`, `-prune -o`)."""
    for i, w in enumerate(rest[:-1]):
        pattern = rest[i + 1].casefold()
        left_out = rest[i - 1] in ("!", "-not") or _pruned(rest[i + 2 :])
        if left_out and INSIDE[0] not in pattern:  # the settings beside it are not
            continue
        if w in FIND_NAMES and _is_one(pattern, rest, sought):
            return True
        plain = pattern.replace("\\", "")  # `.*/settings\.json`
        named = any(n.casefold() in plain for n in sought.names)
        if w in FIND_REGEX and (named or FOLDER_TEXT.search(plain)):
            return True
    return False


def _pruned(after: list[str]) -> bool:
    """`-name x .. -prune -o ..`: nothing is done to it. Without an action after the
    `-o`, `find` prints what it prunes too."""
    if "-prune" not in after:
        return False
    at = after.index("-prune")
    acts = FIND_ACTS & set(after[at:]) and not FIND_ACTS & set(after[:at])
    return bool(acts) and after[at + 1 : at + 2] in (["-o"], ["-or"])


def _reaches(rest: list[str], places: set[str]) -> bool:
    """The search may enter `.git`, `.husky` or `.claude`: it does not start in a plain
    folder below, such as `src`, whose `hooks` is the project's own, unless one of them
    is in there."""
    starts = []
    for w in rest[1:]:
        if w in ("-H", "-L", "-P"):
            continue
        if w[:1] in ("-", "!"):
            break
        starts.append(w[2:] if w.startswith("./") else w)
    if not starts or any(not re.match(r"[A-Za-z0-9_]", s) for s in starts):
        return True
    # shortcut: a repository up to two folders down; deeper would search the disk
    holds = [f"{deep}{f}" for deep in ("", "*/", "*/*/") for f in sorted(FOLDERS)]
    return any(
        expanded(f"{s.rstrip('/')}/{h}", p, 1)
        for s in starts
        for p in places
        for h in holds
    )


def _is_one(pattern: str, rest: list[str], sought: Sought) -> bool:
    parts = pattern.split("/")
    while parts and not re.search(r"\w", parts[-1]):
        parts.pop()  # `./.git/hooks/*` is what the folder holds; a bare `*` is no name
    last = parts[-1] if parts else ""
    ways = globs(last)
    pairs = ["/".join(p) for p in zip(parts, parts[1:])]  # `./.claude/plugins/x/*`
    inside = any(fnmatch(f, p) for f in INSIDE for p in pairs)
    if inside or any(fnmatch(f, w) for f in FOLDERS for w in ways):  # `./.claude*`
        return True
    hooks = any(fnmatch("hooks", w) for w in ways)
    if hooks and FOLDERS & set(parts):
        return True
    if hooks and last.startswith("hoo"):  # the pre-push guard's folder, by its name
        plain = any(re.match(r"\w", part) for part in parts[:-1])  # `src/hooks`
        return not plain and _reaches(rest, sought.places)
    names = [n.casefold() for n in sought.names] if last else []
    named = any(fnmatch(n, w) for n in names for w in ways)
    return named and _reaches(rest, sought.places)  # `find tests -name 'pre*'`


def _holds(word: str, told: set[str]) -> bool:
    if OTHER_HOOK.fullmatch(word):
        return False
    used = re.findall(r"\$\{?[!#]?(\w+)", word)
    return FOUND in word or any(name in told for name in used)


def _filled_by(words: list[str], told: set[str]) -> set[str]:
    """The variables a segment fills with a found name."""
    out = {w.split("=")[0].rstrip("+") for w in words if "=" in w and _holds(w, told)}
    rest = past_keywords(words)
    if rest[:1] == ["for"] and any(_holds(w, told) for w in rest[2:]):
        out.add(rest[1])
    if rest and rest[0] in FILLED:  # `find .. | while read f`, `done < <(find ..)`
        out |= {w for w in rest[1:] if not w.startswith("-")} | {"REPLY", "MAPFILE"}
    return out


def _writes_one(words: list[str], told: set[str]) -> bool:
    if any(REDIRECT.fullmatch(a) and _holds(b, told) for a, b in zip(words, words[1:])):
        return True  # `echo x > $(find ..)`
    rest = past_keywords(words)
    given = words[words.index(rest[0]) :] if rest else []  # with `of=..` of `dd`
    if not any(_holds(w, told) for w in given):
        return False  # `f=$(find ..)` alone runs nothing
    harmless = PRINTERS | FILLED | DECLARES | MOVES  # `walk` judges what follows a `cd`
    return not (rest[0] in harmless or reads_only(rest))
