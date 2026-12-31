"""A command's words as the shell fills them in: variables, lists, defaults, `$(...)`,
the split of an unquoted value (US-427). `shell_walker.py` follows what the command then
starts; what the text does not explain stays in the word, with its `$`."""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable
from pathlib import Path

from shell_follow import follow
from shell_params import BRANCH, FORM, asked_in, changed, chosen
from shell_reader import END, VAR, Command, commands
from shell_state import BIG, GAP, PER_WORK, WAYS, State, items, joined, splitter
from shell_wrappers import ASSIGNED, unwrap

SEEN = re.compile(VAR + "([^" + END + "]*)" + END)
FORMAT = re.compile(r"%[-\d.]*[bdqs]")  # what `printf` fills in
# what may stand beside the `echo`s of a `$(...)` that prints one of them
CHOOSES = {"[", "[[", "((", "test", "true", "false", ":", "cd", "case", "esac", "exit"}
QUIET = {"-q", "--quiet", "--silent", "-v"}  # `grep -q`, `command -v`
NEXT_CASE = {";;", ";&", ";;&"}
TOP = ["git", "rev-parse", "--show-toplevel"]
# a NUL ends a name for `xargs -0`, as a line does; `\033` is another character
ESCAPE = re.compile(r"\\(?:(t)|0(?![0-7]))")


def _filled(text: str, state: State) -> list[str]:
    """The text after an operator, such as `:-`, in each reading."""
    read = commands("_ " + text)
    ways = [expand(w, state, read[0].inner) for w in read[0].words[1:]]
    return [" ".join(way) for way in itertools.islice(itertools.product(*ways), WAYS)]


def _item(name: str, index: str, state: State) -> list[str] | None:
    """`${name[index]}`."""
    values = state.env.get(name)
    if values is None:
        return None
    if index == "@":
        return [joined(items(v)) for v in values]
    if index == "*":
        return [" ".join(items(v)) for v in values]
    at = int(index)
    return [v[at] for v in map(items, values) if -len(v) <= at < len(v)] or None


def _value(name: str, state: State) -> list[str] | None:
    """What the variable, or the `{...}` form of one, stands for; None: not known."""
    if name in ("@", "*"):
        return _item("@", name, state)
    if name in state.env:
        return [items(v)[0] for v in state.env[name]]
    form = FORM.fullmatch(name)
    if not form:
        return {"HOME": [str(Path.home())], "PWD": [state.here]}.get(name)
    name, index, operator, text = form.groups()
    if index:
        return _item(name, index, state)
    given = _value(name, state)
    if operator[-1] == "?":
        return given
    if operator[-1] in "-=+":
        values = chosen(name, given, operator, text, lambda t: _filled(t, state))
        if operator[-1] == "=":
            state.env[name] = values
        return values
    return given and changed(given, operator, text, lambda t: _filled(t, state))


def _readings(name: str, state: State, inner: list) -> list[str]:
    """What stands for one mark of a word: a variable or a `$(...)`."""
    marked, name = name[:1] == VAR, name.lstrip(VAR)
    if re.fullmatch(r"\(\d+\)", name):
        return _said(inner[int(name[1:-1])], state)
    if marked and name in state.env:  # `$A` of a list: zsh gives all of it
        return state.env[name] or ["$" + name]
    # `$3` of two arguments is empty
    known = name.isdigit() and name != "0" and "@" in state.env
    return _value(name, state) or ([""] if known else ["$" + name])


def _spelt(word: str, state: State, inner: list, split: bool) -> list[str]:
    """The word in each reading; `split` puts a `GAP` where the shell splits it."""
    ways, size = [], 0  # characters filled in
    for i, part in enumerate(SEEN.split(word)):  # text, name, text, name, ...
        if size > BIG:
            break
        if i % 2 == 0:
            ways.append([part])
            continue
        values = state.kept(_readings(part, state, inner))
        size += sum(map(len, values))
        cut = splitter(state.env.get("IFS")) if split and part[:1] == VAR else None
        if cut:  # unquoted
            values = [v if v[:2] == "$(" else cut.sub(GAP, v) for v in values]
        ways.append(values)
    if len(ways) == 1 and len(ways[0]) == 1:  # most words: nothing to fill in
        return ways[0]
    spelt = _within_big(itertools.islice(itertools.product(*ways), WAYS))
    state.spend(sum(map(len, spelt)) // PER_WORK)
    return spelt


def _within_big(ways: Iterable[tuple[str, ...]]) -> list[str]:
    """Each way as one text, until `BIG` is passed: no word grows without end."""
    spelt, size = [], 0
    for parts in ways:
        if size > BIG:
            break
        text = ""
        for part in parts:
            if len(text) > BIG:
                break
            text += part
        spelt.append(text)
        size += len(text)
    return spelt


def expand(word: str, state: State, inner: list) -> list[str]:
    """The word in each reading, whole: a file's name, a value."""
    ways = _spelt(word, state, inner, split=False)
    return [w.lstrip(GAP).replace(GAP, " ") if GAP in w else w for w in ways]


def _assigned(word: str, state: State, inner: list) -> list[list[str]]:
    name, _, value = word.partition("=")
    if value[:1] == GAP:  # `A=(a b)`
        return [[f"{name}={way}"] for way in _spelt(value, state, inner, split=True)]
    return [[f"{name}={way}"] for way in expand(value, state, inner)]


def fields(word: str, state: State, inner: list) -> list[list[str]]:
    """The word in each reading, as the words that the shell makes of it."""
    if ASSIGNED.match(word):
        return _assigned(word, state, inner)
    unquoted = VAR + VAR in word
    ways = _spelt(word, state, inner, split=True)
    return [
        [w for w in way.split(GAP) if w]
        if GAP in way or (unquoted and not way)
        # a quoted empty word stays one
        else [way]
        for way in ways
    ]


def ways_of(command: Command, state: State) -> list[list[str]]:
    """The command's words in each reading."""
    spelt = [fields(w, state, command.inner) for w in command.words]
    if command.words[:1] == ["for"]:  # one loop over every value, not one loop each
        return [[w for ways in spelt for way in ways for w in way]]
    ways = itertools.islice(itertools.product(*spelt), WAYS)
    return [[w for some in way for w in some] for way in ways]


def _silent(command: Command, words: list[str]) -> bool:
    """It prints nothing: a test, a pattern of a `case`, `grep -q`."""
    quiet = command.operator in NEXT_CASE or bool(QUIET & set(words))
    return not words or words[0] in CHOOSES or quiet


def _branch(inner: list[Command], state: State) -> list[str]:
    """The branch, in each reading, for a `$(...)` that asks git for it; one that is not
    known stays a question, as `BRANCH` reads it. What stands after `||` is for a git
    that cannot tell."""
    if not any("git" in command.words for command in inner):
        return []
    first = itertools.takewhile(lambda c: c.operator != "||", inner)
    ways = [[unwrap(way)[1] for way in ways_of(c, state)] for c in first]
    folders = [
        asked_in(way) for way in itertools.islice(itertools.product(*ways), WAYS)
    ]
    if None in folders:
        return []
    said: list[str] = []
    for folder in dict.fromkeys(folders):
        place = f" -C {state.path(folder)}" if folder else ""
        known = state.branches(state, folder) if state.branches else [""]
        said += [name or f"$(git{place} branch --show-current)" for name in known]
    return list(dict.fromkeys(said))[:WAYS]


def _said(inner: list[Command], state: State) -> list[str]:
    """What a `$(...)` leaves in the word: each text it may print; what is not known
    of it stays, as text."""
    asked = _branch(inner, state)
    if asked:
        return asked
    if any(command.words[:1] == ["cd"] for command in inner):
        state = state.inside()  # `$(cd d && pwd)`: the `cd` ends with it
    piped = {id(command.source) for command in inner}
    said: list[list[str]] = []
    every: list[str] = []
    unknown, sure, before = [], True, ""
    for command in inner:
        ways = [unwrap(way)[1] for way in ways_of(command, state)]
        shown, silent = " ".join(ways[0]), _silent(command, ways[0])
        known = _texts(command, ways, state)
        # `git branch --show-current || echo main`: git knows its branch
        if command.operator == "||" and BRANCH.fullmatch(f"$({before})"):
            continue
        if known and id(command) not in piped:  # else the next one reads it
            said.append(known)
        elif not known and (not silent or ways[0][:1] == ["cd"]):
            unknown.append(shown)
        if ways[0][:1] == ["cd"]:
            follow([([], way) for way in ways], None, state)
        # `a || b` prints one of the two, not both
        sure = sure and command.operator != "||" and not (silent and ways[0])
        before = shown
        every.append(shown)
    if said and all(text.startswith("cd") for text in unknown):
        if sure:  # they all print
            whole = itertools.islice(itertools.product(*said), WAYS)
            return ["\n".join(way) for way in whole]
        unknown = []
    if not said:
        return ["$(" + "; ".join(every) + ")"]
    rest = ["$(" + "; ".join(unknown) + ")"] if unknown else []
    return [text for texts in said for text in texts][:WAYS] + rest


def _texts(command: Command, ways: list[list[str]], state: State) -> list[str]:
    """What the command prints, in each reading that is known."""
    texts = (_prints(command, words, state) for words in ways)
    return list(dict.fromkeys(t.strip("\n") for t in texts if t is not None))


def top_of(folder: str) -> str | None:
    """The top folder of the repository that the folder lies in."""
    here = Path(folder)
    tops = (p for p in (here, *here.parents) if (p / ".git").exists())
    return next((str(top) for top in tops), None)


def _prints(command: Command, words: list[str], state: State) -> str | None:
    if not words and command.reads is not None:  # `$(< f)`
        return fed(command, state)
    if words[:1] in (["cat"], ["tee"]):
        reads = words[1:] if words[0] == "cat" else []
        if len(reads) > 1:
            return None
        return state.files.get(state.path(reads[0])) if reads else fed(command, state)
    if words[:1] == ["pwd"]:
        return state.here
    if words == TOP:
        return top_of(state.here)
    if words[:1] not in (["echo"], ["printf"]):
        return state.prints and state.prints(state, words, fed(command, state))
    if words[0] == "printf":
        text = _formatted(words[2 if words[1:2] == ["--"] else 1 :])
    else:
        flags = 1 + (re.fullmatch(r"-[neE]+", " ".join(words[1:2])) is not None)
        text = " ".join(words[flags:])
    if words[0] == "printf" or "e" in "".join(words[1:flags]):
        text = ESCAPE.sub(lambda at: "\t" if at[1] else "\n", text)
    return text.replace("\\n", "\n")


def _formatted(words: list[str]) -> str:
    """`printf` repeats its first word until the others are used."""
    text, given = "".join(words[:1]), words[1:]
    takes = len(FORMAT.findall(text))
    if not takes:
        return text
    parts = []
    for at in range(0, max(len(given), 1), takes):
        values = iter(given[at : at + takes])
        parts.append(FORMAT.sub(lambda _, v=values: next(v, ""), text))
    return "".join(parts)


def printed(command: Command, state: State) -> str | None:
    """What an `echo`, a `printf` or a `cat` of text known here prints."""
    return _prints(command, unwrap(ways_of(command, state)[0])[1], state)


def feds(command: Command, state: State) -> list[str | None]:
    """What the command reads, in each reading: a heredoc, a here-string, a file, a
    pipe. Never empty."""
    if command.reads is not None:
        names = expand(command.reads, state, command.inner)
        found = [state.files.get(state.path(name)) for name in names]
    elif command.fed is not None:  # `<<< "$B"`
        held = VAR in command.fed
        found = expand(command.fed, state, command.inner) if held else [command.fed]
    elif command.source is None:
        return [None]
    else:
        ways = [unwrap(way)[1] for way in ways_of(command.source, state)]
        found = [_prints(command.source, words, state) for words in ways]
    return list(dict.fromkeys(found)) or [None]


def fed(command: Command, state: State) -> str | None:
    return feds(command, state)[0]
