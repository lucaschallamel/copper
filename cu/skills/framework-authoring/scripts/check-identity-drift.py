#!/usr/bin/env python3
"""Guard against RAHAN identity drift in COPPER metadata.

RAHAN is ONLY the distribution name; as an authoring, decider, maintainer or IRI
identity it is drift. Flagged only in identity-metadata contexts, not in prose.

Usage: python3 check-identity-drift.py [ROOT_DIR] (default: the repository root).
Exit 0 clean, 1 drift or refused file symlinks, 2 the tree could not be checked.
"""

from __future__ import annotations

import importlib.util
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path


def _load_common():
    """[SFT] Load `_gate_common.py` here by path, no `sys.path` entry (`python -P`,
    TD-230); return the helpers this gate calls. Any failure exits 2."""
    path = Path(os.path.realpath(__file__)).parent / "_gate_common.py"  # not `resolve`
    try:
        spec = importlib.util.spec_from_file_location("_gate_common", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        names = "_find_repo_root _is_intake_dir _safe _read_regular _walk_error"
        return [getattr(module, name) for name in names.split()]
    except KeyboardInterrupt:
        raise  # a user interrupt is not a load failure
    except BaseException as exc:  # noqa: BLE001 - any load failure: exit 2
        try:  # the module's own exception may fail to print: read nothing more of it
            reason = str.__str__(repr(exc))  # an exact `str`, never a subclass
        except BaseException:  # noqa: BLE001
            reason = "an exception that cannot be printed"
        # `ascii`: `_safe` is in the module that failed; one short line, escaped.
        msg = f"ERROR: cannot load {ascii(str(path))}: {ascii(reason[:500])}"
        print(msg, file=sys.stderr)
        raise SystemExit(2) from None


# The helpers both repository gates share (TD-230).
_find_repo_root, _is_intake_dir, _safe, _read_regular, _walk_error = _load_common()

SKIP_DIRS = {
    "node_modules",
    ".git",
    ".serena",
    ".venv",
    "__pycache__",
    "venv",  # TD-228: tool environments, never authored
    ".tox",
    ".nox",
    ".mypy_cache",
    ".pytest_cache",
    ".obsidian",
    # Git-ignored third-party clones (TD-162): an undecodable file must not fail
    # the closed reads (TD-222).
    "_benchmark",
}


# Identity-metadata field patterns where RAHAN is a DEFECT (case-insensitive).
# The value begins with RAHAN (optionally quoted); a trailing descriptor like
# "RAHAN (IT PM agent)" still counts as drift.
IDENTITY_PATTERNS = [
    re.compile(r"^\s*author:\s*['\"]?rahan\b", re.IGNORECASE),
    re.compile(r"^\s*maintained_by:\s*['\"]?rahan\b", re.IGNORECASE),
    re.compile(r"^\s*epic_owner:\s*['\"]?rahan\b", re.IGNORECASE),
    re.compile(r"deciders:\s*\[[^\]]*['\"]rahan['\"]", re.IGNORECASE),
    re.compile(r"reviewers:\s*\[[^\]]*\brahan\b", re.IGNORECASE),
]

# IRI authority: rahan.dev (or any rahan-based namespace host). Handled separately
# so a URL quoted in backticks inside PROSE (e.g. a note documenting that the drift
# was corrected) is NOT flagged , only a live, unbacktick'd declaration is drift.
IRI_PATTERN = re.compile(r"https?://[a-z0-9.-]*rahan[a-z0-9.-]*/", re.IGNORECASE)

# Legitimate distribution-name contexts , RAHAN here is CORRECT, never flagged.
# A line matching any of these is exempt even if it also hits a pattern above.
ALLOW_CONTEXTS = [
    re.compile(r"rahan distribution", re.IGNORECASE),
    re.compile(r"rahan vault", re.IGNORECASE),
    re.compile(r"rahan-industrialisation", re.IGNORECASE),
    re.compile(r"rahan lives as a kit", re.IGNORECASE),
    re.compile(r"the rahan distribution", re.IGNORECASE),
    # Documented deliberate exception (ADR-046): the schema $id domain
    # rahan.regdata.ch is kept as-is until a COPPER domain exists. Recorded, not drift.
    re.compile(r"rahan\.regdata\.ch", re.IGNORECASE),
]


def _is_drift(line: str) -> bool:
    if not re.search(r"rahan", line, re.IGNORECASE):
        return False
    if any(ctx.search(line) for ctx in ALLOW_CONTEXTS):
        return False
    if any(pat.search(line) for pat in IDENTITY_PATTERNS):
        return True
    # An IRI is drift only when it is a LIVE declaration, not a backtick-quoted
    # mention in prose (e.g. a note recording that the drift was corrected).
    m = IRI_PATTERN.search(line)
    if m and not _in_backticks(line, m.start()):
        return True
    return False


def _in_backticks(line: str, pos: int) -> bool:
    """True if the char at pos sits inside an inline `code span`."""
    return line.count("`", 0, pos) % 2 == 1


SCANNED_SUFFIXES = {".md", ".ttl", ".py", ".yaml", ".yml"}
# Never scanned: this guard and its test legitimately contain the drift-shaped
# patterns and fixtures they exist to describe.
SELF_SUFFIX = ("skills", "framework-authoring", "scripts", "check-identity-drift.py")
SELF_TEST = ("tests", "unit", "test_check_identity_drift.py")
# The trees that hold a copy of the guard; `build/plugins/<plugin>` is matched apart.
SELF_TREES = {("kits", "core"), (".opencode",), (".claude",)}


def _is_self(parts: tuple[str, ...]) -> bool:
    """The guard or its test, by repository-relative path parts, not by basename, so
    a stray file with the guard's name elsewhere is scanned (TD-228)."""
    if parts == SELF_TEST:
        return True
    head = parts[: -len(SELF_SUFFIX)]
    return parts[-len(SELF_SUFFIX) :] == SELF_SUFFIX and (
        head in SELF_TREES or (len(head) == 3 and head[:2] == ("build", "plugins"))
    )


def _scannable_target(path: Path, root: Path) -> Path | None:
    """[SFT] The resolved target of `path` if the gate would scan it alone, else None.

    TD-222: inside the resolved `root`, under no skipped or intake folder, a scanned
    suffix, not the guard itself (`_is_self`); so a link reaches neither an outside
    file nor a git-ignored one (`.env`, `node_modules`). A dangling link is judged by
    where it points. `realpath`: `Path.resolve` raises on a loop on 3.11, 3.12;
    `realpath` lets the read fail as an `OSError`. Same rule in `check-em-dash.py`.
    """
    target = Path(os.path.realpath(path))
    if not target.is_relative_to(root):
        return None
    parts = target.relative_to(root).parts
    if any(d in SKIP_DIRS or _is_intake_dir(d) for d in parts[:-1]):
        return None
    if target.suffix not in SCANNED_SUFFIXES or _is_self(parts):
        return None
    return target


_GONE = "is not a directory (missing, unreachable, or removed during the scan)"


def _listed(root: Path) -> Iterator[Path]:
    """Every scanned file under `root`, skipped and intake folders pruned (TD-225).

    `os.walk`, as 3.11's `rglob` crashed on a directory deleted mid-walk; only such a
    directory is tolerated, never the root's own listing failing.
    """

    def onerror(error: OSError) -> None:
        if error.filename == str(root):
            raise error
        _walk_error(error)

    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
        dirnames[:] = [
            d for d in dirnames if d not in SKIP_DIRS and not _is_intake_dir(d)
        ]
        for name in filenames:
            path = Path(dirpath) / name
            if path.suffix in SCANNED_SUFFIXES and not _is_self(
                path.relative_to(root).parts
            ):
                yield path


def scan(root: Path) -> tuple[list[tuple[Path, int, str]], list[Path]]:
    """Sorted drift hits, and the file symlinks whose target the gate does not scan
    (not read), under the resolved `root`. A read error other than a vanished file
    raises `OSError` naming the file (TD-222)."""
    root = Path(os.path.realpath(root))  # `resolve` raises on a loop on 3.11, 3.12
    if not root.is_dir():
        raise OSError(f"{root} {_GONE}")  # a mistyped root walks nothing (TD-222 S5)
    hits: list[tuple[Path, int, str]] = []
    outside: list[Path] = []
    for path in _listed(root):
        try:
            target = _scannable_target(path, root)
        except ValueError as exc:  # an unencodable name
            raise OSError(f"{path.relative_to(root)}: {exc}") from exc
        if target is None:
            outside.append(path)
        else:
            hits += _file_hits(path, target, root)
    if not (hits or outside) and not root.is_dir():
        raise OSError(f"{root} {_GONE}")  # an empty result proves nothing (TD-225)
    return sorted(hits), sorted(outside)


def _file_hits(path: Path, target: Path, root: Path) -> list[tuple[Path, int, str]]:
    """Drift lines of listed `path`, read through its checked `target`."""
    try:
        # The checked target, not the link: a swapped link no longer matters.
        # No `is_file()` first: it reads a symlink loop as False (silent).
        text = _read_regular(target)
    except FileNotFoundError:
        return []  # in-tree dangling link, or deleted since it was listed
    except (OSError, ValueError) as exc:  # ValueError: undecodable, unencodable name
        raise OSError(f"{path.relative_to(root)}: {exc}") from exc
    if text is None:
        return []  # not a regular file: never read
    lines = enumerate(text.splitlines(), 1)
    return [(path, n, line.strip()) for n, line in lines if _is_drift(line)]


def _report(root: Path, hits: list[tuple[Path, int, str]], outside: list[Path]) -> bool:
    """Print the refused links and the drift hits to stderr; True when either exists."""
    err = sys.stderr
    if outside:
        print(
            f"FAIL: {len(outside)} file(s) resolve outside the tree or to a file the"
            " gate does not scan, through a symlink or junction (not read):",
            file=err,
        )
        for path in outside:
            print(f"  {_safe(str(path.relative_to(root)))}", file=err)
        print(
            "Remediation: remove the link, or point it at a file the gate scans.",
            file=err,
        )
    if hits:
        print(
            "RAHAN identity drift found (RAHAN is the distribution name, never an",
            file=err,
        )
        print("authoring/decider/maintainer/IRI identity , use COPPER/QUAD):", file=err)
        for path, n, line in hits:
            print(f"  {_safe(f'{path.relative_to(root)}:{n}: {line}')}", file=err)
    return bool(hits or outside)


def main() -> int:
    arg = sys.argv[1] if len(sys.argv) > 1 else _find_repo_root()
    try:
        root = Path(os.path.realpath(arg))
        hits, outside = scan(root)
    except (OSError, ValueError) as exc:  # ValueError: an unencodable name
        # Could not check (unreadable, undecodable): exit 2, never read as a verdict.
        print(_safe(f"ERROR: could not check the tree: {exc}"), file=sys.stderr)
        return 2
    if _report(root, hits, outside):
        return 1
    print("PASS: no RAHAN identity drift.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
