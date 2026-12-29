"""What a condition may leave: every value that an arm of an `if`, of a `case` or of
`[ ... ] && ...` gives a variable, and every branch it may end on (US-427).

The text does not say which arm runs, so what follows is read with all of them. A loop
is read once, and as one that runs."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

from shell_reader import Command
from shell_state import WAYS, State
from shell_wrappers import ASSIGNED, KEYWORDS

CHAINS = {"&&", "||"}
NEXT_CASE = {";;", ";&", ";;&"}
# after `&&` and another program (`cd x && ...`) the next command is taken to run
TESTS = {"[", "[[", "((", "test", "grep"}
# what each ends; the text goes on after it with what holds there
JUMPS = {"break": "loop", "continue": "loop", "return": "body", "exit": ""}
NOTES = 32  # readings kept of a guard's notes
Left = tuple  # the folders, the variables and the notes at one point


@dataclass
class _Choice:
    kind: str  # `if`, `case`, `chain`, `loop`, or `body`: the whole list of commands
    before: Left
    level: int  # how many `(` it stands in
    ends: list[Left] = field(default_factory=list)
    all: bool = False  # one of its arms always runs: `else`, `*)`
    gone: bool = False  # this arm has jumped out
    braces: int = 0  # open in a chain: `[ x ] && { ...; }`
    after_or: bool = False  # this arm of a chain stands after `||`
    pattern: str = "next"  # of a `case`: `next` to come, `last` just read, or none


def _lead(command: Command) -> list[str]:
    return list(itertools.takewhile(KEYWORDS.__contains__, command.words))


class Arms:
    """The conditions open in one list of commands. `enter` comes before each command
    is read, `leave` after it, `finish` after the last one."""

    def __init__(self, state: State) -> None:
        self.state = state
        self.open = [_Choice("body", ([], {}, []), 0)]
        self.tested = False  # the last command was a test
        self.failed = False  # it surely failed: what `||` joins to it runs
        self.undone: list[dict] = []  # the notes that hold where it failed

    def enter(self, command: Command) -> None:
        lead = _lead(command)
        self._chain(command, lead)
        for word in lead:
            self._keyword(word, command.level)
        self._case(command, command.words[len(lead) :])

    def settle(self, operator: str) -> None:
        """Before each command. The notes are those of a success, which is what `&&`
        joins; `||` joins the failure, and after anything else both may hold."""
        if operator == "&&" or not self.undone:
            return
        ends = [self.undone]
        if operator != "||" or not self.failed:
            # the surer one first: only so many readings are kept
            ends.insert(int(self.failed), self.state.noted())
        self.state.notes[:] = distinct(ends)
        self.undone = []

    def _outcome(self, joined: bool, undone: list[dict], failed: bool) -> None:
        self.undone += undone
        self.failed = failed or (joined and self.failed)

    def leave(self, command: Command, undone: list[dict], failed: bool) -> None:
        self._outcome(command.operator == "&&", undone, failed)
        if "!" in _lead(command):  # it turns the outcome around
            self.failed = False
            self.settle("")
        words = command.words[len(_lead(command)) :]
        words = list(itertools.dropwhile(ASSIGNED.match, words))
        self.tested = bool(words) and words[0] in TESTS
        if words and words[0] in JUMPS:
            self._jump(command, JUMPS[words[0]])

    def finish(self) -> None:
        """What a `return` left holds after the function too."""
        body = self.open[0]
        if body.ends:
            self._join(body.ends if body.gone else [*body.ends, self._left()])

    def _top(self, kind: str) -> bool:
        return self.open[-1].kind == kind

    def _add(self, kind: str, level: int, **more: bool) -> None:
        self.open.append(_Choice(kind, self._left(), level, **more))

    def _jump(self, command: Command, kind: str) -> None:
        top = self.open[-1]
        if command.level > top.level:  # `( exit )` ends itself only
            return
        for choice in reversed(self.open):
            if choice.kind == kind:
                choice.ends.append(self._left())
                break
        # `cmd && exit` with no test before it: it may not run
        sure = command.operator != "&&" or (top.kind == "chain" and not top.braces)
        top.gone = top.gone or sure

    def _chain(self, command: Command, lead: list[str]) -> None:
        """`[ x ] && a && b || c`: one choice, open until the chain ends."""
        operator = command.operator
        while self._top("chain") and not self.open[-1].braces:
            if operator == "||" or operator in ("|", "|&"):
                break
            if operator == "&&" and not self.open[-1].after_or:
                break
            self._close()  # `a || b && c`: `c` follows either
        inside = self._top("chain") and not self.open[-1].braces
        if operator == "||" and inside:
            self._end_arm()
            self.open[-1].all = self.open[-1].after_or = True
        elif operator == "||" and not self.failed:
            self._add("chain", command.level, after_or=True)
        elif operator == "&&" and not inside and (self.tested or "{" in lead):
            self._add("chain", command.level, all=not self.tested)
        if self._top("chain"):
            braces = self.open[-1].braces + lead.count("{") - lead.count("}")
            self.open[-1].braces = max(0, braces)

    def _keyword(self, word: str, level: int) -> None:
        if word == "if":
            self._add("if", level)
        elif word == "then" and self._top("if"):  # its condition has run
            self.open[-1].before = self._left()
        elif word in ("elif", "else") and self._top("if"):
            self._end_arm()
            self.open[-1].all = word == "else"
        elif word == "do":
            self._add("loop", level, all=True)
        elif (word == "fi" and self._top("if")) or (
            word == "done" and self._top("loop")
        ):
            self._close()

    def _case(self, command: Command, words: list[str]) -> None:
        if words[:1] == ["case"]:
            self._add("case", command.level)
            if words[-1] == "in":
                return
        elif not self._top("case"):
            return
        elif words[:1] == ["esac"]:
            self._close()
            return
        elif command.operator in NEXT_CASE:
            self._end_arm()
            self.open[-1].pattern = "next"
        case = self.open[-1]
        another = case.pattern == "last" and command.operator == "|"  # `a|b)`
        if case.pattern == "next" or another:
            case.all = case.all or words[-1:] == ["*"]
            case.pattern = "last"
        else:
            case.pattern = ""

    def _left(self) -> Left:
        return self.state.folders, dict(self.state.env), self.state.noted()

    def _keep(self, choice: _Choice) -> None:
        if not choice.gone:
            choice.ends.append(self._left())
        choice.gone = False

    def _end_arm(self) -> None:
        """Keep what the arm leaves; the next one starts from what held before."""
        choice = self.open[-1]
        self._keep(choice)
        self.state.folders, env, notes = choice.before
        self.state.env = dict(env)
        self.state.notes[:] = State.copied(notes)

    def _close(self) -> None:
        choice = self.open.pop()
        self._keep(choice)
        self._join(choice.ends if choice.all else [choice.before, *choice.ends])

    def _join(self, ends: list[Left]) -> None:
        if not ends:  # each arm ends the script: nothing follows
            return
        self.state.folders = [place for left in reversed(ends) for place in left[0]]
        self.state.env = _either([env for _, env, _ in ends])
        self.state.notes[:] = distinct([notes for _, _, notes in ends])


def distinct(ends: list[list[dict]]) -> list[dict]:
    """The notes of every end, the first of each before the second of any."""
    notes: list[dict] = []
    for note in itertools.chain.from_iterable(itertools.zip_longest(*ends)):
        if note is not None and note not in notes:
            notes.append(note)
    return notes[:NOTES]


def _either(ends: list[dict]) -> dict:
    """Each variable with the values of every end; one that an end does not hold may be
    unset there, so it also stands for itself."""
    env = dict(ends[0])
    for end in ends[1:]:
        for name in env.keys() - end.keys():
            env[name] = _both(env[name], _unset(name))
        for name, values in end.items():
            held = env.get(name)
            if held is None:
                env[name] = _both(_unset(name), values)
            elif held is not values and held != values:
                env[name] = _both(held, values)
    return env


def _unset(name: str) -> list[str]:
    """Not for a mark such as `EXPORTED`, nor for `$1`."""
    return ["$" + name] if name.isidentifier() else []


def _both(values: list[str], others: list[str]) -> list[str]:
    return list(dict.fromkeys([*values, *others]))[:WAYS]
