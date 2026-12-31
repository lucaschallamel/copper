"""The paths that a program changes, as far as its words say (US-428).

One table, by program. A program that is not in it changes nothing that the guard
recognises, so the call passes (ADR-059)."""

from __future__ import annotations

import os
import re

from push_guard_words import read_options
from self_guard_scripts import EX_WRITES, PRINTED, SED_WRITES
from self_guard_words import ADDS_MODE, braced, has, landed
from shell_wrappers import name_of

Options = dict  # by option, its values; under "" the other words
DROPS_MODE = re.compile(r"-[rwxXst]+")  # `chmod -x f`: no option
IN_PLACE = re.compile(r"-[pnlawErsuz0-9]*i|--in-?place")
REMOTE = re.compile(r"-[a-zA-Z]*O[a-zA-Z]*|--remote-name(?:-all)?")


def _all(args: list[str], found: Options, here: str) -> list[str]:
    return found[""]


def _after_first(args: list[str], found: Options, here: str) -> list[str]:
    return found[""][1:]


def _new(path: str, here: str) -> bool:
    """A copy that makes a `.claude` where none is takes nothing (S4 #10)."""
    full = os.path.join(here, os.path.expanduser(path))
    return os.path.basename(path) == ".claude" and not os.path.lexists(full)


def _copied(args: list[str], found: Options, here: str) -> list[str]:
    sources, to = found[""], found.get("t", [])
    if not to:
        sources, to = sources[:-1], sources[-1:]
    if not sources:
        return []
    if has(args, "T", "tS") or "--no-target-directory" in args:
        ends = to  # `cp -rT new .claude`: never below it
    elif "--parents" in args:  # the folders of the source too
        ends = [os.path.join(t, source) for t in to for source in sources]
    else:
        ends = [path for t in to for path in landed(sources, t, here)]
    return [path for path in ends if not _new(path, here)]


def _linked(args: list[str], found: Options, here: str) -> list[str]:
    """`ln -s ../x`: with one word the link lands in this folder."""
    if len(found[""]) == 1 and "t" not in found:
        return landed(found[""], "./", here)
    return _copied(args, found, here)


def _installed(args: list[str], found: Options, here: str) -> list[str]:
    """`install`; with `-d` it makes folders."""
    makes = has(args, "d", "tSmog") or "--directory" in args
    return [] if makes else _copied(args, found, here)


def moved(args: list[str], found: Options, here: str) -> list[str]:
    gone = found[""] if found.get("t") else found[""][:-1]
    return [*gone, *_copied(args, found, here)]


def _synced(args: list[str], found: Options, here: str) -> list[str]:
    """`rsync`: `src/` gives what the folder holds; `--delete` removes the rest."""
    *sources, to = found[""] or [""]
    if not sources or has(args, "n", "efMBT") or "--dry-run" in args:
        return []
    if "--remove-source-files" in args:
        return [*sources, *landed(sources, to, here)]
    whole = any(s.endswith("/") for s in sources)
    if whole or any(a.startswith("--del") for a in args):
        return [to, os.path.join(to, "*")]
    if has(args, "R", "efMBT") or "--relative" in args:
        return [os.path.join(to, source) for source in sources]
    return landed(sources, to, here)


def _mode(args: list[str], found: Options, here: str) -> list[str]:
    if any(DROPS_MODE.fullmatch(a) or a.startswith("--reference=") for a in args):
        return found[""]
    mode, *paths = found[""] or [""]
    return [] if ADDS_MODE.fullmatch(mode) else paths


def _in_place(args: list[str], found: Options, here: str) -> list[str]:
    """`sed -i`, `perl -pi`: the files; the first word is the script, without `-e`."""
    if not any(map(IN_PLACE.match, args)):
        return []
    files = [w for w in found[""] if w]  # macOS: `sed -i '' s/a/b/ f`
    return files if found.keys() & {"e", "E", "f"} else files[1:]


def _sed(args: list[str], found: Options, here: str) -> list[str]:
    """`sed -i`, and the file that a script writes: `s/a/b/w f`, `1w f`."""
    scripts = found.get("e") or found[""][:1]
    said = [m[2] for script in scripts for m in SED_WRITES.finditer(script)]
    return _in_place(args, found, here) + said


def _output(args: list[str], found: Options, here: str) -> list[str]:
    return found.get("o", [])


def _joined(folder: str, paths: list[str]) -> list[str]:
    """`~` stands for the home folder only at the start of a path."""
    return [os.path.join(folder, os.path.expanduser(path)) for path in paths]


def _fetched(args: list[str], found: Options, here: str) -> list[str]:
    """`curl -o f`, `curl -O <url>`."""
    remote = any(map(REMOTE.fullmatch, args))
    folder = found.get("P", ["."])[-1]  # `--output-dir`
    names = landed(found[""], f"{folder}/", here) if remote else []
    names += _joined(folder, found.get("o", []))
    return names + found.get("c", []) + found.get("D", [])


def _wget(args: list[str], found: Options, here: str) -> list[str]:
    folder = found.get("P", ["."])[-1]
    return found.get("O") or landed(found[""], f"{folder}/", here)


def _members(names: list[str], folders: list[str], here: str) -> list[str]:
    """The named files of an archive, where they land. One whose folder is not
    there yet takes nothing."""
    paths = [os.path.join(*folders, name) for name in names]
    above = [os.path.dirname(os.path.expanduser(path)) for path in paths]
    pairs = zip(paths, above)
    return [path for path, up in pairs if os.path.isdir(os.path.join(here, up))]


def _tar(args: list[str], found: Options, here: str) -> list[str]:
    """`tar -x -C <folder> [<member>]`: without a member what lands there is not
    known. Another mode only reads, unless it removes what it packed."""
    folders = found.get("C", [])
    if "--remove-files" in args:
        return [os.path.join(*folders, path) for path in found[""]]
    old = args[:1] and re.fullmatch(r"[a-zA-Z]*[tcruO][a-zA-Z]*", args[0])  # `tar czf`
    reads = has(args, "tcruO", "fCTX") or TAR_READS & set(args)
    if old or reads:
        return []
    names = found[""]
    if args[:1] and args[0][:1] != "-":  # `tar xf <archive> <member>`
        names = names[1 + ("f" in args[0]) :]
    return folders + _members(names, folders or [""], here)


def _unzipped(args: list[str], found: Options, here: str) -> list[str]:
    if has(args, "ltZpc", "dxP"):
        return []
    folders = found.get("d", [])
    return folders + _members(found[""][1:], folders or [""], here)


def _awk(args: list[str], found: Options, here: str) -> list[str]:
    """`awk '{print > "f"}'`, `awk -i inplace '...' f`."""
    said = [path for word in found[""][:1] for path in PRINTED.findall(word)]
    if "inplace" not in found.get("i", []):
        return said
    return said + (found[""] if "f" in found else found[""][1:])


def _edited(args: list[str], found: Options, here: str) -> list[str]:
    """`vim -c wq f`, `vim +'%d' +wq f`: an editor that is given commands."""
    given = found.get("c", []) + [a for a in args if a[:1] == "+"]
    saves = any(map(EX_WRITES.search, given))
    return [w for w in found[""] if w[:1] != "+"] if saves else []


def _ex(args: list[str], found: Options, here: str) -> list[str]:
    """`ex -sc '%d|x' f`; without `-c` it reads its commands: they may write."""
    saves = [c for c in found.get("c", []) if EX_WRITES.search(c)]
    return found[""] if saves or "c" not in found else []


def _renamed(args: list[str], found: Options, here: str) -> list[str]:
    """`rename 's/a/b/' f`, `rename a b f`: the second word names no file then."""
    if has(args, "n", "e") or {"--no-act", "--nono"} & set(args):
        return []
    return found[""] if "e" in found else found[""][1:]


def _after_two(args: list[str], found: Options, here: str) -> list[str]:
    """`sd <before> <after> f`."""
    return [] if {"-p", "--preview"} & set(args) else found[""][2:]


def _gio(args: list[str], found: Options, here: str) -> list[str]:
    if args[:1] == ["move"]:
        return moved(args[1:], {"": found[""][1:]}, here)
    return found[""][1:] if args[:1] in (["trash"], ["remove"]) else []


def _patched(args: list[str], found: Options, here: str) -> list[str]:
    folder = found.get("d", [""])[-1]
    return _joined(folder, found[""][:1] + found.get("o", []))


def _dd(args: list[str], found: Options, here: str) -> list[str]:
    return [a[3:] for a in args if a.startswith("of=")]


TAR_LONG = {"--directory": "C", "--file": "f", "--exclude": "x"}
TAR_READS = {
    "--to-stdout",
    "--create",
    "--list",
    "--append",
    "--update",
    "--diff",
    "--compare",
}
# what it changes, its short options with a value, and its long ones
Program = tuple
COPY = ("tS", {"--target-directory": "t", "--suffix": "S"})
SED = (_sed, "efl", {"--expression": "e", "--file": "f"})
PROGRAMS: dict[str, Program] = {
    **dict.fromkeys(("rm", "unlink", "rmdir", "tee", "sponge"), (_all, "", {})),
    **dict.fromkeys(("trash", "trash-put"), (_all, "", {})),
    **dict.fromkeys(("chown", "chgrp"), (_after_first, "", {})),
    **dict.fromkeys(("cp", "gcp", "ditto"), (_copied, *COPY)),
    "ln": (_linked, *COPY),
    **dict.fromkeys(("perl", "ruby"), (_in_place, "eEIMm", {})),
    "mv": (moved, *COPY),
    "install": (_installed, "tSmog", {**COPY[1], "--mode": "m", "--owner": "o"}),
    "rsync": (_synced, "efMBT", {"--exclude": "x", "--include": "x", "--rsh": "e"}),
    "chmod": (_mode, "", {}),
    "shred": (_all, "ns", {}),
    "truncate": (_all, "sr", {"--size": "s", "--reference": "r"}),
    "sed": SED,
    "gsed": SED,
    "yq": (_in_place, "", {}),
    "sort": (_output, "o", {"--output": "o"}),
    "dd": (_dd, "", {}),
    "uniq": (_after_first, "fsw", {}),
    **dict.fromkeys(("tar", "gtar", "bsdtar"), (_tar, "fCTX", TAR_LONG)),
    "unzip": (_unzipped, "dxP", {}),
    "patch": (
        _patched,
        "pidorBDFVYz",
        {"--input": "i", "--output": "o", "--directory": "d"},
    ),
    **dict.fromkeys(
        ("awk", "gawk", "mawk"), (_awk, "Fvfi", {"--include": "i", "--file": "f"})
    ),
    **dict.fromkeys(("vi", "vim", "nvim"), (_edited, "cuS", {})),
    "ex": (_ex, "cuS", {}),
    "ed": (_all, "p", {}),
    **dict.fromkeys(("rimraf", "del-cli"), (_all, "", {})),
    **dict.fromkeys(("rename", "prename", "perl-rename"), (_renamed, "e", {})),
    "sd": (_after_two, "nf", {}),
    "gio": (_gio, "", {}),
    "curl": (
        _fetched,
        "ocDXHdFuAebTmxKw",
        {"--output": "o", "--cookie-jar": "c", "--output-dir": "P"},
    ),
    "wget": (_wget, "OPoaUtTQ", {"--output-document": "O", "--directory-prefix": "P"}),
}

# PowerShell, by its text only (D7): options whose value is no changed path
PS_VALUE = {"-value", "-filter", "-include", "-exclude", "-itemtype", "-encoding"}
PS_ALL = {"remove-item", "ri", "del", "erase", "rd", "clear-content", "clc"}
PS_ALL |= {"move-item", "mi", "move", "rename-item", "rni"}
PS_FIRST = {"set-content", "sc", "add-content", "ac", "out-file", "new-item", "ni"}
PS_LAST = {"copy-item", "cpi", "copy"}


def _powershell(name: str, args: list[str], here: str) -> list[str]:
    paths = [
        word
        for before, word in zip(["", *args], args)
        if word[:1] != "-" and before.lower() not in PS_VALUE
    ]
    if name in PS_LAST:
        return landed(paths[:-1], paths[-1], here) if paths[1:] else []
    return paths[:1] if name in PS_FIRST else paths


def written(words: list[str], here: str) -> list[str]:
    """The paths that this program changes when it runs in the folder `here`."""
    name, *args = braced(words)
    name = VERSION.sub("", name_of(name))
    if name in PS_ALL | PS_FIRST | PS_LAST:
        return _powershell(name, args, here)
    if name not in PROGRAMS:
        return []
    changes, short, long = PROGRAMS[name]
    return changes(args, read_options(args, short, long), here)


VERSION = re.compile(r"(?<=.)@[\w.^~-]+\Z")  # `npx rimraf@5`
