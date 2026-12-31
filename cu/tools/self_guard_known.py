"""The names that an inline program sets, as they stand at the place read so far
(US-428). `self_guard_values.py` reads the expressions that they are given."""

from __future__ import annotations

import re
from collections.abc import Callable

from self_guard_signs import BRACKET, LISTS, MODULE, STEP, Place, Plain

WALK = re.compile(r"\s*(?:os\.)?walk\(")  # `for root, folders, files in os.walk(d)`
COUNTED = re.compile(r"\s*enumerate\(\s*")  # `for i, f in enumerate(files)`
OBJECT = re.compile(r"\s*(?:self|cls|this)\.")
UNSET = re.compile(r"\s*(?:None|null|undefined|nil)\b")  # it is set further down
OLDER = 10  # values kept that a name had before

# by name: where its value stands, that place in a tuple for a loop's list, or values
Known = dict


def split(name: str) -> tuple[str, str]:
    """The name that was set, and what follows it: `self.file`, `parent`."""
    name = name.lstrip("$@")
    own = OBJECT.match(name)
    base, _, rest = name[own.end() if own else 0 :].partition(".")
    return ("self." + base if own else base), rest


class Names:
    """`Values` adds `at`, `items` and `words`, which read an expression."""

    def __init__(
        self,
        text: str,
        given: list[str],
        held: Callable[[str], str | None],
        place: Place = Place(),  # noqa: B008  (a tuple: never changed)
    ) -> None:
        """`held`: the text of a file that the same call wrote, by its path."""
        self.text, self.given, self.work, self.held = text, given, 0, held
        self.place, self.plain, self.now = place, Plain(text), 0
        self.known: Known = {}
        # by name: what it held before a block set it, and where that block ends
        self.earlier: dict[str, list[tuple[int, object]]] = {}
        self.past: dict[str, list[tuple[int, object]]] = {}  # where each value was set
        self.returns: dict[str, list[int]] = {}  # by function, each value it gives
        # what a call of a function gives, by parameter: `Helpers` says it
        self.tells: Callable[[str, int, int], dict[str, list[str]]] = lambda *_: {}
        self.hidden: set[str] = set()  # what the function read now is given
        for step in STEP.finditer(text):  # `[f(x) for x in ...]`: the loop comes after
            if not step["name"] and self.plain.says(step.start()):
                self.known.update(self._looped(step))

    def note(self, step: re.Match) -> None:
        """A `name =` or a `for name in` that stands before what is read next."""
        self.now = step.start()
        if step["name"]:
            if self.plain.sets(step):
                self._assign(step)
            return
        if self.plain.says(step.start()):
            end = self.plain.loop(step.start())
            for name, value in self._looped(step).items():
                self._keep(name, value, end)

    def _looped(self, step: re.Match) -> Known:
        """What the names of a loop stand for."""
        names, at = re.findall(r"\w+", step["each"] or step["perl"]), step.end()
        walk, counted = WALK.match(self.text, at), COUNTED.match(self.text, at)
        if len(names) == 1:  # shortcut: another `for a, b in ...` is not read
            return {names[0]: (at,)}
        if counted and len(names) == 2:
            return {names[1]: (counted.end(),)}
        if walk and len(names) == 3:
            top = sum(self.words(walk.end())[:1], [])
            return dict(zip(names, (top, ["*"], ["*"])))
        return {}

    def _assign(self, step: re.Match) -> None:
        name, at = split(step["name"])[0], step.end()
        if MODULE.match(self.text, at) or UNSET.match(self.text, at):
            self.known.pop(name, None)
            return
        others = self.plain.several(step.start("name"))
        words = self.words(at) if others else []
        if others and len(words) == len(others) + 1:
            for one, values in zip([*others, name], words):
                self._keep(one, values)
            return
        if step["more"]:
            self._keep(name, self._more(name, step["more"], at))
            return
        # a value that names another one is read now: that one may change
        used = set(re.findall(r"\w+", self.text[at : self.plain.ends(at)]))
        again = used & (self.known.keys() | self.hidden)
        # what `self.x` gets is read now: its function's names mean nothing elsewhere
        own = name[:5] == "self."
        if self.text[at : at + 1] == "{" or not (own or again):
            self._keep(name, at)
        elif LISTS.match(self.text, at):
            self._keep(name, self.items(at) if own or name in again else at)
        else:
            self._keep(name, self.at(at))

    def _more(self, name: str, sign: str, at: int) -> list[str]:
        """`p += "/x"`, `files += [p]`, `p ||= "x"`."""
        held = self.known.get(name, [])
        old = self.items(held) if isinstance(held, int) else self._named(name, 0)
        new = self.items(at)
        if sign in ("||", "??") or LISTS.match(self.text, at):
            return old + new
        between = "/" if sign == "/" else ""
        return [a + between + b for a in old or [""] for b in new][:OLDER]

    def add(self, step: re.Match) -> None:
        """`files.append(p)`."""
        name = step["list"]
        if name in self.known and self.plain.says(step.start()):
            self.now = step.start()
            self._keep(name, self._more(name, "||", step.end()))

    def _keep(self, name: str, value: object, end: int | None = None) -> None:
        """The value from here on; past the block that sets it, the old one too."""
        end, before = self.plain.block(self.now) if end is None else end, []
        if name in self.known:
            before.append((end, self.known[name]))
        if name in self.hidden:  # `if not path: path = "x"`
            before.append((end, ["$" + name]))
        if end >= len(self.text):  # it always runs
            self.earlier.pop(name, None)
        elif before:
            kept = self.earlier.get(name, [])
            self.earlier[name] = (before + kept)[:OLDER]
        self.known[name] = value
        self.past.setdefault(name, []).append((self.now, value))
        self.hidden.discard(name)

    def each(self, name: str, owner: str, start: int, end: int) -> None:
        """`[...].forEach(f =>`, `Dir["x/*"].each { |f|`: `f` is each item of what
        stands from `start` to `end`."""
        start += len("Dir") if owner.startswith("Dir[") else 0
        held = self.known.get(owner.lstrip("$@"))
        listed = isinstance(held, int) or LISTS.match(self.text, start)
        place = held if isinstance(held, int) else start
        values = self.items(place) if listed else self.at(start, end=end)
        opened = BRACKET.search(self.text, end)
        ends = self.plain.closed(opened.end()) if opened else len(self.text)
        self._keep(name, values, ends)
