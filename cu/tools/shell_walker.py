"""Each program a shell text starts, with its real words, in the folder it starts in
(US-427, from the SP-134 prototype).

It follows `cd`, variables, loops, functions, wrappers (`sudo`, `timeout`) and texts
that a shell runs (`bash -c`, a heredoc, `echo ... | sh`). It knows nothing of git: a
guard judges each `Run` and may keep its own notes in `State.notes` for the runs that
follow."""

from __future__ import annotations

import itertools
import os
import re
from collections.abc import Generator, Iterator
from dataclasses import replace

from shell_arms import Arms, distinct
from shell_expand import expand, feds, printed, ways_of
from shell_follow import ARGUMENTS, MOVES, aliased, arguments, follow, looped
from shell_jobs import Jobs, piped
from shell_reader import Command, commands
from shell_starts import Run, handed, texts
from shell_state import BIG, EXPORTED, PER_WORK, WAYS, Added, State, handed_on
from shell_wrappers import ASSIGNED, KEYWORDS, folder, name_of, unwrap

# their program runs on another machine: a `git checkout` there changes nothing here
ELSEWHERE = {"docker", "docker-compose", "podman", "kubectl"}
COPIES = {"cp", "mv", "install"}
LATER = {"ssh", "trap"}  # the text runs there, or when the shell ends
DEEP = 4  # texts inside texts: `bash -c "bash -c ..."`
LONG = 1000  # commands read of one function
# what may stand before the command that reads the input
READS_NOTHING = {"set", "cd", "echo", "printf", "export", "shopt", "umask", "trap"}
READS_NOTHING |= {"[", "[[", "((", "test", "true", ":", "local", "declare", "sleep"}
OPEN = 20  # calls inside calls; a function past it is read as one never called


def _seen(prefix: list[str], words: list[str], state: State) -> dict[str, list[str]]:
    """The variables the program sees: copied only when needed, as long texts hold many
    commands."""
    given = [m for m in map(ASSIGNED.fullmatch, prefix) if m] if words else []
    if not given:
        return state.env
    marks = {EXPORTED + m[1]: [] for m in given}
    return {**state.env, **{m[1]: [m[2]] for m in given}, **marks}


def _place(prefix: list[str], state: State) -> State:
    """Where the program runs, when a wrapper says so."""
    names = set(map(name_of, prefix))
    away = folder(prefix) if names else None
    if away is None or not os.path.isdir(state.path(away)):  # `$X`, or not there yet
        return state.apart() if ELSEWHERE & names else state
    now = state.inside()
    now.folders = [now.path(away)]
    return now


def _runs_of(
    command: Command, state: State, depth: int
) -> Generator[Run, None, tuple[list[dict], bool]]:
    """The program a command starts, in each reading, and what that program starts.
    Returns the notes that hold where it fails, and whether it fails in each reading."""
    given = feds(command, state)
    writes = [w for t in command.writes for w in expand(t, state, command.inner)]
    read = [unwrap(way) for way in ways_of(command, state)]
    read = [(prefix, aliased(words, state)) for prefix, words in read]
    pairs = list(itertools.islice(itertools.product(read, given), WAYS))
    before, ends = state.noted() if len(pairs) > 1 else [], []
    undone, failed = [], True
    for (prefix, words), text in pairs:
        if before:  # each reading starts from what held before the command
            state.notes[:] = State.copied(before)
        place = _place(prefix, state) if words else state
        run = Run(words, writes, text, place, _seen(prefix, words, state))
        yield run
        if words:
            yield from _starts(run, depth)
        undone, failed = undone + run.undone, failed and run.failed
        ends.append(state.noted() if before else [])
    if before:
        state.notes[:] = distinct(ends)
    _write(command, read[-1][1], writes, given[0], state)
    follow(read, given[0], state)
    return undone, failed


def _write(
    command: Command, words: list[str], writes: list[str], fed: str | None, state: State
) -> None:
    """Keep the text of each file that the command writes, `tee`'s too."""
    said = printed(command, state) if writes else None
    kept = [(path, said, command.adds) for path in writes]
    if words[:1] == ["tee"]:
        adds = any(w == "--append" or re.match(r"-\w*a", w) for w in words)
        kept += [(w, fed, adds) for w in words[1:] if not w.startswith("-")]
    if words[:1] and words[0] in COPIES:  # `mv off.tmp off.sh`
        named = [w for w in words[1:] if w[:1] != "-"][-2:]
        moved = state.files.get(state.path(named[0])) if named[1:] else None
        kept += [(named[1], moved, False)] if moved is not None else []
    for name, text, adds in kept:
        path = state.path(name)
        before = state.files.get(path) if adds else None
        whole = f"{before}\n{text or ''}" if before else text or ""
        whole = before if before and len(whole) > BIG else whole
        rest = adds and (before is None or isinstance(before, Added))
        state.files[path] = Added(whole) if rest else str(whole)


def _starts(run: Run, depth: int) -> Iterator[Run]:
    """What the function, or each program that this one starts, runs."""
    state = run.state
    if run.words[0] in state.functions and not state.tired():
        if state.calls.get("()", 0) < OPEN:
            yield from _called(run, depth)
    for started in [run, *handed(run)]:
        if started is not run:
            yield started
        for text, given in texts(started):
            if state.tired():
                return
            state.spend(len(text) // PER_WORK + 1)
            inner = _within(started)
            # `B=main eval ...`: `B` ends with the call
            own = _own(started) if inner is run.state else {}
            before = {name: inner.env.get(name) for name in own}
            inner.env.update(own)
            yield from _given(given, _reading(text, started), inner, depth + 1)
            _restore(before, inner)


def _reading(text: str, run: Run) -> list[Command]:
    """The commands of the text; the first one that reads gets what the shell reads:
    `find ... | sh -c 'set -e; xargs rm'`."""
    found = commands(text)
    if not run.fed or text == run.fed:
        return found
    for command in found:
        own = (command.fed, command.reads, command.source) != (None, None, None)
        words = [w for w in command.words if not ASSIGNED.match(w)]
        if not own and words and words[0] not in READS_NOTHING:
            command.fed = run.fed
            break
    return found


def _own(run: Run) -> dict[str, list[str]]:
    """The variables that stand before the program: `B=main f`."""
    held = run.state.env
    return {k: v for k, v in run.env.items() if v is not held.get(k)}


def _restore(before: dict[str, list[str] | None], state: State) -> None:
    for key, value in before.items():
        state.env.pop(key, None)
        if value is not None:
            state.env[key] = value


def _named(command: Command) -> str | None:
    """The function that `f()` or `function f` names."""
    if command.words[:1] == ["function"] and len(command.words) > 1:
        return command.words[1]
    return command.words[-1] if command.function else None


def _body(found: list[Command], at: int) -> tuple[list[Command], int]:
    """The `{ ... }` or `( ... )` of the function that the command at `at` names, and
    the place after it."""
    opened, words = 0, found[at].words
    kept = words[:1] == ["function"] and len(words) > 2
    first = [replace(found[at], words=words[2:], function=False)] if kept else []
    body: list[Command] = []
    for command in [*first, *found[at + 1 : at + LONG]]:
        if body and opened <= 0 and command.low <= found[at].level:
            break
        lead = list(itertools.takewhile(KEYWORDS.__contains__, command.words))
        opened += lead.count("{") - lead.count("}")
        body.append(command)
    return body, at + 1 + len(body) - len(first)


def _given(
    words: list[str] | None, found: list[Command], state: State, depth: int
) -> Iterator[Run]:
    """What the commands run, with `words` as their `$1`, `$2`; None: those of now."""
    if words is None:
        yield from _walk(found, state, depth)
        return
    before = {k: state.env[k] for k in ARGUMENTS if k in state.env}
    arguments(words, state)
    yield from _walk(found, state, depth)
    for name in ARGUMENTS:
        state.env.pop(name, None)
    state.env.update(before)


def _size(body: list[Command]) -> int:
    """Its commands, those in `$(...)` too."""
    return 1 + sum(1 + sum(map(_size, command.inner)) for command in body)


def _called(run: Run, depth: int) -> Iterator[Run]:
    """What a function of this text runs, with the arguments of this call."""
    state, name = run.state, run.words[0]
    body = state.functions.pop(name)  # so one that calls itself ends
    size = _size(body)
    state.spend(size)
    for key, more in ((name, size), ("()", 1)):
        state.calls[key] = state.calls.get(key, 0) + more
    own = _own(run)  # like the `local` names, they end with the call
    state.locals.append({k: state.env.get(k) for k in own})
    state.env.update(own)
    yield from _given(run.words[1:], body, state, depth)
    state.calls["()"] -= 1
    _restore(state.locals.pop(), state)
    state.functions.setdefault(name, body)


def _within(run: Run) -> State:
    """`eval` and `source` run in this shell, any other text in its own."""
    name = name_of(run.words[0])
    if name in ("eval", "source", "."):
        return run.state
    env = handed_on(run.env)
    return run.state.apart(env) if name in LATER else run.state.inside(env)


def _command(
    command: Command, state: State, depth: int
) -> Generator[Run, None, tuple[list[dict], bool]]:
    """What the command runs, its `$(...)` first; returns what `_runs_of` does."""
    for inner in command.inner:
        yield from _walk(inner, state.inside(), depth)
    return (yield from _runs_of(command, state, depth))


def _walk(found: list[Command], state: State, depth: int) -> Iterator[Run]:
    if depth > DEEP:
        return
    looped(found)
    outside: list[tuple[int, list[str], dict]] = []  # a `cd` in `( ... )` ends with it
    level = at = 0
    arms, jobs = Arms(state), Jobs(found, state)
    while at < len(found):
        command, name = found[at], _named(found[at])
        while outside and command.low <= outside[-1][0]:
            _, state.folders, state.env = outside.pop()
        arms.settle(command.operator)
        if not name:  # first, as it closes a condition: `[ x ] && B=c`, then `( ... )`
            arms.enter(command)
        jobs.enter(found, at)
        level = min(level, command.low)
        for inner in range(level, command.level):
            outside.append((inner, state.folders, dict(state.env)))
        level = command.level
        if name:  # its body is read when it is called
            state.functions[name], at = _body(found, at)
            state.calls.pop(name, None)
            continue
        before = state.folders
        undone, failed = yield from _command(command, state, depth)
        if command.words[:1] and command.words[0] in MOVES and piped(found, at):
            state.folders = before
        arms.leave(command, undone, failed)
        at += 1
    if outside:
        _, state.folders, state.env = outside[0]
    arms.settle("")
    arms.finish()


def walk(text: str, state: State) -> Iterator[Run]:
    """Each `Run` of `text`, in order. `state` moves on with them. A function that is
    never called comes last: the text may run it in a way that is not read here."""
    known = set(state.functions)
    yield from _walk(commands(text), state, 0)
    while True:
        left = state.functions.keys() - known - state.calls.keys()
        if not left:
            return
        known |= left  # once each: a function may define it again
        for name in sorted(left):
            yield from _walk(state.functions[name], state.apart(), 1)
