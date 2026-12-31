"""What a call of `grep`, ripgrep or `git grep` asks for: its pattern, its places and
the files it leaves out (US-428)."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

from push_guard_words import read_options
from self_guard_search import as_python
from self_guard_words import braced

GREPS = "grep egrep fgrep ggrep rg".split()
RIPGREP = GREPS[-1]  # no literal: a test refuses the retired kit prefix
# the short options with a value, and the long ones; ripgrep's differ
SHORT, SHORT_RIPGREP = "efmABCdD", "efmABCgtTdjMEr"
VALUED = {n: n for n in ("--include", "--exclude", "--exclude-dir")}
VALUED.update({"--regexp": "e", "--file": "f", "--max-count": "m"})
OTHERS = "--binary-files --label --context --after-context --before-context"
OTHERS += " --directories --devices --exclude-from --threads --max-depth"
VALUED.update(dict.fromkeys(OTHERS.split(), "other"))
OF_RIPGREP = "--color --colors --sort --sortr --threads --max-depth --maxdepth --engine"
OF_RIPGREP += " --max-filesize --max-columns --encoding --replace --ignore-file --pre"
OF_RIPGREP += " --pre-glob --path-separator --type-add --type-clear --context-separator"
OF_RIPGREP += " --field-match-separator --field-context-separator --dfa-size-limit"
OF_RIPGREP += " --regex-size-limit --hyperlink-format --hostname-bin --generate"
OF_RIPGREP += " --context --after-context --before-context"
VALUED_RIPGREP = dict.fromkeys(OF_RIPGREP.split(), "other")
VALUED_RIPGREP.update({"--regexp": "e", "--file": "f", "--max-count": "m"})
VALUED_RIPGREP.update({"--glob": "g", "--iglob": "g", "--type": "t", "--type-not": "T"})


class Asked:
    """The options of one call, read once."""

    def __init__(self, name: str, args: list[str]) -> None:
        mine = name == RIPGREP
        short, long = (SHORT_RIPGREP, VALUED_RIPGREP) if mine else (SHORT, VALUED)
        self.name, self.given = name, read_options(args, short, long)
        self.long = {arg.partition("=")[0] for arg in args if arg[:2] == "--"}
        self.letters = "".join(_letters(arg, short) for arg in args)
        words = self.given[""]
        patterns = self.given.get("e", [])
        if not patterns and "f" not in self.given and "--files" not in self.long:
            patterns, words = words[:1], words[1:]
        # braces are the shell's in a place; in a pattern they are its own (run 32)
        self.places = braced(words)
        # None: it stands in a file, and any line may hold it
        self.pattern = None if "f" in self.given else self._python(patterns)

    def says(self, letters: str, *long: str) -> bool:
        return bool(set(letters) & set(self.letters) or set(long) & self.long)

    def _python(self, patterns: list[str]) -> str:
        pattern = as_python(patterns, self.name, ["-" + self.letters, *self.long])
        smart = self.name == RIPGREP and self.says("S", "--smart-case")
        if smart and "".join(patterns).islower() and pattern[:4] != "(?i)":
            pattern = "(?i)" + pattern
        if self.says("w", "--word-regexp"):
            start = pattern[:4] if pattern[:4] == "(?i)" else ""
            pattern = rf"{start}\b(?:{pattern[len(start) :]})\b"
        return pattern

    @property
    def lacks(self) -> bool:
        """`grep -L`: the files without a match. Ripgrep's `-L` follows links."""
        short = "" if self.name == RIPGREP else "L"
        return self.says(short, "--files-without-match")

    @property
    def only_names(self) -> bool:
        return self.lacks or self.says(
            "l", "--files-with-matches", "--files", "--name-only"
        )

    @property
    def nameless(self) -> bool:
        """It prints no name of a file. Ripgrep's `-h` is its help."""
        if self.says("h", "--no-filename") and not self.only_names:
            return True
        return self.says("q", "--quiet", "--silent")

    @property
    def recursive(self) -> bool:
        return self.name == RIPGREP or self.says(
            "rR", "--recursive", "--dereference-recursive"
        )

    @property
    def hidden(self) -> bool:
        """It enters a folder such as `.claude`: ripgrep only when it is told."""
        told = self.says(".", "--hidden") or self.letters.count("u") > 1
        return self.name != RIPGREP or told or "--unrestricted" in self.long

    def takes(self, name: str) -> bool:
        """The options `--include`, `--exclude-dir`, `-g '!x'`, `-t json` let it by."""
        parts, given = Path(name).parts, self.given
        if not parts or parts == ("..",):
            return True

        def met(option: str, some: tuple) -> bool:
            globs = [glob.strip("/") for glob in braced(given.get(option, []))]
            return any(fnmatchcase(part, glob) for part in some for glob in globs)

        if "--include" in given and not met("--include", parts[-1:]):
            return False
        if met("--exclude", parts[-1:]) or met("--exclude-dir", parts[:-1]):
            return False
        # the only type that a guarded file has
        typed = "t" not in given or "json" in given["t"]
        return typed and "json" not in given.get("T", []) and self._globbed(name)

    def _globbed(self, name: str) -> bool:
        """`-g`: the last glob that fits counts."""
        globs = braced(self.given.get("g", []))
        kept = all(glob[:1] == "!" for glob in globs)
        for glob in globs:
            plain = glob.lstrip("!").replace("**/", "")
            parts = Path(name).parts
            fits = any(fnmatchcase(part, plain.strip("/")) for part in parts)
            if fits or fnmatchcase(name, plain):
                kept = glob[:1] != "!"
        return kept


def _letters(arg: str, valued: str) -> str:
    """The letters of `-rln`, up to one that takes a value."""
    if arg[:1] != "-" or arg[:2] == "--":
        return ""
    ends = [i for i, letter in enumerate(arg) if i and letter in valued]
    return arg[1 : min(ends, default=len(arg))]
