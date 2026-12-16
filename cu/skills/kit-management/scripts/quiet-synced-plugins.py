#!/usr/bin/env python3
"""Quiet project profile: switch off the plugins claude.ai syncs (SP-132).

Claude Code loads every plugin synced from the user's claude.ai account into
every session. SP-132 measured them at about 11,200 tokens of first-call input and
112,000 skill-listing characters, against a 30,000-character listing budget. A
project-level `enabledPlugins` entry set to false switches a synced plugin off
for that project only.

This script reads the synced plugin names from
`~/.claude/plugins/synced/*/manifest.json` and writes `"<name>@synced": false`
for each into the project's `.claude/settings.local.json` (keep it git-ignored; a new
file that is not ignored draws a warning). It merges:
other keys are kept, and an entry the user already set (true or false) is never
changed.

Usage:
    quiet-synced-plugins.py [--project DIR] [--synced-dir DIR] [--check]
                            [--follow-symlink]

Exit codes: 0 done (or nothing to do), 1 `--check` found synced plugins not yet
set, 2 error (nothing is written): a missing project folder, a malformed or
duplicate-key settings file, a dangling, looping or outside-the-project symlink,
a write error, or a change made to the file while the script ran.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# Plugin names as Claude Code marketplaces publish them; anything else is skipped.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class ConcurrentChange(Exception):
    """The settings file changed between reading it and replacing it."""


def manifest_plugins(manifest: Path) -> list:
    """The plugin list of one manifest; [] with a warning when it cannot be used."""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"WARNING: skipped {manifest}: {exc}", file=sys.stderr)
        return []
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, list):
        print(f"WARNING: skipped {manifest}: no plugins list", file=sys.stderr)
        return []
    return plugins


def synced_names(synced_dir: Path) -> list[str]:
    """Plugin names from every account manifest under the synced folder."""
    names: set[str] = set()
    for manifest in sorted(synced_dir.glob("*/manifest.json")):
        for plugin in manifest_plugins(manifest):
            name = plugin.get("name") if isinstance(plugin, dict) else None
            if isinstance(name, str) and NAME_RE.match(name):
                names.add(name)
            elif name is not None:
                print(f"WARNING: skipped plugin name {name!r:.80}", file=sys.stderr)
    return sorted(names)


def no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    """Refuse duplicate keys: rewriting the file would silently keep only the last."""
    keys = [k for k, _ in pairs]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    if dupes:
        raise ValueError(f"duplicate keys {dupes}")
    return dict(pairs)


def load_settings(path: Path) -> dict:
    """The settings object, or {} when absent. Raises ValueError on a bad file."""
    for link in (path.parent, path):  # .claude/ and the settings file itself
        if link.is_symlink() and not link.exists():
            raise ValueError(f"{link} is a dangling or looping symlink")
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=no_duplicates)
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    if not isinstance(data.get("enabledPlugins", {}), dict):
        raise ValueError(f"{path}: enabledPlugins is not an object")
    return data


def missing_keys(settings: dict, names: list[str]) -> list[str]:
    """Synced plugin keys not set yet (an explicit true or false is kept)."""
    enabled = settings.get("enabledPlugins", {})
    for key, value in enabled.items():
        if key.endswith("@synced") and not isinstance(value, bool):
            print(
                f"WARNING: {key} is {value!r:.40}, not true or false; kept",
                file=sys.stderr,
            )
    return [f"{n}@synced" for n in names if f"{n}@synced" not in enabled]


def current_umask() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return mask


def file_stamp(path: Path) -> tuple[int, int] | None:
    """Modification time and size, or None when absent: detects a concurrent write."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_mtime_ns, st.st_size)


def write_atomic(path: Path, data: dict, expected: tuple[int, int] | None) -> None:
    """Replace the file in one step, keeping its mode; a symlink's target is written.

    Raises ConcurrentChange if the file no longer matches `expected` (its stamp when
    read), so a write made meanwhile, by a running Claude Code session, is not lost.
    """
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o7777 if path.exists() else 0o666 & ~current_umask()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".settings.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        # shortcut: a write landing between this check and os.replace, or a same-size
        # write within the filesystem's mtime resolution, is missed; upgrade to a file
        # lock if Claude Code ever documents one for its settings files.
        if file_stamp(path) != expected:
            raise ConcurrentChange(f"{path} changed while the script ran")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--project", default=".", help="project root (default: current folder)"
    )
    parser.add_argument(
        "--synced-dir",
        default=str(Path.home() / ".claude" / "plugins" / "synced"),
        help="claude.ai synced plugins folder",
    )
    parser.add_argument(
        "--check", action="store_true", help="report only, write nothing"
    )
    parser.add_argument(
        "--follow-symlink",
        action="store_true",
        help="allow a symlinked settings file or .claude folder leading outside",
    )
    return parser


def target_problem(project: Path, target: Path, follow: bool) -> str | None:
    """Why the target must not be written, or None."""
    if not project.is_dir():
        return f"project folder {project} does not exist"
    try:
        resolved = target.resolve()
    except (OSError, RuntimeError):  # Python 3.11-3.12 raise RuntimeError on a loop
        return f"{target} is a dangling or looping symlink"
    if not follow and not resolved.is_relative_to(project.resolve()):
        return (
            f"{target} leads outside the project to {resolved}; pass --follow-symlink"
        )
    return None


def warn_if_not_ignored(project: Path, target: Path) -> None:
    """A new settings.local.json should be git-ignored: it lists the user's plugins."""
    try:
        rc = subprocess.run(
            ["git", "-C", str(project), "check-ignore", "-q", str(target.resolve())],
            capture_output=True,
            check=False,
        ).returncode
    except OSError:
        return
    if rc == 1:  # 0 ignored, 128 not a repository: nothing to say
        print(
            f"WARNING: {target} is not git-ignored; add it to .gitignore",
            file=sys.stderr,
        )


def write_profile(
    project: Path, target: Path, settings: dict, missing: list[str], stamp
) -> int:
    settings.setdefault("enabledPlugins", {}).update({key: False for key in missing})
    try:
        write_atomic(target, settings, stamp)
    except ConcurrentChange as exc:
        print(f"ERROR: {exc}; nothing written, run it again", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"ERROR: cannot write {target}: {exc}; nothing written", file=sys.stderr)
        return 2
    if stamp is None:
        warn_if_not_ignored(project, target)
    print(
        f"Switched off {len(missing)} synced plugins in {target.resolve()};"
        " restart Claude Code to apply."
    )
    return 0


def report_check(names: list[str], missing: list[str], target: Path) -> int:
    for key in missing:
        print(f"not set: {key}")
    print(f"{len(names) - len(missing)}/{len(names)} synced plugins set in {target}")
    return 1 if missing else 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    project = Path(args.project)
    target = project / ".claude" / "settings.local.json"
    # --check writes nothing, so a symlink leading outside is not refused there.
    problem = target_problem(project, target, args.follow_symlink or args.check)
    if problem:
        print(f"ERROR: {problem}; nothing written", file=sys.stderr)
        return 2
    names = synced_names(Path(args.synced_dir))
    try:
        stamp = file_stamp(target)
        settings = load_settings(target)
    except (OSError, ValueError) as exc:
        print(f"ERROR: cannot read {target}: {exc}; nothing written", file=sys.stderr)
        return 2

    missing = missing_keys(settings, names)
    if not names:
        print(f"No synced plugins found under {args.synced_dir}; nothing to do.")
        return 0
    if args.check:
        return report_check(names, missing, target)
    if not missing:
        print(f"All {len(names)} synced plugins already set in {target}; unchanged.")
        return 0
    return write_profile(project, target, settings, missing, stamp)


if __name__ == "__main__":
    sys.exit(main())
