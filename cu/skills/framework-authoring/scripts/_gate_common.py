"""Helpers shared by the two repository gates, `check-em-dash.py` and
`check-identity-drift.py` (TD-230). Not a gate: nothing here runs on its own.

Each gate loads this file by its path, from the gate's own folder, with
`importlib.util.spec_from_file_location`: no `sys.path` entry, so the load works
under `python -P` and `PYTHONSAFEPATH`, from every copy (`kits/core`, `.opencode`,
`.claude`, `build/plugins/<plugin>`), each of which holds the whole scripts folder.
A gate that cannot load it exits 2 (could not check). One copy replaces the two the
AST equality pin kept in step (TD-222 decision 8, TD-228).
"""

from __future__ import annotations

import errno
import functools
import os
import re
import stat
import sys
from pathlib import Path


def _find_repo_root() -> Path:
    """Walk up from this file to the repo root (the dir holding .git), whichever
    copy runs (kits/core, .opencode, .claude); fail loud rather than scan an empty
    tree and pass (US-352). This file sits beside the gates, so the walk is theirs."""
    here = Path(__file__).resolve()
    # `.git` first: git cannot track a `.git` path, so a contributor cannot plant one
    # to shrink the scan; a committed `.gitlab-ci.yml` could (TD-228 S5).
    for marker in (".git", ".gitlab-ci.yml"):
        for parent in here.parents:
            if (parent / marker).exists():
                return parent
    print(
        "ERROR: cannot find repository root (.git) from this script.", file=sys.stderr
    )
    raise SystemExit(2)


def _is_intake_dir(part: str) -> bool:
    """Local-only intake folders (git-ignored source material), by suffix: no
    organisation name in core tooling. Skipped for the same reason as `_benchmark`:
    an undecodable file there must not fail the closed reads (TD-222)."""
    return part == "_intake" or part.endswith("-intake")


def _safe(text: str) -> str:
    """[SFT] `text` with every non-printable character escaped (control, format:
    bidi, zero-width, tag; surrogate, separator, private-use, unassigned), and with
    every `::`, `##[` and `##vso[` broken up, so a file name or line cannot forge,
    reorder or hide report lines nor open a CI log command (TD-228)."""
    # A backslash stays as is (Windows paths): a literal `\x1b` prints like an
    # escape, which forges nothing; the output is not meant to be reversible.
    safe = "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)
    # CI log commands: GitHub `::cmd::` (line start, after spaces) and `##[cmd]`,
    # Azure `##vso[` in any case (anywhere); no `::`, `##[` or `##vso[` survives.
    safe = re.sub(r":(?=:)", r"\\x3a", safe)
    return re.sub(r"#(?=#(?:\[|(?i:vso)\[))", r"\\x23", safe)


def _fd_path(fd: int) -> str | None:
    """[SFT] The path of `fd` from `fcntl.F_GETPATH` (macOS), or None where the host
    has none (Windows, a Unix without it) (TD-228)."""
    try:
        import fcntl

        raw = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
    except (ImportError, AttributeError):
        return None
    return os.fsdecode(raw.split(b"\0", 1)[0])


@functools.cache  # once per run
def _note_unchecked() -> None:
    """[SFT] Say once per run that the parent-swap check did not run (TD-228)."""
    print(
        "NOTE: the parent-swap check did not run (no /proc and no F_GETPATH on"
        " this host).",
        file=sys.stderr,
    )


def _opened_target(fd: int, target: Path) -> bool:
    """[SFT] Whether `fd` is the file `target` names: a parent swapped for a link
    between `realpath` and `open` opens another (TD-222 S5)."""
    try:
        real = os.readlink(f"/proc/self/fd/{fd}")
    except FileNotFoundError:  # no /proc: macOS names the descriptor instead
        try:
            real = _fd_path(fd)
        except OSError:
            return False  # F_GETPATH cannot name the file: never read it
        if real is None:
            # Windows: the swap race stays a residual (a local writer racing the
            # gate), said once rather than silently.
            _note_unchecked()
            return True
    except OSError:
        return False  # /proc is there but cannot name the file: never read it
    return real in (str(target), f"{target} (deleted)")


def _read_regular(target: Path) -> str | None:
    """[SFT] `target`'s UTF-8 text if it is a regular file, else None (TD-222 S4):
    one non-blocking open (a FIFO would hang), typed by `fstat` (no swap gap);
    `O_BINARY` for Windows; a socket (ENXIO, EOPNOTSUPP) is skipped."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        # Confirmed by a re-stat: the errno alone could hide a regular file that
        # could not be opened, a silent pass (a race to a regular file exits 2).
        if exc.errno in (errno.ENXIO, errno.EOPNOTSUPP) and stat.S_ISSOCK(
            os.stat(target).st_mode
        ):
            return None  # a socket: never read
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None  # FIFO, device, directory swapped in: never read
        if not _opened_target(fd, target):
            raise OSError(f"{target}: another file was opened (a parent was swapped)")
        with open(fd, encoding="utf-8", closefd=False) as handle:
            return handle.read()
    finally:
        os.close(fd)  # closefd=False: released here even if the wrapper fails


def _walk_error(error: OSError) -> None:
    """[REH] Tolerate a directory that vanished since its parent was listed (TD-221,
    TD-225); any other listing error fails loud instead of leaving a tree unchecked."""
    if not isinstance(error, FileNotFoundError):
        raise error
