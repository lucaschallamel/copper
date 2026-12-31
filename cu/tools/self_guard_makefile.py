"""The recipes that `make` runs from a Makefile that the call wrote (US-427, US-428)."""

from __future__ import annotations

import os
import re
from pathlib import Path

from push_guard_words import read_options
from self_guard_words import has
from shell_starts import Run
from shell_state import LONGEST

NAMES = {"makefile", "gnumakefile"}
LONG = {"--directory": "C", "--file": "f", "--makefile": "f"}
SETS = re.compile(
    r"\s*(?:(?:export|override|private)\s+)*([\w.-]+)\s*([:?+!]*)=\s*(.*)", re.DOTALL
)
OWN = re.compile(r"([^\t=#:][^=#:]*):\s*(\w[^:=]*(?:::?:?)?=.*)", re.DOTALL)
BLOCK = re.compile(r" *(define|endef|ifn?eq|ifn?def|else|endif)\b\s*([\w.-]*)")
# a recipe: a line after a tab, or what follows `;` on the rule's own line
RECIPE = re.compile(r"(?:\t|[^\t=#;:]*:[^=;]*;)\s*[@+-]*\s*(.*)", re.DOTALL)
RULE = re.compile(r"([^\t=#:][^=#:]*)::?(?![=])([^=;#]*)(?:;.*|#.*)?")
ONLY_SHOWS = {"--dry-run", "--just-print", "--recon", "--question"}
VARIABLE = re.compile(r"\$(?:\(([\w.-]+|[@<^])\)|\{([\w.-]+|[@<^])\}|([@<^]))")
CALL = re.compile(
    r"\$\((wildcard|addprefix|addsuffix|abspath|realpath|strip|sort)\s+([^()$]*)\)"
)
REFERS = re.compile(r"\$(?:\([^()]*\)|\{[^{}]*\})")  # `$(SRC:.c=.o)`
STDIN = {"-", "/dev/stdin"}
JOINS = re.compile(r"\\\n\s*")  # a value that goes on in the next line
DEEP = 3  # variables that name variables
ADDS = 50_000  # characters that they add to one Makefile


class _Filler:
    """Fills in the variables of one Makefile, until they added `ADDS` characters."""

    def __init__(self) -> None:
        self.left = ADDS

    def fill(self, text: str, values: dict[str, str]) -> str:
        """`$$` is a `$` of the shell."""

        def spent(found: str, at: re.Match) -> str:
            self.left -= len(found)
            return found if self.left > 0 else at[0]

        def value(at: re.Match) -> str:
            found = values.get(at[1] or at[2] or at[3], at[0])
            return spent(found.replace("$$", "\0"), at)

        text = text.replace("$$", "\0")
        for _ in range(DEEP):
            text = VARIABLE.sub(value, text)
            text = CALL.sub(lambda at: spent(_answer(at[1], at[2]), at), text)
        return text.replace("\0", "$")


def _answer(name: str, given: str) -> str:
    """`$(addprefix a/,b c)` is `a/b a/c`; `$(wildcard a/*)` is read as that glob."""
    if name not in ("addprefix", "addsuffix"):
        return given
    more, _, words = given.partition(",")
    if len(more) * len(words) > ADDS:
        return given
    first = name == "addprefix"
    return " ".join(more + w if first else w + more for w in words.split())


class _Makefile:
    """Its variables and its rules: each with its targets, what it needs, and its recipe
    lines. `given`: the variables of the command line, which win; `seen`: those of the
    environment."""

    def __init__(self, text: str, given: dict[str, str], seen: dict[str, str]) -> None:
        self.given, self.filler = given, _Filler()
        self.values = {"RM": "rm -f", "MAKE": "make", **seen}
        self.others: dict[str, str] = {}  # a value that an `ifeq` may leave
        self.own: dict[str, dict[str, str]] = {}  # by target: `off: F := x`
        self.rules: list[tuple[list[str], list[str], list[str]]] = []
        self.depth, self.defines = 0, ""  # of `ifeq`; the name after `define`
        text = re.sub(r"\$\(shell\s+", "$$(", text)
        for line in re.split(r"(?<!\\)\n", text):
            self._line(line)
        self.values.update(given)

    def _line(self, line: str) -> None:
        block = BLOCK.match(line)
        if self.defines:
            if block and block[1] == "endef":
                self.defines = ""
            else:
                before = self.values[self.defines]
                self.values[self.defines] = f"{before}{line}\n"[:LONGEST]
        elif block and block[1] == "define":
            self.defines = block[2]
            self.values[block[2]] = ""
        elif block:
            self.depth += {"endif": -1, "else": 0}.get(block[1], 1)
        else:
            self._rule_or_value(line)

    def _rule_or_value(self, line: str) -> None:
        rule, recipe, own = RULE.fullmatch(line), RECIPE.fullmatch(line), None
        if rule:
            values = {**self.values, **self.given}
            names = [self.filler.fill(part, values).split() for part in rule.groups()]
            self.rules.append((names[0], names[1], []))
        elif line[:1] != "\t" and RULE.fullmatch(REFERS.sub("x", line)):
            self.rules.append((["%"], [], []))  # computed targets: for every goal
        if recipe and self.rules:
            self.rules[-1][2].append(recipe[1])
        elif not rule:
            own = OWN.fullmatch(line)
            sets = SETS.fullmatch(own[2] if own else line)
            if sets:
                self._set(sets, own[1].split() if own else [])

    def _set(self, sets: re.Match, targets: list[str]) -> None:
        name, sign, value = sets[1], sets[2], JOINS.sub(" ", sets[3])
        before = self.values.get(name)
        if "?" in sign and before is not None and not targets:
            if self.depth > 0:  # each arm of an `ifdef` may give it
                self.others[name] = value[:LONGEST]
            return  # also one of the environment has it
        if "!" in sign:  # `F != echo x`: what the command prints
            value = f"$$({value})"
        if "+" in sign:
            value = f"{before or ''} {value}"
        for target in targets:
            self.own.setdefault(target, {})[name] = value[:LONGEST]
        if targets:
            return
        if self.depth > 0 and before is not None:
            self.others[name] = before
        elif self.depth <= 0 and sign in ("", ":", "::"):
            self.others.pop(name, None)  # now it has this value alone
        self.values[name] = value[:LONGEST]

    def commands(self, goals: list[str]) -> list[str]:
        """The recipes of the goals and of what they need; without a goal those of
        `.DEFAULT_GOAL`, else the first rule's."""
        named = [target for targets, _, _ in self.rules for target in targets]
        first = [t for t in named if "%" not in t and (t[:1] != "." or "/" in t)][:1]
        goals = goals or self.values.get(".DEFAULT_GOAL", "").split()
        left = [goal for goal in goals if goal in named] or (named if goals else first)
        asked: set[str] = set()
        while left:
            goal = left.pop()
            if goal not in asked:
                asked.add(goal)
                needed = (needs for targets, needs, _ in self.rules if goal in targets)
                left += [name for needs in needed for name in needs]
        return [
            command
            for targets, needs, lines in self.rules
            if asked & set(targets) or any("%" in target for target in targets)
            for command in self._recipe(targets, needs, lines)
        ]

    def _recipe(
        self, targets: list[str], needs: list[str], lines: list[str]
    ) -> list[str]:
        """The lines as the shell gets them: `make` starts one shell for each. `$@` is
        the target, `$<` the first file it needs, `$^` all of them."""
        own = {"@": " ".join(targets), "<": "".join(needs[:1]), "^": " ".join(needs)}
        for target in targets:
            own.update(self.own.get(target, {}))
        ways = [self.values]
        if self.others:
            ways.append({**self.values, **self.others, **self.given})
        said = [self.filler.fill(x, {**way, **own}) for x in lines for way in ways]
        return list(dict.fromkeys(said))


def recipes(run: Run) -> list[tuple[str, str]]:
    """Each command of the recipes, with the folder that `make` runs it in."""
    options = read_options(run.words[1:], "Cf", LONG)
    if has(run.words[1:], "nq", "CfIjlOW") or ONLY_SHOWS & set(run.words):
        return []
    goals = [word for word in options[""] if "=" not in word]
    given = dict(word.split("=", 1) for word in options[""] if "=" in word)
    seen = {name: values[-1] for name, values in run.env.items() if values}
    here = Path(os.path.normpath(Path(run.state_here, *options.get("C", []))))
    named = {os.path.normpath(here / name) for name in options.get("f", [])}
    read = [run.fed] if run.fed and STDIN & set(options.get("f", [])) else []
    read += [
        text
        for path, text in run.state.files.items()
        if os.path.normpath(path) in named
        or (Path(path).parent == here and Path(path).name.lower() in NAMES)
    ]
    return [
        (command, str(here))
        for text in read
        for command in _Makefile(text, given, seen).commands(goals)
    ]
