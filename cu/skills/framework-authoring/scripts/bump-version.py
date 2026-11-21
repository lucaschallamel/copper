#!/usr/bin/env python3
"""Bump the COPPER framework version consistently across all mechanical version files.

The version lives in four spots (the tracks), which must agree (TD-211):
  - pyproject.toml    : [project] version = "X.Y.Z" (deploy --version reads it)
  - README.md badge   : badge/version-X.Y.Z-blue
  - README.md footer  : _Framework version : X.Y.Z (date)_
  - kits/core/VERSION : the core plugin's version, which every kit plugin pins (US-368)

This script handles the DETERMINISTIC files only. It does NOT write CHANGELOG
prose or perform any git operation: those belong to the /cu-version-bump command
(human or agent judgement, and Git-safety gates).

Usage:
  bump-version.py --check
  bump-version.py <major|minor|patch|X.Y.Z> [--date YYYY-MM-DD] [--dry-run]

`--check` exits 0 when the four tracks agree and 1 when they do not, naming each
value; an unreadable spot, or one found more than once, is a disagreement. A
relative bump is refused while the tracks differ: it would count from one track
and could land on a version another already published (the 4.1.0 trap). An
explicit version must be greater than every track. Each spot must be found
exactly once, or nothing is written (a silent skip is how the tracks drifted).
The `copper-X.Y.Z.zip` examples in the README are rewritten best-effort.

Author: COPPER framework
"""

from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path


def _find_repo_root() -> Path:
    """Walk up to the repo root (the dir holding .git) , see check-identity-drift.py.

    A fixed `parents[4]` is wrong for at least one of the three copies (kits/core
    source, .opencode/, .claude/), and this script WRITES version bumps, so
    resolving to the wrong tree would edit the wrong files.
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".git").exists() or (parent / ".gitlab-ci.yml").exists():
            return parent
    print("ERROR: cannot find repository root (.git).", file=sys.stderr)
    raise SystemExit(2)


REPO_ROOT = _find_repo_root()
PYPROJECT = REPO_ROOT / "pyproject.toml"
README = REPO_ROOT / "README.md"
CORE_VERSION = REPO_ROOT / "kits" / "core" / "VERSION"

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
DASH_RE = re.compile(r"[–—]")  # en dash / em dash (forbidden by house rule)

# Each track: label, the module attribute holding its file, and a pattern whose
# group 1 is the version. The attribute is looked up at call time (tests patch it).
TRACKS = (
    ("pyproject.toml", "PYPROJECT", re.compile(r'^version = "([^"]+)"', re.M)),
    ("README badge", "README", re.compile(r"badge/version-([^-\s)]+)-blue")),
    ("README footer", "README", re.compile(r"_Framework version : (\S+) \([^)]*\)_")),
    ("VERSION", "CORE_VERSION", re.compile(r"\A\s*(\S+)\s*\Z")),
)


def _path(attr: str) -> Path:
    return globals()[attr]


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def read_tracks() -> dict[str, str]:
    """Each track's version, or why not (`unreadable`, `found N times`)."""
    tracks = {}
    for label, attr, pattern in TRACKS:
        text = _read(_path(attr))
        found = pattern.findall(text) if text is not None else []
        if text is None or not found:
            tracks[label] = "unreadable"
        elif len(found) > 1:
            tracks[label] = f"found {len(found)} times"
        else:
            tracks[label] = found[0]
    return tracks


def _semver(version: str) -> tuple[int, int, int] | None:
    m = SEMVER_RE.match(version)
    return tuple(int(x) for x in m.groups()) if m else None  # type: ignore[return-value]


def _show(tracks: dict[str, str]) -> str:
    return ", ".join(f"{label}: {value}" for label, value in tracks.items())


def check() -> int:
    tracks = read_tracks()
    values = set(tracks.values())
    agree = len(values) == 1 and _semver(next(iter(values))) is not None
    for label, value in tracks.items():
        print(f"  {label}: {value}")
    print("version tracks agree" if agree else "version tracks DISAGREE")
    return 0 if agree else 1


def compute_new_version(current: str, bump: str) -> str:
    if SEMVER_RE.match(bump):
        return bump  # explicit version
    m = SEMVER_RE.match(current)
    if not m:
        raise ValueError(f"current version {current!r} is not semver-like")
    major, minor, patch = (int(x) for x in m.groups())
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    if bump == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f"bump must be major|minor|patch|X.Y.Z, got {bump!r}")


def target_version(bump: str) -> str:
    """The new version, refused (ValueError) when it would not be above every track."""
    tracks = read_tracks()
    differ = len(set(tracks.values())) > 1
    if differ and not SEMVER_RE.match(bump):
        raise ValueError(
            f"the version tracks differ ({_show(tracks)}); pass an explicit X.Y.Z "
            "greater than all of them"
        )
    # TD-211 S5: a track that is not X.Y.Z cannot be compared, so is never lowered
    odd = {label: v for label, v in tracks.items() if not _semver(v)}
    if odd:
        raise ValueError(
            f"a track is unreadable or not X.Y.Z ({_show(odd)}); fix it by hand first"
        )
    # The tracks agree here unless the bump is explicit, so any one is the current
    # version; no second read of pyproject.toml that could raise past main.
    new_v = compute_new_version(tracks["pyproject.toml"], bump)
    below = [v for v in tracks.values() if _semver(v) >= _semver(new_v)]
    if below:
        raise ValueError(f"{new_v} is not greater than every track ({_show(tracks)})")
    return new_v


def rewrite(new_v: str, date: str, changes: list[str]) -> dict[Path, str]:
    """The new text of every track file; ValueError names a spot not found once."""
    texts: dict[Path, str] = {}
    for label, attr, pattern in TRACKS:
        path = _path(attr)
        text = texts.get(path, _read(path))
        found = pattern.findall(text) if text is not None else []
        if len(found) != 1:
            raise ValueError(f"{label}: found {len(found)} times in {path.name}")
        old = found[0]
        new = new_v if label != "README footer" else f"{new_v} ({date})"
        texts[path] = pattern.sub(lambda m: _swap(m, new), text, count=1)
        changes.append(f"{label}: {old} -> {new_v}")
    return _zip_examples(texts, new_v, changes)


def _swap(m: re.Match[str], new: str) -> str:
    """The match with its version group replaced (the footer's date with it)."""
    whole, start, end = m.group(0), m.start(1) - m.start(0), m.end(1) - m.start(0)
    if whole.startswith("_Framework version"):
        return f"_Framework version : {new}_"
    return whole[:start] + new + whole[end:]


def _zip_examples(texts: dict[Path, str], new_v: str, changes: list[str]) -> dict:
    """Best-effort: the `copper-X.Y.Z.zip` examples are illustrative text."""
    text = texts[README]
    count = len(re.findall(r"copper-\d+\.\d+\.\d+\.zip", text))
    if count:
        texts[README] = re.sub(
            r"copper-\d+\.\d+\.\d+\.zip", f"copper-{new_v}.zip", text
        )
        changes.append(f"README zip refs: {count}x -> copper-{new_v}.zip")
    return texts


def _parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Bump COPPER framework version (mechanical files)."
    )
    p.add_argument("bump", nargs="?", help="major | minor | patch | X.Y.Z")
    p.add_argument("--check", action="store_true", help="check the tracks agree")
    p.add_argument("--date", default=None, help="release date YYYY-MM-DD")
    p.add_argument("--dry-run", action="store_true", help="show changes, write none")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    if args.check and args.bump:
        print("error: pass either --check or a bump, not both", file=sys.stderr)
        return 2
    if not args.bump:
        if args.check:
            return check()
        print(
            "error: pass --check or a bump (major|minor|patch|X.Y.Z)", file=sys.stderr
        )
        return 2
    changes: list[str] = []
    try:
        new_v = target_version(args.bump)
        # The command passes the canonical date. Without one, a write is refused: it
        # used to write a TODO-SET-DATE placeholder into the release files (TD-201).
        if not args.date and not args.dry_run:
            raise ValueError("pass --date YYYY-MM-DD (the release date)")
        if args.date:
            _iso_date(args.date)
        edits = rewrite(new_v, args.date or "YYYY-MM-DD", changes)
    except ValueError as exc:
        print(f"error: {exc}; nothing written", file=sys.stderr)
        return 2
    return _apply(edits, new_v, changes, args.dry_run)


def _iso_date(value: str) -> None:
    """The date lands in the README footer: refuse anything but YYYY-MM-DD."""
    try:
        ok = DATE_RE.fullmatch(value) and datetime.date.fromisoformat(value)
    except ValueError:
        ok = False
    if not ok:
        raise ValueError(f"--date {value!r} is not YYYY-MM-DD")


def _apply(edits: dict[Path, str], new_v: str, changes: list[str], dry: bool) -> int:
    for path, text in edits.items():
        if DASH_RE.search(text):
            print(f"warning: {path.name} contains an en or em dash", file=sys.stderr)
    print(f"Version -> {new_v}")
    for c in changes:
        print(f"  - {c}")
    if dry:
        print("\n[dry-run] no files written.")
        return 0
    for path, text in edits.items():
        path.write_text(text, encoding="utf-8")
    print("\nWritten. NEXT (owned by /cu-version-bump, not this script):")
    print(f"  1. Add the CHANGELOG.md [{new_v}] entry")
    print("  2. Run the battery, then the release PR (with confirmation gates).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
