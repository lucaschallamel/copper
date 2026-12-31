"""What an inline program, or a file the call writes and then runs, changes (US-428).

It reads the calls that open a file for writing, remove it or move it. A guarded name
anywhere else in the text, such as a string that is replaced, changes nothing."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from fnmatch import fnmatch
from pathlib import Path

from push_guard_programs import ENTERS, PROGRAMS
from push_guard_values import LOOP
from self_guard_comments import readings
from self_guard_helpers import Helpers
from self_guard_signs import ADDED, ASSIGNED, RENAMED, Place
from self_guard_state import run_git
from self_guard_values import Values
from self_guard_words import landed
from shell_expand import top_of
from shell_starts import Run, language
from shell_wrappers import name_of

# whose first argument is the file that changes; Node's also with `Sync`
FIRST = (
    r"remove|unlink|rmdir|removedirs|rmtree|truncate|chmod|chown|rm|rm_rf|rm_f|delete"
)
FIRST += r"|rimraf|writeFile|appendFile|outputFile|writeJson|createWriteStream"
FIRST += r"|file_put_contents|writeTextFile"
MOVES = r"rename|renames|replace|move|mv"  # both of them
COPIES = r"copy|copy2|copyfile|copytree|copyFile|cp|cp_r|symlink|link"  # the second one
METHODS = r"write_text|write_bytes|symlink_to|hardlink_to"  # of the path before it
OPENS = r"open|fopen"
CALL = re.compile(
    rf"(?<!\w)(?P<fn>(?:{FIRST}|{MOVES}|{COPIES}|{METHODS}|{OPENS}|write)(?:Sync)?)"
    r"[ \t]*\("
)
# `readdirSync(d).forEach((f) =>`, `Dir["x/*"].each { |f|`
EACH = (
    r"\.(?:(?:forEach|map)\(\s*(?:async\s*)?(?:function\s*)?\(?|each\s*(?:\{|do)\s*\|)"
)
EACH += r"\s*(?P<item>\w+)"
STEP = re.compile(f"{LOOP}|{ASSIGNED.pattern}|{ADDED}|{CALL.pattern}|{EACH}")
KIND = {
    **dict.fromkeys(FIRST.split("|"), "first"),
    **dict.fromkeys(MOVES.split("|"), "moves"),
    **dict.fromkeys(COPIES.split("|"), "copies"),
    **dict.fromkeys(METHODS.split("|"), "method"),
    **dict.fromkeys(OPENS.split("|"), "opens"),
}
# a function of one of these takes the path as a word: `os.remove(p)`, not `p.unlink()`
MODULE = re.compile(
    r"(?:^|\.)(?:os|shutil|fs|fsp|fse|promises|fsPromises|File|FileUtils|Deno|Bun|io|codecs)$"
    r"|require\([^)]*\)(?:\.promises)?$"
)
OF_PATH = {"unlink", "rmdir", "chmod", "rename", "replace", "write_text", "write_bytes"}
OF_PATH |= {"symlink_to", "hardlink_to", "open"}
WRITES = re.compile(r"[rbt]*[wax+][rwabtx+]*|O_(?:WRONLY|RDWR|TRUNC|CREAT|APPEND)")
MODE = re.compile(r"\bmode\s*=\s*['\"]([a-z+]+)['\"]")
RUNNABLE = re.compile(  # the hook still runs
    r"\s*0?o?[4-7]?7[0-7]{2}\b|[^\n;~]*?(?:\bS_IX|\|\s*0?o?1[01]{2}\b)"
)
PERL = re.compile(  # `open(my $f, '>', "x")`, `open F, ">x"`, `unlink "x"`
    r"(?<!\w)(?:open\b[^;]{0,80}?,\s*['\"]\+?>{1,2}['\"]?\s*,?\s*|unlink\s+)(?=[^;\s])"
)
PERL_ONE = re.compile(  # `open(F, ">x")`
    r"(?<!\w)open\b[^;]{0,80}?,\s*(['\"])\+?>{1,2}\s*([^'\"\s]+)\1"
)
# Ruby and Perl need no brackets: `File.delete "x"`, `chmod 0644, "x"`
BARE = re.compile(
    STEP.pattern.replace(r"[ \t]*\(|", r"(?:[ \t]*\(|[ \t]+(?=['\"$\d]))|")
)
JOINED = re.compile(r"-(?![mMIxCWX])[a-zA-Z0-9]*[ceE]|--eval=[\s\S]*")  # `-uc`, `-we`
INLINE = {"-c", "-e", "-E", "-p", "-pe", "-r", "--eval", "--print", "eval"}
VALUED = {"-W", "-X", "-m", "--require", "-I", "-M"}
LOADS = re.compile(r"(?:\bimport\s+|\brequire\(\s*['\"])([\w./-]+)")
BACK = 500  # characters before a dot in which the path stands
CALLS = 1000  # calls read of one program
FEW = 8  # folders entered one after the other
NO_BRACKETS = {"ruby", "perl"}
TESTS = ("test_*.py", "*_test.py", "conftest.py")  # what a bare `pytest` collects


def program(run: Run) -> str:
    """The interpreter that this program is, or that a file written here names."""
    name = name_of(run.words[0])
    name = language(run) or ("python" if name == "pytest" else name)
    return name if PROGRAMS.fullmatch(name) else ""


def texts(run: Run) -> list[tuple[str, list[str]]]:
    """Each text that the interpreter runs, with the words it is given."""
    files, words = run.state.files, run.words
    own = files.get(run.state.path(words[0]))
    if own is not None:  # `./x.py`, written earlier in the call
        return [(own, words)]
    if name_of(words[0]) == "pytest":
        named = [w for w in words[1:] if not w.startswith("-")]
        return [(t, []) for path, t in files.items() if _collected(path, named, run)]
    i = 1
    while i < len(words) and (words[i][:1] == "-" != words[i] or words[i] == "eval"):
        if words[i].startswith("--eval="):
            return [(words[i][len("--eval=") :], [words[0], *words[i + 1 :]])]
        if words[i] in INLINE or JOINED.fullmatch(words[i]):
            given = [words[0], *words[i + 2 :]]
            return [(text, given) for text in words[i + 1 : i + 2]]
        if words[i][:2] == "-c" and len(words[i]) > 2:  # `python3 -cimport os; ..`
            return [(words[i][2:], words[i:])]
        if words[i] == "-m":
            return []
        i += 2 if words[i] in VALUED else 1
    if i >= len(words) or words[i] in ("-", "/dev/stdin"):
        return [(run.fed, words[i:])] if run.fed else []
    given = words[i:]
    if name_of(words[0]) == "node":  # its own name comes first
        given = ["node", *given]
    pattern = run.state.path(words[i])
    return [(text, given) for path, text in files.items() if fnmatch(path, pattern)]


def imported(text: str, run: Run) -> list[str]:
    """The files written in this call that the program loads: `import f`."""
    names = {name + end for name in LOADS.findall(text) for end in (".py", ".js", "")}
    files = run.state.files
    return [files[p] for p in map(run.state.path, sorted(names)) if p in files]


def _collected(path: str, named: list[str], run: Run) -> bool:
    if named:
        return path in map(run.state.path, named)
    below = Path(run.state_here) in Path(path).parents
    return below and any(fnmatch(Path(path).name, test) for test in TESTS)


def _place(text: str, run: Run) -> Place:
    """Where the program runs, its file, and what the call hands to it."""

    def asks(flag: str, path: str) -> str | None:
        if flag == "--show-toplevel":
            return top_of(run.state_here)
        if flag not in ("--git-path", "--git-dir", "--git-common-dir"):
            return None
        said = run_git(["rev-parse", flag, *filter(None, [path])], run.state_here)
        return os.path.join(run.state_here, said) if said else None

    file = next((p for p, own in run.state.files.items() if own == text), "")
    fed = None if run.fed == text else run.fed
    return Place(run.state_here, file, fed, {**run.env, "PWD": ["."]}, asks)


def changed(
    text: str, name: str, given: list[str], run: Run
) -> tuple[list[str], Callable[[str, int], list[str]]]:
    """Each path that the program changes; and what fills the names in a command
    that it starts."""
    held = lambda path: run.state.files.get(run.state.path(path))  # noqa: E731
    place, paths, fills = _place(text, run), [], []
    for way in readings(text, name):
        values = Values(way, given, held, place)
        helpers = Helpers(values)
        paths += _changes(way, name, values, helpers)
        fills.append(helpers.command)
    fill = lambda words, at: [w for own in fills for w in own(words, at)]  # noqa: E731
    return paths, lambda words, at: list(dict.fromkeys(fill(words, at)))


def _changes(text: str, name: str, values: Values, helpers: Helpers) -> Iterator[str]:
    left = CALLS
    moves = [(m.start(), m.end(1), m.start(1)) for m in ENTERS.finditer(text)]
    writes: list[tuple[list[str], str, int]] = []
    opens = list(PERL.finditer(text)) if name == "perl" else []
    bare = name in NO_BRACKETS
    values.modules = {n for m in RENAMED.findall(text) for n in m if n}
    for step in (BARE if bare else STEP).finditer(text):
        while opens and opens[0].start() < step.start():  # with the names of there
            yield from values.at(opens.pop(0).end())
        helpers.reach(step.start())
        values.now = step.start()
        if not step["fn"]:
            _noted(step, values, helpers)
            continue
        left -= 1
        if left < 0:
            break
        entered = [at for start, _, at in moves if start < step.start()]
        folders = _folders(entered, values)
        paths = _paths(step, values, bare)
        writes += [(folders, path, step.start()) for path in paths]
    helpers.reach(len(text))
    if name == "perl":
        for step in opens:
            yield from values.at(step.end())
        yield from (step[2] for step in PERL_ONE.finditer(text))
    for folders, path, at in writes:
        for whole in helpers.filled(path, at):
            yield from (os.path.join(folder, whole) for folder in folders)


def _folders(entered: list[int], values: Values) -> list[str]:
    """Where a path starts after `chdir("docs")`, `chdir("..")`: in one after the
    other, or in the last alone, as another function may hold the first. The
    folder of `with contextlib.chdir(d)` ends with its block."""
    if not entered:
        return [""]
    whole = [""]
    for at in entered[-FEW:]:
        whole = [os.path.join(a, b) for a in whole for b in values.at(at)][:FEW]
    ends = [""] if "contextlib" in values.text else []
    return list(dict.fromkeys(whole + values.at(entered[-1]) + ends))


def _noted(step: re.Match, values: Values, helpers: Helpers) -> None:
    """A name that is set, or that a loop gives."""
    if step["list"]:
        values.add(step)
    elif step["item"]:
        owner, start = _owner(values.text, step.start() + 1)
        values.each(step["item"], owner, start, step.start())
    elif not helpers.signs(step.start()):
        values.note(step)


def _paths(step: re.Match, values: Values, bare: bool) -> list[str]:
    fn, text, at = step["fn"], values.text, step.end()
    fn = fn[:-4] if fn.endswith("Sync") else fn
    owner, start = _owner(text, step.start())
    if step[0][-1:] != "(" and values.plain.text[step.start()] == " ":
        return []  # a comment
    module = not owner or MODULE.search(owner) is not None
    module = module or owner.partition(".")[0] in values.modules
    if fn == "write":  # `File.write(p, ..)`, not `f.write(..)`
        kind = "first" if owner in ("File", "Bun", "IO") else ""
    else:
        kind = KIND[fn]
    if kind == "" or (not module and fn not in OF_PATH):
        return []
    words = values.words(at)
    if module:
        if fn == "chmod" and bare:  # the mode comes first
            return [] if RUNNABLE.match(text, at) else sum(words[1:], [])
        return _of_function(kind, words, text, at)
    if fn == "replace" and len(words) != 1:  # a string's, not a path's
        return []
    if kind == "opens" and not _writes(words[:1], text, at):
        return []
    if fn == "chmod" and RUNNABLE.match(text, at):
        return []
    own = values.at(start, end=step.start() - 1)
    return own + (words[0] if kind == "moves" and words else [])


def _of_function(kind: str, words: list[list[str]], text: str, at: int) -> list[str]:
    if kind == "method" or not words:
        return []
    if kind == "opens":
        return words[0] if _writes(words[1:2], text, at) else []
    if kind == "first":
        runs = (
            RUNNABLE.match(text, text.find(",", at) + 1) and "chmod" in text[:at][-8:]
        )
        return [] if runs else words[0]
    # an empty target is no path: `text.replace(/a/g, '')`
    targets = [t for to in words[1:2] for t in to if t]
    into = [p for t in targets for p in landed(words[0], t, ".")]
    return into if kind == "copies" else words[0] + into


def _writes(mode: list[list[str]], text: str, at: int) -> bool:
    """`open(p, "w")`, `open(p, mode="a")`, `os.open(p, os.O_WRONLY)`."""
    named = MODE.search(text, at, at + BACK)
    given = [m for ways in mode for m in ways]
    if named and named.start() < (text.find(")", at) + 1 or at + BACK):
        given.append(named[1])
    raw = text[at : text.find(")", at) + 1]
    return (
        "O_" in raw
        and WRITES.search(raw) is not None
        or any(map(WRITES.fullmatch, given))
    )


def _owner(text: str, at: int) -> tuple[str, int]:
    """What stands before the dot of a method, and where it starts: `Path("x")`."""
    if at < 1 or text[at - 1] != ".":
        return "", at
    i, least = at - 1, max(0, at - BACK)
    while i > least:
        depth = 0
        while i > least and (depth or text[i - 1] in ")]"):
            i -= 1
            depth += (text[i] in ")]") - (text[i] in "([")
        word = re.search(r"[\w$@.]*\Z", text[least:i])
        i -= len(word[0]) if word else 0
        if text[i : i + 1] != "." or text[i - 1 : i] not in (")", "]"):
            break
    return text[i : at - 1], i
