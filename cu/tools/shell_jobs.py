"""Where a list starts and ends in a shell text: what `&` undoes, and what is part of
a pipeline (US-427, US-428)."""

from __future__ import annotations

import itertools

from shell_reader import Command
from shell_state import State
from shell_wrappers import KEYWORDS

GOES_ON = {"&&", "||", "|", "|&"}  # the list, or the pipeline, goes on


class Jobs:
    """`cd d && x &` runs in a shell of its own: what it changes ends with it."""

    def __init__(self, found: list[Command], state: State) -> None:
        self.state, self.starts = state, {}
        self.outer: list[dict] = []  # the starts outside each `{` that is open
        self.any = any(command.operator == "&" for command in found)
        # of each `{` that is open: is it fed by a pipe, and what held before it
        self.groups: list[tuple[bool, list[str], dict]] = []
        self.pipes = any(command.source for command in found)

    def _group(self, found: list[Command], at: int) -> None:
        """`{ cd d; x; } | y`: a group in a pipeline runs in a shell of its own."""
        fed = found[at].source is not None
        for word in itertools.takewhile(KEYWORDS.__contains__, found[at].words):
            if word == "{":
                self.groups.append((fed, self.state.folders, dict(self.state.env)))
                fed = False
            elif word == "}" and self.groups:
                own, folders, env = self.groups.pop()
                if own or piped(found, at):
                    self.state.folders, self.state.env = folders, env

    def enter(self, found: list[Command], at: int) -> None:
        command = found[at]
        if self.pipes:
            self._group(found, at)
        if not self.any:  # most texts: nothing to copy
            return
        if command.operator == "&" and command.low in self.starts:
            self.state.folders, self.state.env = self.starts[command.low]
        if command.words[:1] == ["}"] and self.outer:
            self.starts = self.outer.pop()
            return
        if command.operator not in GOES_ON:
            self._save(command)
        if command.words[:1] == ["{"]:  # `cd d && { x & y; }`: a list of its own
            self.outer.append(dict(self.starts))
            self._save(command)

    def _save(self, command: Command) -> None:
        for level in range(command.low, command.level + 1):
            self.starts[level] = (self.state.folders, dict(self.state.env))


def piped(found: list[Command], at: int) -> bool:
    """The command is a part of a pipeline: `cd d | cat` moves nothing."""
    command = found[at]
    after = found[at + 1].source if at + 1 < len(found) else None
    # `x | (cd d; y)`: it opens a group, and the group is the part
    alone = command.source is not None and command.level == command.source.level
    return alone or after is command
