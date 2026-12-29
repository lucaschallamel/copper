"""The S5 security-review evidence check (US-393 AC3, AC9, AC10; D8, D14, D20).

`pipeline_validator.py verify <story> S5_ARCH_SEC_COMP_REVIEW` calls `problems()`.

A record with `change_surface.security_sensitive: true` ran the security-audit skill
in full-audit mode (D7). The full `findings.json` stays outside version control
(D20); the story's artefact folder holds a redacted summary and the coverage ledger:

    Findings summary: <path>        this story's redacted summary (tracked)
    Findings digest: sha256:<hex>   SHA-256 of the full findings.json
    Findings JSON: <path>           where the full file lives (optional, untracked)
    Coverage ledger: <path>         this story's ledger (tracked)
    Audit source ref: <commit>      the commit the audit read

The ledger passes the vendored validator and covers every changed trust-boundary
path; the summary carries no detail and no unfixed Critical or High (D14); when the
full file is present it is untracked, passes its validator, matches the digest and
agrees with the summary. A record that is not security-sensitive states
`no trust boundary touched: <reason>`, or `trust boundary touched, not
security-sensitive: <reason>` when its diff touches a path in the project's list,
read from the default branch so a story cannot edit the list that judges it (D5,
D6, D12). Anything that cannot be checked is an error naming the cause (TD-201).
With no list on the default branch S5 fails for every record, and the error names
the starter list to copy (TD-210); an absent full findings file is a warning.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

SUMMARY = "Findings summary:"
DIGEST = "Findings digest:"
FINDINGS = "Findings JSON:"
LEDGER = "Coverage ledger:"
SOURCE_REF = "Audit source ref:"
CHANGED_AFTER = "Changed after audit:"
NO_BOUNDARY = "no trust boundary touched:"
TOUCHED = "trust boundary touched, not security-sensitive:"
PATH_LIST = "trust-boundary-paths.json"
FINDINGS_VALIDATOR = "validate-findings.cjs"
LEDGER_VALIDATOR = "validate-coverage-ledger.cjs"
TIMEOUT_S = 60
MAX_BYTES = 5 * 1024 * 1024  # the vendored validators' own input cap
OPEN_UNITS = {"planned", "in_progress"}
COVERING_UNITS = {"covered", "candidate"}
SUMMARY_KEYS = {"fingerprint", "verdict", "severity", "title", "disposition"}
MUST_FIX = {"critical", "high"}
SEVERITIES = ("critical", "high", "medium", "low", "informational")  # the skill's enum
STARTER = "framework-authoring/resources/trust-boundary-paths.starter.json"
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_FILED = re.compile(r"filed:[A-Z]{2,4}-\d+")

Problems = tuple[list[str], list[str]]


def program(name: str, root: Path) -> str:
    """The program's absolute path, never one the project holds: Windows looks in the
    current folder first, and PATH may name a folder of the project. Also stated in
    `pipeline_validator`, which must not trust this file, the one it guards."""
    inside = root.resolve()
    folders = [
        folder
        for folder in os.environ.get("PATH", os.defpath).split(os.pathsep)
        if os.path.isabs(folder) and not Path(folder).resolve().is_relative_to(inside)
    ]
    found = shutil.which(name, path=os.pathsep.join(folders))
    if not found or not os.path.isabs(found):
        raise FileNotFoundError(f"no {name} on PATH outside the project")
    return found


# Every changed path: a rename as both its sides, a submodule whatever its settings.
DIFF = ("diff", "--name-only", "-z", "--no-renames", "--ignore-submodules=none")


@dataclass
class Git:
    """The story's view of git: its branch against the default branch."""

    root: Path
    branch: str | None = None
    _base: str | None = field(default=None, repr=False)

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [program("git", self.root), "-C", str(self.root), *args],
            capture_output=True,
            text=True,
            # A non-UTF-8 path stays a checkable string; it may carry lone surrogates,
            # which pipeline_validator's json.dumps (ensure_ascii) escapes safely.
            errors="surrogateescape",
            check=False,
        )

    def base(self) -> str:
        """origin/HEAD, else origin/main, else main (a stale local main lags)."""
        if self._base is None:
            # Full ref names: a bare `origin/main` or `main` resolves to a tag of
            # that name first, so a pushed tag could stand in (TD-216 S5 audit).
            head = self.run("symbolic-ref", "-q", "refs/remotes/origin/HEAD")
            remote = self.run("rev-parse", "--verify", "-q", "refs/remotes/origin/main")
            if head.returncode == 0 and head.stdout.strip():
                self._base = head.stdout.strip()
            elif remote.returncode == 0:
                self._base = "refs/remotes/origin/main"
            else:
                self._base = "refs/heads/main"
        return self._base

    def tip(self) -> str:
        return self.branch or "HEAD"

    def changed(self) -> list[str]:
        """Paths the story changed; renames list both sides (`--no-renames`).

        `-z` keeps each name as git stores it: without it git quotes a name with a
        non-ASCII byte, a double quote or a backslash, and no glob matches (TD-210).
        """
        span = f"{self.base()}...{self.tip()}"
        proc = self.run(*DIFF, span)
        if proc.returncode != 0:
            raise RuntimeError(
                f"git diff {span} failed: cannot list the story's changed paths"
                " (is the branch present locally?)"
            )
        paths = [p for p in proc.stdout.split("\0") if p]
        if not paths:
            raise RuntimeError(f"git diff {span} is empty: the branch has no change")
        return paths

    def show_base(self, rel: str) -> str | None:
        """`rel` as the default branch has it; None when the file is not there."""
        proc = self.run("show", f"{self.base()}:{rel}")
        if proc.returncode == 0:
            return proc.stdout
        if self.run("rev-parse", "--verify", "-q", self.base()).returncode != 0:
            raise RuntimeError(f"git cannot resolve {self.base()}: cannot read {rel}")
        return None

    def committed_problem(self, rel: str, data: bytes) -> str | None:
        """Why `data` is not `rel` as committed at the tip (TD-216 AC2), or None.

        `./` reads `rel` from `root`, not the repository's top, so a project in a
        subfolder of its repository is judged too (S4 #4). The blob is compared
        unfiltered: with `core.autocrlf` the working copy never matches and S5 fails
        closed, as it already does on Windows (no `O_NOFOLLOW`).
        """
        proc = subprocess.run(
            [program("git", self.root), "-C", str(self.root)]
            + ["show", f"{self.tip()}:./{rel}"],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            if self.run("rev-parse", "--verify", "-q", self.tip()).returncode != 0:
                raise RuntimeError(
                    f"git cannot resolve {self.tip()}: cannot read {rel}"
                )
            return f"not committed at {self.tip()}: commit it, S5 judges the tip"
        if proc.stdout != data:
            return f"differs from the copy committed at {self.tip()}: commit it"
        return None

    def changed_since(self, ref: str) -> list[str]:
        """Paths changed from `ref` to the tip (`-z`, `--no-renames`, as `changed`)."""
        proc = self.run(*DIFF, ref, self.tip())
        if proc.returncode != 0:
            raise RuntimeError(f"git diff {ref} {self.tip()} failed")
        return [p for p in proc.stdout.split("\0") if p]

    def is_story_commit(self, sha: str) -> bool:
        """On the story branch and not already on the default branch."""
        on_tip = self.run("merge-base", "--is-ancestor", sha, self.tip())
        on_base = self.run("merge-base", "--is-ancestor", sha, self.base())
        return on_tip.returncode == 0 and on_base.returncode != 0

    def ignored(self, path: Path) -> bool:
        return self.run("check-ignore", "-q", str(path)).returncode == 0


def problems(
    root: Path,
    pipeline_dir: str,
    yaml_data: dict,
    stage_data: dict,
    skill_dir: Path,
    git: Git,
    *,
    story_id: str,
) -> Problems:
    """Errors and warnings for an S5 record; ([], []) when it passes."""
    lines = [str(line) for line in (stage_data.get("evidence") or [])]
    surface = yaml_data.get("change_surface") or {}
    globs, problem = _globs(git, f"{pipeline_dir}/{PATH_LIST}")
    if problem:
        return [problem], []
    if globs is None:  # TD-210: no list, no path check, so no pass for any record
        return [_no_list(skill_dir, git, f"{pipeline_dir}/{PATH_LIST}")], []
    sensitive = surface.get("security_sensitive")
    if sensitive is not None and not isinstance(sensitive, bool):  # S5 review 5 #3
        return [
            f"change_surface.security_sensitive is {sensitive!r}: true or false"
        ], []
    if sensitive is True:
        audit = Audit(
            root, f"{pipeline_dir}/artifacts", skill_dir, story_id, git, globs
        )
        errors, warnings = _audit_problems(audit, lines)
    else:
        errors, warnings = _boundary_problems(globs, lines, git)
    return errors, warnings + _starter_warning(skill_dir, globs)


def _starter_warning(skill_dir: Path, globs: list[str]) -> list[str]:
    """A list still equal to the shipped starter passes, but says so (TD-216 AC4)."""
    starter = skill_dir.parent / STARTER
    try:
        paths = json.loads(_read_bytes(starter).decode("utf-8")).get("paths")
    except (OSError, ValueError, AttributeError):
        return []  # the starter is advisory: absent or unreadable, nothing to compare
    if not isinstance(paths, list) or set(paths) != set(globs):
        return []
    return [
        f"advice: the trust-boundary list's paths equal the starter list {starter};"
        " tailor it to the paths that cross a trust boundary in this repository"
    ]


def _no_list(skill_dir: Path, git: Git, rel: str) -> str:
    """The absent-list error, naming the starter where it is installed (TD-210)."""
    starter = skill_dir.parent / STARTER
    where = (
        str(starter) if starter.is_file() else f"skills/{STARTER} in the COPPER install"
    )
    return (
        f"{rel} is not on the default branch ({git.base()}): S5 cannot check the"
        f" story's paths. Copy the starter list {where} to {rel}, edit its globs for"
        " this repository, and commit it to the default branch; the other S5"
        " checks run once the list exists"
    )


def _value(lines: list[str], prefix: str) -> str | None:
    """The rest of the first evidence line that STARTS with `prefix` (quotes
    stripped) and carries a real value: empty or `<placeholder>` does not count."""
    for line in lines:
        text = line.strip().strip("`'\"").strip()
        if not text.startswith(prefix):
            continue
        value = text[len(prefix) :].strip().strip("`'\"").strip()
        if value and not (value.startswith("<") and value.endswith(">")):
            return value
    return None


def _read_bytes(path: Path) -> bytes:
    """One capped, no-follow read: what the validator accepted is what is used."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"{path.name} exceeds {MAX_BYTES} bytes")
    return data


def _read_json(path: Path) -> object:
    return json.loads(_read_bytes(path).decode("utf-8"))


# --- security-sensitive: ledger, summary, source ref, full findings -------


@dataclass(frozen=True)
class Audit:
    """What the security-sensitive check needs to know about the story."""

    root: Path
    artefacts: str
    skill_dir: Path
    story_id: str
    git: Git
    globs: list[str]


def _audit_problems(audit: Audit, lines: list[str]) -> Problems:
    errors: list[str] = []
    for prefix, check in ((LEDGER, _ledger_problem), (SUMMARY, _summary_problem)):
        value = _value(lines, prefix)
        if not value:
            errors.append(
                f"security-sensitive S5 evidence lacks a '{prefix} <path>' line"
            )
            continue
        path, problem = _contained(audit, value)
        problem = problem or _committed(audit, value, path) or check(audit, path)
        if problem:
            errors.append(f"{prefix} {value}: {problem}")
    ref_errors = _ref_problems(audit, lines)
    errors += ref_errors or _after_audit_problems(audit, lines)
    digest = _value(lines, DIGEST)
    if not digest or not _SHA256.fullmatch(digest):
        errors.append(
            f"security-sensitive S5 evidence lacks a '{DIGEST} sha256:<hex>' line"
        )
        return errors, []
    if errors:
        return errors, []
    return _full_findings(audit, lines, digest)


def _contained(audit: Audit, value: str) -> tuple[Path, str | None]:
    """This story's tracked file, inside the artefact folder, no symlink on the way."""
    root = audit.root.resolve()
    folder = (root / audit.artefacts).resolve()
    path = (root / value).resolve()
    if Path(value).is_absolute() or not path.is_relative_to(folder):
        return path, f"must be a file inside the artefact folder {audit.artefacts}/"
    if Path(os.path.normpath(root / value)) != path:
        return path, "must not pass through a symbolic link"
    if not Path(value).name.startswith(f"{audit.story_id}-s5-"):
        return (
            path,
            f"must be this story's file ({audit.story_id}-s5-...), not another's",
        )
    if not path.is_file():
        return path, "not found"
    return path, None


def _committed(audit: Audit, value: str, path: Path) -> str | None:
    """The working copy is the one committed at the tip (TD-216 AC2).

    The validators read the file again after this comparison: a local process that
    swaps it in between is outside the threat model (S4 #5, recorded in ADR-055).
    """
    try:
        data = _read_bytes(path)
        return audit.git.committed_problem(
            Path(os.path.normpath(value)).as_posix(), data
        )
    except (OSError, ValueError, RuntimeError) as error:
        return str(error)


def _validate(root: Path, script: Path, path: Path) -> str | None:
    try:
        node = program("node", root)
    except FileNotFoundError:
        return f"node not found on PATH: cannot run {script.name} (install node)"
    if not script.is_file():
        return f"validator not found: {script}"
    try:
        proc = subprocess.run(
            [node, str(script), str(path)],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            cwd=root,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"{script.name} timed out after {TIMEOUT_S}s"
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or [""]
        return f"{script.name} rejected it (exit {proc.returncode}): {tail[0][:200]}"
    return None


def _ledger_problem(audit: Audit, path: Path) -> str | None:
    problem = _validate(audit.root, audit.skill_dir / LEDGER_VALIDATOR, path)
    if problem:
        return problem
    units = _read_json(path)
    return _coverage_problem(units) or _scope_problem(units, audit)


def _coverage_problem(units: list) -> str | None:
    """The ledger must show coverage: units exist, none open, one covering (D8)."""
    statuses = {unit.get("status") for unit in units}
    if not statuses:
        return "no coverage unit: the ledger must show what the audit covered"
    if OPEN_UNITS & statuses:
        return f"units still open {sorted(OPEN_UNITS & statuses)}: audit unfinished"
    if not COVERING_UNITS & statuses:
        return "no unit covered: every unit is deferred, blocked or out of scope"
    return None


def _scope_problem(units: list, audit: Audit) -> str | None:
    """Reviewed paths meet the diff and include every changed boundary path (M2)."""
    # A unit's reviewed_paths already hold every check's paths (the validator
    # refuses a check path missing from them), so the units are enough.
    # Only a unit that reviewed its paths counts: a deferred, blocked or out of
    # scope unit names paths nobody read (TD-216 S5 audit note).
    reviewed = {
        p
        for unit in units
        if unit.get("status") in COVERING_UNITS
        for p in unit.get("reviewed_paths") or []
    }
    try:
        diff = audit.git.changed()
    except RuntimeError as error:
        return str(error)
    if not reviewed & set(diff):
        return "the ledger reviews none of the story's changed paths"
    globs = audit.globs
    missing = [
        p
        for p in diff
        if any(fnmatch.fnmatch(p, g) for g in globs) and p not in reviewed
    ]
    if missing:
        return f"changed trust-boundary paths not reviewed: {', '.join(missing[:5])}"
    return None


def _summary_problem(audit: Audit, path: Path) -> str | None:
    """Redacted (allowed keys only) and no unfixed Critical or High (D14, D20)."""
    entries = _read_json(path)
    if not isinstance(entries, list):
        return "must be a JSON list of summary entries"
    for entry in entries:
        problem = _entry_problem(entry)
        if problem:
            return problem
    return None


def _entry_problem(entry: object) -> str | None:
    if not isinstance(entry, dict) or set(entry) != SUMMARY_KEYS:
        return f"each entry holds exactly {sorted(SUMMARY_KEYS)} (no finding detail)"
    fp, verdict, severity = entry["fingerprint"], entry["verdict"], entry["severity"]
    disposition = str(entry["disposition"])
    if verdict == "confirmed":
        if severity not in SEVERITIES:  # "High" would slip past MUST_FIX (TD-210)
            words = ", ".join(SEVERITIES)
            return f"{fp}: a confirmed finding's severity is one of {words}"
        if severity in MUST_FIX and disposition != "fixed":
            return (
                f"{fp}: a confirmed {severity} finding must be fixed before the merge"
            )
        if disposition != "fixed" and not _FILED.fullmatch(disposition):
            return f"{fp}: a confirmed finding is 'fixed' or 'filed:<STORY-ID>'"
    elif verdict not in ("needs_validation", "rejected"):
        return f"{fp}: unknown verdict {verdict!r}"
    elif severity is not None:
        return f"{fp}: only a confirmed finding carries a severity"
    return None


def _ref_problems(audit: Audit, lines: list[str]) -> list[str]:
    ref = _value(lines, SOURCE_REF)
    if not ref or not _COMMIT.fullmatch(ref):
        return [f"security-sensitive S5 evidence lacks a '{SOURCE_REF} <40-hex>' line"]
    if not audit.git.is_story_commit(ref):
        return [f"{SOURCE_REF} {ref}: not a commit of this story's branch"]
    return []


def _after_audit_problems(audit: Audit, lines: list[str]) -> list[str]:
    """A trust-boundary path changed after the audited commit is listed, so the
    record says what the audit did not read (TD-216 S5: the ref was not bound)."""
    ref = _value(lines, SOURCE_REF) or ""
    try:
        later = audit.git.changed_since(ref)
    except RuntimeError as error:
        return [str(error)]
    listed = set()  # comma-separated exact paths (a path may hold a space)
    for line in lines:
        text = line.strip().strip("`'\"").strip()
        if text.startswith(CHANGED_AFTER):
            for token in text[len(CHANGED_AFTER) :].split(","):
                listed.add(token.strip().strip("`'\"").strip())
    missing = [
        p
        for p in later
        if any(fnmatch.fnmatch(p, g) for g in audit.globs) and p not in listed
    ]
    if not missing:
        return []
    return [
        f"trust-boundary paths changed after {SOURCE_REF} {ref[:12]} are not listed"
        f" in a '{CHANGED_AFTER} <paths>' line: {', '.join(missing[:5])}"
    ]


def _full_findings(audit: Audit, lines: list[str], digest: str) -> Problems:
    """When the full file is here: untracked, valid, matching the digest and summary."""
    value = _value(lines, FINDINGS)
    path = Path(value).expanduser() if value else None
    if path is not None and not path.is_absolute():
        path = audit.root / path
    if path is None or not path.is_file():
        return [], [
            "not checked: full findings.json not present here: digest and summary"
            " not compared"
        ]
    resolved = path.resolve()
    if resolved.is_relative_to(audit.root.resolve()) and not audit.git.ignored(
        resolved
    ):
        return [
            f"{FINDINGS} {value}: the full findings must stay out of version control"
        ], []
    problem = _validate(audit.root, audit.skill_dir / FINDINGS_VALIDATOR, resolved)
    if problem:
        return [f"{FINDINGS} {value}: {problem}"], []
    data = _read_bytes(resolved)
    if f"sha256:{hashlib.sha256(data).hexdigest()}" != digest:
        return [f"{FINDINGS} {value}: does not match {DIGEST} {digest}"], []
    records = json.loads(data.decode("utf-8"))
    summary = _read_json((audit.root / (_value(lines, SUMMARY) or "")).resolve())
    full = {(r["fingerprint"], r["verdict"], _severity(r)) for r in records}
    told = {(e["fingerprint"], e["verdict"], e["severity"]) for e in summary}
    if full != told:
        return [
            f"{SUMMARY} disagrees with the full findings"
            " (fingerprint, verdict, severity)"
        ], []
    return [], []


def _severity(record: dict) -> str | None:
    return (record.get("severity") or {}).get("overall_severity")


# --- not security-sensitive: the boundary claim ---------------------------


def _boundary_problems(globs: list[str], lines: list[str], git: Git) -> Problems:
    try:
        touched = [
            p for p in git.changed() if any(fnmatch.fnmatch(p, g) for g in globs)
        ]
    except RuntimeError as error:
        return [str(error)], []
    if touched:
        return _claim(lines, TOUCHED, touched[:5]), []
    return _claim(lines, NO_BOUNDARY, []), []


def _globs(git: Git, rel: str) -> tuple[list[str] | None, str | None]:
    """The trust-boundary globs as the default branch has them (D12, M3)."""
    try:
        text = git.show_base(rel)
    except RuntimeError as error:
        return None, str(error)
    if text is None:
        return None, None
    try:
        data = json.loads(text)
    except ValueError as error:
        return None, f"{PATH_LIST} is unreadable: {error}"
    data = data if isinstance(data, dict) else {}
    paths = data.get("paths")
    if not isinstance(data.get("version"), str):
        return None, f"{PATH_LIST} must carry a 'version' string"
    globs_ok = isinstance(paths, list) and all(isinstance(p, str) for p in paths)
    if not (globs_ok and paths):
        return None, f"{PATH_LIST} must hold a non-empty 'paths' list of globs"
    return paths, None


def _claim(lines: list[str], prefix: str, touched: list[str]) -> list[str]:
    if _value(lines, prefix):
        return []
    because = f" (the diff touches {', '.join(touched)})" if touched else ""
    return [f"S5 evidence lacks a '{prefix} <reason>' line{because}"]
