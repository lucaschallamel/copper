#!/usr/bin/env python3
"""Check markdown for em-dash (U+2014) and en-dash (U+2013), skipping fenced code and
exempt paths. Usage: python3 check-em-dash.py [ROOT_DIR] (default: the repository
root). Exit 0 clean, 1 violations or refused file symlinks, 2 could not check."""

from __future__ import annotations

import glob
import importlib.util
import os
import re
import sys
from fnmatch import fnmatch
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

EM_DASH = "\u2014"
EN_DASH = "\u2013"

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
    ".ruff_cache",
    ".claude",  # Git-ignored: local Claude Code settings and installed plugin rules
}

# Root only: a nested `dist/` may hold an adopter's tracked docs (TD-221).
ROOT_SKIP_DIRS = {"dist"}

# Exemption globs are TEMPLATES rooted at the discovered documentation root
# (TD-178 AC8): a hardcoded `docs-copper/` flagged a `docs/` project's records.
DOCS_ROOT_ENV = "COPPER_DOCS_ROOT"
DOCS_ROOT_CANDIDATES = ("docs-copper", "docs")
# Any of these marks a candidate as the documentation root.
DOCS_ROOT_MARKERS = ("dev-journal", "roadmap", "memory-bank")


def _refusal(override: str, why: str) -> SystemExit:
    """[REH] Say why `COPPER_DOCS_ROOT` cannot be used; returns the exit 2 to raise."""
    print(f"ERROR: {DOCS_ROOT_ENV}={_safe(override)} {why}", file=sys.stderr)
    return SystemExit(2)


def _override_name(root: Path, override: str) -> str:
    """[REH] The repo-relative name of the `COPPER_DOCS_ROOT` directory; exit 2 when it
    is outside the project, not a directory, or the project root itself."""
    real = Path(os.path.realpath(root / override))  # an absolute override replaces root
    where = _safe(str(root))
    if not real.is_relative_to(root):
        # TD-178 S4 G5: paths are repo-relative, so an outside tree cannot be scanned.
        raise _refusal(
            override,
            f"is outside {where} , this guard computes repo-relative paths and "
            "cannot scan an external tree. Point it at a directory INSIDE the project.",
        )
    if not real.is_dir():
        # TD-228: a typo must not silently exempt nothing the user expected.
        raise _refusal(
            override,
            f"is not a directory inside {where}. Point it at the project's "
            "documentation root.",
        )
    name = str(real.relative_to(root))
    if name == ".":
        # TD-228 S4: the templates would read `./roadmap/...` and match nothing.
        raise _refusal(
            override,
            "names the project root; point it at the documentation subdirectory "
            "(for example docs).",
        )
    return name


def resolve_docs_root_name(root: Path) -> str:
    """The NAME of the documentation directory ('docs-copper' or 'docs'): the
    templates match repo-relative strings. Falls back to the historical default."""
    override = os.environ.get(DOCS_ROOT_ENV)
    if override:
        return _override_name(root, override)
    for name in DOCS_ROOT_CANDIDATES:
        if any((root / name / m).is_dir() for m in DOCS_ROOT_MARKERS):
            return name
    return DOCS_ROOT_CANDIDATES[0]


EXEMPT_TEMPLATES = [
    "{docs}/roadmap/analysis/*",  # Audit reports (historical)
    "{docs}/roadmap/pipeline-audit-trail/artifacts/*",  # Pipeline artifacts
    "{docs}/roadmap/backlog/*",  # Backlog stories (historical)
    "{docs}/dev-journal/*",  # Dev journals (historical records)
    ".opencode/skills/language-formatting/*",  # the skill that documents the dash rule
    "kits/core/skills/language-formatting/*",  # US-183: migrated core copy
    "_benchmark/*",  # TD-162: gitignored third-party clones, not COPPER source
    "build/plugins/*",  # US-368: gitignored plugin build output, generated from kits/
]


def exempt_patterns(docs: str) -> list[str]:
    """EXEMPT_TEMPLATES with the discovered documentation root substituted in."""
    # Escaped: a `*`, `?` or `[` in the root name must not widen them (TD-228).
    return [p.format(docs=glob.escape(docs)) for p in EXEMPT_TEMPLATES]


def is_exempt(relative_path: str, patterns: list[str]) -> bool:
    """Check if a file path matches any exemption pattern."""
    return any(fnmatch(relative_path, pattern) for pattern in patterns)


def strip_code_blocks(text: str) -> str:
    """Blank out fenced code blocks (``` ... ```), keeping their newlines so the
    line numbers reported after a fence stay true (TD-201)."""
    return re.sub(
        r"```.*?```", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.DOTALL
    )


def _scannable_target(path: Path, root: Path, patterns: list[str]) -> Path | None:
    """[SFT] `path`'s resolved target if the gate scans it alone, else None (TD-222):
    inside the resolved `root`, under no skipped or intake folder, `*.md`, not exempt.
    `realpath`: `resolve` raises on a loop on 3.11, 3.12. Same in identity-drift."""
    target = Path(os.path.realpath(path))
    if not target.is_relative_to(root):
        return None
    *dirs, name = target.relative_to(root).parts or ("",)
    if any(d in SKIP_DIRS or _is_intake_dir(d) for d in dirs) or (
        dirs and dirs[0] in ROOT_SKIP_DIRS
    ):
        return None
    md = os.path.normcase(name).endswith(".md")
    return target if md and not is_exempt("/".join((*dirs, name)), patterns) else None


def check_file(
    filepath: Path, root: Path, patterns: list[str]
) -> list[tuple[int, str, str]] | None:
    """Return list of (line_number, dash_type, line_content) for violations, or
    None for a file symlink whose target the gate does not scan (never read, TD-222)."""
    if is_exempt(str(filepath.relative_to(root)), patterns):
        return []
    target = _scannable_target(filepath, root, patterns)
    if target is None:
        return None
    try:
        # The checked target, not the link: a swapped link no longer matters.
        text = _read_regular(target)
    except FileNotFoundError:
        # TD-221: deleted since it was listed; nothing is left to check.
        return []
    if text is None:
        return []  # not a regular file: never read
    clean = strip_code_blocks(text)
    violations: list[tuple[int, str, str]] = []
    for i, line in enumerate(clean.split("\n"), start=1):
        if EM_DASH in line:
            violations.append((i, "em-dash (U+2014)", line.strip()))
        if EN_DASH in line:
            violations.append((i, "en-dash (U+2013)", line.strip()))
    return violations


def _list_markdown(root: Path) -> list[Path]:
    """Every `.md` under `root`, skipped folders pruned; `os.walk`, as 3.11's `rglob`
    crashed on a directory deleted mid-walk (TD-221)."""
    found: list[Path] = []

    def onerror(error: OSError) -> None:
        if error.filename == str(root):
            raise error  # the root itself: never a vanished subdirectory (TD-228 S5)
        _walk_error(error)

    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
        at_root = Path(dirpath) == root
        dirnames[:] = [
            d
            for d in dirnames
            if d not in SKIP_DIRS
            and not _is_intake_dir(d)
            and not (at_root and d in ROOT_SKIP_DIRS)
        ]
        # normcase: case-insensitive on Windows only, as `rglob("*.md")` matched there.
        found.extend(
            Path(dirpath) / f for f in filenames if os.path.normcase(f).endswith(".md")
        )
    return sorted(found)


def _report(
    outside: list[str], violations: list[tuple[str, int, str, str]], patterns: list[str]
) -> bool:
    """Print the refused links and the dash violations; True when either exists."""
    if outside:
        print(
            f"FAIL: {len(outside)} file(s) resolve outside the tree or to a file the"
            " gate does not scan, through a symlink or junction (not read):"
        )
        for rel in outside:
            print(f"  {_safe(rel)}")
        print("Remediation: remove the link, or point it at a file the gate scans.")
        print()

    if violations:
        print(f"FAIL: Found {len(violations)} dash violation(s) in living docs:")
        print()
        for rel, line_no, dash_type, content in violations:
            print(f"  {_safe(rel)}:{line_no}  [{dash_type}]")
            print(f"    {_safe(content[:120])}")
            print()
        print(
            "Remediation: Replace em-dash (\\u2014) and en-dash"
            " (\\u2013) with hyphens (-)."
        )
        print("Exempt paths:", _safe(", ".join(patterns)))
        return True
    return bool(outside)


def _check_tree(
    root: Path, patterns: list[str]
) -> tuple[list[str], list[tuple[str, int, str, str]]] | None:
    """The refused links and dash violations under `root`, or None when the tree
    could not be checked (the reason printed)."""
    all_violations: list[tuple[str, int, str, str]] = []
    outside: list[str] = []
    filepath = None  # still None when the listing itself fails
    try:
        for filepath in _list_markdown(root):
            violations = check_file(filepath, root, patterns)
            rel = str(filepath.relative_to(root))
            if violations is None:
                outside.append(rel)
                continue
            all_violations.extend((rel, *v) for v in violations)
    except (OSError, UnicodeDecodeError) as exc:
        # Could not check (unreadable or undecodable): exit 2, never read as a verdict.
        where = f" {filepath.relative_to(root)}:" if filepath else ""
        print(_safe(f"ERROR: could not check the tree:{where} {exc}"), file=sys.stderr)
        return None
    return outside, all_violations


def main() -> int:
    # A report, never a traceback, when stdout cannot encode a dash (TD-228 S5).
    reconfigure = getattr(sys.stdout, "reconfigure", None)  # a file, not a StringIO
    if reconfigure:
        reconfigure(errors="backslashreplace")
    arg = sys.argv[1] if len(sys.argv) > 1 else _find_repo_root()
    root = Path(os.path.realpath(arg))  # `resolve` raises on a loop on 3.11, 3.12
    if not (root / ".gitlab-ci.yml").exists() and not (root / ".git").exists():
        print(
            f"ERROR: Cannot find repository root from {_safe(str(root))}",
            file=sys.stderr,
        )
        return 2
    patterns = exempt_patterns(resolve_docs_root_name(root))
    checked = _check_tree(root, patterns)
    if checked is None:
        return 2
    if _report(*checked, patterns):
        return 1
    print("PASS: No em-dash or en-dash violations found in living docs.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
