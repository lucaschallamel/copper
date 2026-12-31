"""What holds at one point of a shell text: the folder, the variables, the files that it
wrote (US-427). A value may have several readings: a loop or a condition gives them."""

from __future__ import annotations

import itertools
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from shell_reader import END, Command

# between two words of a value, and before each item of a list; the reader leaves none
# in a text
GAP = END
LONGEST = 4096  # characters: no system opens a longer path
WAYS = 64  # values one word may take, from a `for`
SHORT = 200  # characters of a value that a pattern is tried on
BIG = 100_000  # characters of a filled-in word: `A=$A$A` doubles
# what one text may make the reader repeat: commands of functions, characters of values
# and of texts that a shell reads again. Past it neither is followed, so none is slow
WORK = 10_000
PER_WORK = 100  # characters
# before a name in `State.env`: programs see it. Kept there, so every copy has it
EXPORTED = "export "
SHOPT = "shopt "  # before an option of bash in `State.env`: it ends with its shell
FOLDERS = 16  # folders that the text may stand in at one point


def handed_on(env: dict[str, list[str]]) -> dict[str, list[str]]:
    """What a new shell gets of `env`: the options of `shopt` stay behind."""
    return {k: v for k, v in env.items() if not k.startswith(SHOPT)}


@dataclass
class State:
    here: str
    env: dict[str, list[str]] = field(default_factory=dict)
    alias: dict[str, str] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)  # written by this text
    # a guard's own; more than one when a condition leaves more than one reading
    notes: list[dict] = field(default_factory=lambda: [{}])
    functions: dict[str, list[Command]] = field(default_factory=dict)  # their bodies
    # the commands read so far of each function that was called; under "", the work
    # done; under "()", how many calls are open now
    calls: dict[str, int] = field(default_factory=dict)
    # for each function being read, what its `local` names held before
    locals: list[dict] = field(default_factory=list)
    # the other folders it may stand in: `for d in a b; do cd $d`
    places: list[str] = field(default_factory=list)
    # a guard's own answer to a `$(...)` that asks for git's branch in a folder: each
    # branch it may be on now, "" for one that git does not tell
    branches: Callable[[State, str], list[str]] | None = None
    # and what a program prints, given its words and what it reads; None: not known
    prints: Callable[[State, list[str], str | None], str | None] | None = None

    @property
    def folders(self) -> list[str]:
        return [self.here, *self.places]

    @folders.setter
    def folders(self, folders: list[str]) -> None:
        self.here, *self.places = list(dict.fromkeys(folders))[:FOLDERS]

    @staticmethod
    def copied(notes: list[dict]) -> list[dict]:
        return [
            {k: dict(v) if isinstance(v, dict) else v for k, v in note.items()}
            for note in notes
        ]

    def spend(self, work: int) -> None:
        self.calls[""] = self.calls.get("", 0) + work

    def tired(self) -> bool:
        return self.calls.get("", 0) > WORK

    def kept(self, values: list[str]) -> list[str]:
        """The values that are read on: `WAYS` of them, `BIG` characters in all."""
        if self.tired():
            return [value[:SHORT] for value in values[:1]]
        if sum(map(len, values)) > BIG:
            sizes = itertools.accumulate(map(len, values), initial=0)
            values = [v[:BIG] for v, size in zip(values, sizes) if size <= BIG]
        return values[:WAYS]

    def _answers(self) -> dict:
        kept = {"branches": self.branches, "prints": self.prints}
        return {"places": self.places, **kept}

    def noted(self) -> list[dict]:
        return self.copied(self.notes)

    def inside(self, env: dict | None = None) -> State:
        """For a subshell: its `cd` and variables end with it, its files do not."""
        now = dict(self.env if env is None else env)
        shared = (self.alias, self.files, self.notes, self.functions, self.calls)
        kept = self._answers()
        return State(self.here, now, *shared, **kept)

    def apart(self, env: dict | None = None) -> State:
        """For what may never run, or runs elsewhere: nothing it changes reaches the
        rest of the text."""
        own = (dict(self.alias), dict(self.files), self.noted())
        now = dict(self.env if env is None else env)
        more = (self.functions, self.calls)
        kept = self._answers()
        return State(self.here, now, *own, *more, **kept)

    def path(self, name: str) -> str:
        name = name.replace("\0", "")  # `$'\x00'`: no path holds one
        return os.path.normpath(os.path.join(self.here, os.path.expanduser(name)))


class Added(str):
    """What the call adds to a file that it did not write: the disk holds the rest."""


def joined(words: list[str]) -> str:
    """A list as one value, cut at `BIG`."""
    return "".join(GAP + word for word in words if word)[:BIG] or GAP


def items(value: str) -> list[str]:
    return value[1:].split(GAP) if value[:1] == GAP else [value]


def splitter(given: list[str] | None) -> re.Pattern | None:
    """Where the shell splits an unquoted value, by its `IFS`; None: nowhere."""
    signs = given[0] if given and given[0][:1] != "$" else " \t\n"
    return re.compile(f"[{re.escape(signs)}]+") if signs else None
