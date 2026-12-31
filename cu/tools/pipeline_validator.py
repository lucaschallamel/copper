#!/usr/bin/env python3
# ruff: noqa: E501
"""
Pipeline Validator - COPPER Story Delivery Pipeline

Invoked by /cu-pipe: on OpenCode 2 through the cu-pipeline-validator plugin tool (TD-207),
elsewhere directly.
Validates evidence, status consistency, and cross-references for the cu-pipe pipeline.

Usage:
    python3 pipeline_validator.py verify  <story_id> <stage> [--root DIR]
    python3 pipeline_validator.py status  <story_id>           [--root DIR]
    python3 pipeline_validator.py audit                        [--root DIR]

The verbs init, complete, force and reopen write a record's stage fields; their
code is in pipeline_state.py and their arguments in pipeline_args.py (US-400, ADR-058).

Exit codes: 0 = pass, 1 = validation failure, 2 = runtime error
Output: JSON to stdout
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# TD-178: the documentation root is DISCOVERED, not hardcoded. Changed LAST of the
# targets (S2 W4) , this is the pipeline's OWN instrument, so the six guards proved
# the contract before it was applied here. `--root` already existed and remains the
# explicit layer.
DOCS_ROOT_ENV = "COPPER_DOCS_ROOT"
DOCS_ROOT_CANDIDATES = ("docs-copper", "docs")
DOCS_ROOT_MARKERS = ("roadmap", "dev-journal")
TRAIL_SUBPATH = "roadmap/pipeline-audit-trail"


def _docs_root_name(root: Path) -> str:
    """NAME of the documentation directory; historical default if none matches."""
    override = os.environ.get(DOCS_ROOT_ENV)
    if override:
        # TD-178 S4 G4: keep the override USABLE. Returning the bare basename
        # discarded its directory, so an override outside the project resolved to
        # `root/<basename>` , which does not exist. Relative to `root` where
        # possible (these callers join it onto `root`), absolute otherwise.
        candidate = Path(override)
        try:
            return str(candidate.relative_to(root))
        except ValueError:
            return str(candidate)
    # A branch that adds a second folder must not choose which records are judged.
    trails = [n for n in DOCS_ROOT_CANDIDATES if (root / n / TRAIL_SUBPATH).is_dir()]
    if len(trails) > 1:
        raise ValueError(
            f"{' and '.join(trails)} each hold {TRAIL_SUBPATH}: remove one, or name"
            f" the documentation root in {DOCS_ROOT_ENV}"
        )
    if trails:
        return trails[0]
    for name in DOCS_ROOT_CANDIDATES:
        candidate = root / name
        if candidate.is_dir() and any(
            (candidate / m).is_dir() for m in DOCS_ROOT_MARKERS
        ):
            return name
    return DOCS_ROOT_CANDIDATES[0]


_DOCS = DOCS_ROOT_CANDIDATES[0]
PIPELINE_DIR = f"{_DOCS}/roadmap/pipeline-audit-trail"
STORY_DIR = f"{_DOCS}/roadmap/backlog"
ARTIFACTS_DIR = f"{PIPELINE_DIR}/artifacts"
DEV_JOURNAL_DIR = f"{_DOCS}/dev-journal"


def _bind_docs_root(root: Path) -> None:
    """Rebind the module-level path constants to the discovered documentation root."""
    global _DOCS, PIPELINE_DIR, STORY_DIR, ARTIFACTS_DIR, DEV_JOURNAL_DIR
    _DOCS = _docs_root_name(root)
    PIPELINE_DIR = f"{_DOCS}/roadmap/pipeline-audit-trail"
    STORY_DIR = f"{_DOCS}/roadmap/backlog"
    ARTIFACTS_DIR = f"{PIPELINE_DIR}/artifacts"
    DEV_JOURNAL_DIR = f"{_DOCS}/dev-journal"


# Status enums (from cu-pipe.md Phase 3)
PIPELINE_TOP_LEVEL_STATUSES = {"active", "completed", "abandoned"}
STAGE_LEVEL_STATUSES = {
    "pending",
    "in_progress",
    "completed",
    "blocked",
    "bypassed",
    "abandoned",
}

# Records tagged schema_version: 1 are the TD-171 AC1 legacy quarantine ,
# accurate histories of the May-2026 pipeline schema, skipped (and counted)
# by the audit rather than judged against a schema they were never written to.
LEGACY_SCHEMA_VERSION = 1


def _load_quality_gate_vocabulary() -> dict[str, frozenset[str]]:
    """Load the canonical quality-gate status classes (BUG-004).

    Mirrors ``_load_story_statuses`` deliberately: same file, same
    beside-the-script path resolution (valid across the kits/core, .opencode and
    .claude layouts), and the same FAIL-CLOSED contract , exit 2 on a missing or
    malformed vocabulary rather than a guessed enum. A checker that cannot load
    its own vocabulary must not decide that gates passed.

    Returns three lowercase alias sets keyed ``pass`` / ``not_applicable`` /
    ``fail``. A status matching none of them is UNKNOWN and fails at the call
    site , see ``_check_quality_gates_pass``.
    """
    vocab_path = Path(__file__).resolve().parent / "status-vocabulary.json"
    try:
        classes = json.loads(vocab_path.read_text(encoding="utf-8"))[
            "quality_gate_status"
        ]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(
            json.dumps(
                {"error": f"Cannot load quality-gate vocabulary at {vocab_path}: {exc}"}
            )
        )
        sys.exit(2)
    if not isinstance(classes, dict) or set(classes) != {
        "pass",
        "not_applicable",
        "fail",
    }:
        print(
            json.dumps(
                {
                    "error": f"Malformed quality_gate_status in {vocab_path}: expected "
                    f"exactly the keys pass/not_applicable/fail"
                }
            )
        )
        sys.exit(2)
    out: dict[str, frozenset[str]] = {}
    for key, values in classes.items():
        if (
            not isinstance(values, list)
            or not values
            or not all(isinstance(v, str) for v in values)
        ):
            print(
                json.dumps(
                    {"error": f"Malformed quality_gate_status.{key} in {vocab_path}"}
                )
            )
            sys.exit(2)
        out[key] = frozenset(v.strip().lower() for v in values)
    return out


def _load_story_statuses() -> frozenset[str]:
    """Load the canonical story-status set from the shared vocabulary (TD-171 AC3).

    One definition point for this validator AND user-story-validator.py ,
    the file sits beside this script in tools/ in every layout. Fail closed:
    exit 2 (runtime error), never a silently guessed enum.
    """
    vocab_path = Path(__file__).resolve().parent / "status-vocabulary.json"
    try:
        values = json.loads(vocab_path.read_text(encoding="utf-8"))["story_status"]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(
            json.dumps(
                {
                    "error": f"Cannot load canonical status vocabulary at {vocab_path}: {exc}"
                }
            )
        )
        sys.exit(2)
    if (
        not isinstance(values, list)
        or not values
        or not all(isinstance(v, str) for v in values)
    ):
        print(json.dumps({"error": f"Malformed story_status list in {vocab_path}"}))
        sys.exit(2)
    return frozenset(values)


STORY_FRONTMATTER_STATUSES = _load_story_statuses()

# Required fields per completed stage
COMPLETED_STAGE_REQUIRED_FIELDS = {"status", "completed_at", "evidence"}

STAGE_ORDER = (
    "S0_SELECT",
    "S1_KICKOFF",
    "S2_PLAN",
    "S3_EXECUTE",
    "S4_CODE_REVIEW",
    "S5_ARCH_SEC_COMP_REVIEW",
    "S6_TEST_QUALITY_VERIFY",
    "S7_CRITICAL_REVIEW",
    "S8_CAPTURE",
    "S9_CLOSE",
    "S10_MERGE",
)
DONE_STAGE_STATUSES = ("completed", "bypassed")
NEVER_BYPASSED = ("S8_CAPTURE", "S9_CLOSE", "S10_MERGE")
# The stages that must name the commit of their work (pipe.md, Commit Checkpoint Stages)
CHECKPOINTS = ("S1_KICKOFF", "S3_EXECUTE", "S6_TEST_QUALITY_VERIFY", "S9_CLOSE")

# US-400 D2: the audit re-runs a stage's checks on records started from this date.
# Measured 2026-12-28: no record started since fails one; older ones do.
AUDIT_RECHECK_SINCE = "2026-11-01"
# Checks the audit cannot repeat: the story moves on, the branch is deleted, S5 judges
# the checked-out commit, and the S10 commits may not be in this clone (or were squashed).
POINT_IN_TIME_CHECKS = frozenset(
    {
        "branch_exists",
        "story_in_progress",
        "security_review",
        "reviewed_commits",
        "merge_approval",
        "test_run",
        "battery_commit",
    }
)

# Per-stage evidence verification (from Phase 4.9)
STAGE_EVIDENCE_RULES: dict[str, dict[str, Any]] = {
    "S0_SELECT": {
        "description": "Feature branch exists; YAML state file created; story status is In Progress",
        "checks": ["branch_exists", "yaml_exists", "story_in_progress"],
    },
    "S1_KICKOFF": {
        "description": "Kickoff artifact exists; story file changed since S0; challenge log entries",
        "checks": ["artifact_s1_exists", "story_changed", "evidence_non_empty"],
    },
    "S2_PLAN": {
        "description": "Plan artifact exists with alternatives and risk sections",
        "checks": ["artifact_s2_exists", "evidence_non_empty"],
    },
    "S3_EXECUTE": {
        "description": "Working tree or commits contain deliverables; AC self-review present",
        "checks": ["evidence_non_empty", "has_commits_since_s2"],
    },
    "S4_CODE_REVIEW": {
        "description": "Quality review command output with Overall Status PASS/FAIL",
        "checks": ["evidence_has_pass_fail"],
    },
    "S5_ARCH_SEC_COMP_REVIEW": {
        "description": "Architecture review with findings table, risk register, PASS/FAIL",
        "checks": ["evidence_has_pass_fail", "security_review"],
    },
    "S6_TEST_QUALITY_VERIFY": {
        "description": "Quality gates all pass; verified_claims non-empty",
        "checks": [
            "evidence_has_pass_fail",
            "quality_gates_pass",
            "test_run",
            "commit_holds_work",
        ],
    },
    "S7_CRITICAL_REVIEW": {
        "description": "DoD verification with definitive status for every criterion",
        "checks": ["evidence_has_pass_fail"],
    },
    "S8_CAPTURE": {
        "description": "Dev-journal on disk; memory-bank updated; readme-update executed",
        "checks": ["dev_journal_exists", "evidence_non_empty"],
    },
    # TD-173: S9 asserts the story is still In Progress, NOT Done. A story is Done
    # only when its pipeline is `completed`, which happens at or after the merge ,
    # so demanding Done here contradicted the `audit` rule that refuses Done while
    # the pipeline is active. With S10 pending, no status satisfied both. The
    # check-set now reads as the lifecycle: S0 In Progress -> S9 In Progress ->
    # S10 Done.
    #
    # READING AN OLD RECORD (S5 V4): 168 records carry `S9_CLOSE: completed` from
    # BEFORE this change. They were verified against the previous rule, which
    # asserted the story was `Done`; this one asserts `In Progress`. Their stored
    # evidence is untouched and nothing about them needs correcting , the per-stage
    # checks are point-in-time and the `audit` never invoked them , but the CLAIM
    # implied by "S9 completed" is not the same claim it was when those records were
    # written. Noted here rather than left to be inferred: silently applying today's
    # semantics to yesterday's evidence is its own kind of drift.
    "S9_CLOSE": {
        "description": "Story still In Progress (Done comes at merge); close docs committed",
        "checks": ["story_in_progress", "evidence_non_empty", "commit_holds_work"],
    },
    # TD-173: `story_status_done` moved here from S9 rather than deleted. S10 is
    # marked completed AFTER the merge, which is exactly when Done becomes true.
    # This overlaps `audit_all`'s completed=>Done rule deliberately , that one is
    # corpus-wide and post-hoc, this one reports at the moment the mistake is made.
    # Recorded as redundancy, not claimed as independent coverage.
    "S10_MERGE": {
        # US-399: the description lists what the checks do, no more.
        "description": "Evidence present; story Done; reviewed commits in the merged head; merge approval, PR URL and tested commit recorded (form, not proof)",
        "checks": [
            "evidence_non_empty",
            "story_status_done",
            "reviewed_commits",
            "merge_approval",
            "battery_commit",
        ],
    },
    # Legacy stage names (pre-S9/S10 split)
    "S5_ARCH_SEC_COMP": {
        "description": "Architecture review (legacy truncated name)",
        "checks": ["evidence_has_pass_fail"],
    },
    "S6_TEST_QUALITY": {
        "description": "Quality verification (legacy truncated name)",
        "checks": ["evidence_has_pass_fail"],
    },
    # v1 legacy names
    "S1_INIT": {
        "description": "Initialisation (v1 legacy)",
        "checks": ["evidence_non_empty"],
    },
    "S2_DESIGN": {
        "description": "Design (v1 legacy)",
        "checks": ["evidence_non_empty"],
    },
    "S3_BUILD": {
        "description": "Build (v1 legacy)",
        "checks": ["evidence_non_empty"],
    },
    "S4_REVIEW_QUALITY": {
        "description": "Quality review (v1 legacy)",
        "checks": ["evidence_has_pass_fail"],
    },
    "S5_REVIEW_SECURITY": {
        "description": "Security review (v1 legacy)",
        "checks": ["evidence_has_pass_fail"],
    },
    "S6_REVIEW_CONSISTENCY": {
        "description": "Consistency review (v1 legacy)",
        "checks": ["evidence_has_pass_fail"],
    },
    "S7_REVIEW_DOCS": {
        "description": "Docs review (v1 legacy)",
        "checks": ["evidence_has_pass_fail"],
    },
    "S8_CLOSE": {
        "description": "Close (v1 legacy)",
        "checks": ["evidence_non_empty"],
    },
    "S9_MERGE": {
        "description": "Merge (v1 legacy)",
        "checks": ["evidence_non_empty"],
    },
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# Legacy S5 names run no security review; refused where the current one exists.
LEGACY_S5 = ("S5_ARCH_SEC_COMP", "S5_REVIEW_SECURITY")


def _yaml_loader():
    """PyYAML's safe loader in C, much faster, where PyYAML was built with it."""
    import yaml

    return getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _yaml_safe_load(path: Path) -> dict | None:
    """Load YAML; main() has already exited 2 if PyYAML is missing (TD-226)."""
    import yaml

    return yaml.load(path.read_text(encoding="utf-8"), Loader=_yaml_loader())


def _find_yaml(root: Path, story_id: str) -> Path | None:
    """Locate the pipeline YAML for a given story ID."""
    candidates = list((root / PIPELINE_DIR).glob(f"{story_id}.yaml"))
    return candidates[0] if candidates else None


def _find_story(root: Path, story_id: str) -> Path | None:
    """Locate the story markdown file."""
    candidates = sorted((root / STORY_DIR).glob(f"{story_id}-*.md"))
    if len(candidates) > 1:  # whichever came first would decide the verdict
        names = ", ".join(c.name for c in candidates)
        raise ValueError(f"more than one story card for {story_id}: {names}")
    return candidates[0] if candidates else None


def _parse_story_frontmatter(path: Path) -> dict[str, Any]:
    """Extract YAML frontmatter from a markdown file."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return {}
    # The closer is a whole `---` line: not a `---` inside a value, not `----` (TD-226 S7).
    close = re.search(r"\n---[ \t]*\r?(\n|$)", text[3:])
    if close is None:
        raise ValueError(f"{path}: story frontmatter is not closed by a --- line")
    fm_text = text[3 : 3 + close.start()].strip()
    import yaml

    # Read as {} it was judged ("Story status is ''"); unreadable is "could not
    # check": the __main__ guard turns this (and the unclosed case) into exit 2.
    try:
        data = yaml.safe_load(fm_text)
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: story frontmatter does not parse: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: story frontmatter is not a mapping")
    return data


def _git_branch_exists(branch: str, root: Path) -> bool:
    """Whether the exact branch exists: `git branch --list` read an option or a pattern."""
    ref = f"refs/heads/{branch}"
    return _git_out(root, "show-ref", "--verify", "--quiet", ref)[0] == 0


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


NOT_CHECKED = "not_checked"


@dataclass
class CheckResult:
    """Single check result."""

    name: str
    passed: bool | None  # None: the check did not run (US-400 AC9)
    message: str
    severity: str = "error"  # error | warning | info

    @property
    def state(self) -> str:
        return {True: "pass", False: "fail"}.get(self.passed, NOT_CHECKED)


@dataclass
class ValidationResult:
    """Aggregated validation result."""

    story_id: str
    action: str
    stage: str | None = None
    passed: bool = True
    checks: list[CheckResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def not_checked(self) -> list[str]:
        return [f"{c.name}: {c.message}" for c in self.checks if c.passed is None]

    def add(
        self, name: str, passed: bool | None, message: str, severity: str = "error"
    ):
        self.checks.append(CheckResult(name, passed, message, severity))
        if passed is None:
            self.warnings.append(f"{name}: {message}")
        elif not passed:
            self.passed = False  # whatever the severity, so the reason is an error
            self.errors.append(f"{name}: {message}")

    def to_json(self) -> dict:
        return {
            "story_id": self.story_id,
            "action": self.action,
            "stage": self.stage,
            "passed": self.passed,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "errors": self.errors,
            "warnings": self.warnings,
            "not_checked": self.not_checked,
            "checks": [
                {
                    "name": c.name,
                    "state": c.state,
                    "passed": c.passed,
                    "message": c.message,
                    "severity": c.severity,
                }
                for c in self.checks
            ],
            "details": self.details,
        }


# ---------------------------------------------------------------------------
# Core validation actions
# ---------------------------------------------------------------------------


def _missing_yaml(root: Path, story_id: str) -> str:
    """Name the root searched: run from kit source, it falls back to `kits/` (US-395)."""
    return (
        f"Pipeline YAML not found: {PIPELINE_DIR}/{story_id}.yaml under {root}"
        " (pass --root <project root>)"
    )


def verify_stage(root: Path, story_id: str, stage: str) -> ValidationResult:
    """Verify evidence for a specific stage of a story."""
    result = ValidationResult(story_id=story_id, action="verify", stage=stage)

    yaml_path = _find_yaml(root, story_id)
    if not yaml_path:
        result.add("yaml_exists", False, _missing_yaml(root, story_id))
        return result
    result.add("yaml_exists", True, str(yaml_path))

    data = _yaml_safe_load(yaml_path)
    if not data:
        result.add(
            "yaml_parseable", False, "Could not parse pipeline YAML (install pyyaml?)"
        )
        return result
    result.add("yaml_parseable", True, "OK")
    return verify_record(root, story_id, stage, data, result)


def verify_record(
    root: Path,
    story_id: str,
    stage: str,
    data: dict,
    result: ValidationResult,
    lasting_only: bool = False,
) -> ValidationResult:
    """Check one stage of a record in memory: `complete` judges the record it is about
    to write, `audit` re-runs the lasting checks only (US-400)."""
    # Check stage exists
    stages = data.get("stages", {})
    if stage not in stages:
        result.add(
            "stage_exists",
            False,
            f"Stage {stage} not found in YAML. Available: {sorted(stages.keys())}",
        )
        return result
    result.add("stage_exists", True, f"Found {stage}")
    if stage in LEGACY_S5 and "S5_ARCH_SEC_COMP_REVIEW" in stages:
        result.add(
            "stage_exists",
            False,
            f"{stage} is a legacy name: this record has S5_ARCH_SEC_COMP_REVIEW,"
            " verify that (the legacy name skips the security review)",
        )
        return result

    stage_data = stages[stage]
    stage_status = stage_data.get("status", "")

    # Status enum check
    if stage_status not in STAGE_LEVEL_STATUSES:
        result.add(
            "stage_status_enum", False, f"Invalid stage status: {stage_status!r}"
        )
    else:
        result.add("stage_status_enum", True, f"Status: {stage_status}")

    # Required fields check (only for completed stages)
    if stage_status == "completed":
        for field_name in COMPLETED_STAGE_REQUIRED_FIELDS:
            if field_name not in stage_data:
                result.add(
                    f"has_{field_name}", False, f"Missing required field: {field_name}"
                )
            else:
                result.add(f"has_{field_name}", True, f"OK: {field_name}")

    # Evidence checks
    if _kept_evidence_moved(data, stage, stage_data):
        text = "the evidence kept at the reopening changed: append below it"
        result.add("evidence_appended", False, text)
    attempt = _this_attempt(data, stage, stage_data)
    evidence = attempt.get("evidence", [])
    if not evidence:
        result.add(
            "evidence_non_empty",
            False,
            "No evidence recorded for this stage",
            "warning",
        )
    else:
        result.add("evidence_non_empty", True, f"{len(evidence)} evidence items")

    # Stage-specific checks
    rules = STAGE_EVIDENCE_RULES.get(stage)
    if rules is None:
        _not_checked(result, f"no checks are defined for {stage}", "stage_checks")
        rules = {"checks": []}
    for check_name in rules["checks"]:
        if lasting_only and check_name in POINT_IN_TIME_CHECKS:
            _not_checked(result, "true only at the time of the stage", check_name)
            continue
        # security_review compares the whole list with the commit, then slices it itself
        given = stage_data if check_name == "security_review" else attempt
        _run_stage_check(root, story_id, stage, data, given, check_name, result)

    # Cross-reference , BOTH arms, matching `audit_all` exactly.
    #
    # TD-173 S4 T1: this block used to carry only the `completed` arm, so a story
    # marked Done while its pipeline was still `active` PASSED verify and FAILED
    # audit , the same one-condition-two-verdicts defect this story exists to end,
    # relocated rather than removed. Completing the pair here fixes it for EVERY
    # stage rather than patching the one where it happened to surface, so no future
    # stage can disagree with the audit on story-status alignment.
    top_level = data.get("status", "")
    if top_level in PIPELINE_TOP_LEVEL_STATUSES:
        story_path = _find_story(root, story_id)
        if not story_path:
            _not_checked(result, "story file not found", "crossref_story_status")
        else:
            fm = _parse_story_frontmatter(story_path)
            fm_status = fm.get("status", "")
            if top_level == "completed" and fm_status != "Done":
                result.add(
                    "crossref_story_done",
                    False,
                    f"Pipeline completed but story frontmatter is {fm_status!r} (expected 'Done')",
                )
            elif top_level != "completed" and fm_status == "Done":
                result.add(
                    "crossref_active_vs_done",
                    False,
                    f"Pipeline {top_level} but story is already Done",
                )
            else:
                result.add(
                    "crossref_story_status", True, "Pipeline and story status agree"
                )

    result.details["stage_status"] = stage_status
    result.details["top_level_status"] = top_level
    result.details["evidence_count"] = len(evidence)

    return result


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _last_reset(data: dict, stage: str) -> dict | None:
    """What the latest reopen record keeps of a stage; None if it was never reopened."""
    for record in reversed(data.get("reopens") or []):
        for old in _mapping(record).get("reset") or []:
            if _mapping(old).get("stage") == stage:
                return old
    return None


def _kept_evidence(data: dict, stage: str) -> int | None:
    """How many evidence items a stage held when it was last reopened; None if never."""
    old = _last_reset(data, stage)
    return None if old is None else int(old.get("evidence_items") or 0)


def _kept_evidence_moved(data: dict, stage: str, stage_data: dict) -> bool:
    """Whether the first items are no longer the ones the reopen record kept: a new
    item put above them would leave an old one to be read as new."""
    old = _last_reset(data, stage)
    kept = _kept_evidence(data, stage)
    if not kept:
        return False
    items = (stage_data.get("evidence") or [])[:kept]
    digest = _load_beside("pipeline_stamp.py").evidence_digest(items)
    return digest != old.get("evidence_digest")


def _this_attempt(data: dict, stage: str, stage_data: dict) -> dict:
    """The stage with only the evidence added since it was last reopened: a check must
    not pass on what an earlier attempt proved."""
    kept = _kept_evidence(data, stage)
    if not kept:
        return stage_data
    return {**stage_data, "evidence": (stage_data.get("evidence") or [])[kept:]}


def _per_stage(stages: dict, key: str) -> dict:
    """Each stage's `key` value, for the stages that record one."""
    return {
        k: v[key]
        for k, v in _mapping(stages).items()
        if isinstance(v, dict) and v.get(key)
    }


def _statuses(section: object) -> dict:
    """Each entry's `status`, nothing else."""
    return {
        k: v.get("status") for k, v in _mapping(section).items() if isinstance(v, dict)
    }


def _status_fields(data: dict, stages: dict) -> dict:
    """The pipeline state a fresh S7 reviewer may read (US-395): statuses, the change
    surface, each stage's commit, reviewed commit and reviewers, never evidence or
    reasons (the author's own account of the work)."""

    readiness = _mapping(data.get("pr_readiness"))
    reviewers = _per_stage(stages, "reviewers")
    return {
        "change_surface": {
            k: v
            for k, v in _mapping(data.get("change_surface")).items()
            if isinstance(v, bool)
        },
        "quality_gates": _statuses(data.get("quality_gates")),
        "closure_checks": _statuses(data.get("closure_checks")),
        "pr_readiness": {
            k: readiness[k] for k in ("status", "ready_for_pr") if k in readiness
        },
        "stage_commits": {k: str(v) for k, v in _per_stage(stages, "commit").items()},
        "stage_reviewed_commits": {
            k: str(v) for k, v in _per_stage(stages, "reviewed_commit").items()
        },
        "stage_reviewers": {
            k: [str(r) for r in v] for k, v in reviewers.items() if isinstance(v, list)
        },
    }


def show_status(root: Path, story_id: str) -> ValidationResult:
    """Show pipeline status with consistency checks."""
    result = ValidationResult(story_id=story_id, action="status")

    yaml_path = _find_yaml(root, story_id)
    if not yaml_path:
        result.add("yaml_exists", False, _missing_yaml(root, story_id))
        return result
    result.add("yaml_exists", True, str(yaml_path))

    data = _yaml_safe_load(yaml_path)
    if not data:
        result.add("yaml_parseable", False, "Could not parse pipeline YAML")
        return result

    # Top-level status
    top_status = data.get("status", "")
    if top_status in PIPELINE_TOP_LEVEL_STATUSES:
        result.add("top_level_status", True, f"Pipeline status: {top_status}")
    else:
        result.add(
            "top_level_status", False, f"Invalid top-level status: {top_status!r}"
        )

    # Current stage
    current = data.get("current_stage", "unknown")
    result.details["current_stage"] = current

    # Stage summary
    stages = data.get("stages", {})
    stage_summary: dict[str, str] = {}
    for k, v in stages.items():
        s = v.get("status", "missing") if isinstance(v, dict) else "malformed"
        stage_summary[k] = s
        if s not in STAGE_LEVEL_STATUSES and s not in ("missing", "malformed"):
            result.add(f"stage_enum_{k}", False, f"Invalid stage status: {k}={s!r}")

    result.details["stages"] = stage_summary
    result.details["schema_version"] = data.get("schema_version", "unknown")
    result.details["story_path"] = data.get("story_path", "missing")
    result.details["feature_branch"] = data.get("feature_branch", "missing")
    result.details.update(_status_fields(data, stages))

    # Cross-reference with story frontmatter
    story_path = _find_story(root, story_id)
    if story_path:
        fm = _parse_story_frontmatter(story_path)
        fm_status = fm.get("status", "")
        result.details["story_frontmatter_status"] = fm_status

        if fm_status in STORY_FRONTMATTER_STATUSES:
            result.add("story_status_enum", True, f"Story frontmatter: {fm_status}")
        else:
            result.add(
                "story_status_enum", False, f"Invalid story status: {fm_status!r}"
            )

        # Cross-reference consistency
        if top_status == "completed" and fm_status != "Done":
            result.add(
                "crossref_completed_vs_done",
                False,
                f"Pipeline completed but story is {fm_status!r}, expected 'Done'",
            )
        elif top_status != "completed" and fm_status == "Done":
            # TD-173: an ERROR here, matching `audit_all`. This condition used to be
            # a "warning" on this path and a hard error on the audit path , one rule
            # with two verdicts depending which entry point the caller came through,
            # which is how a gate quietly becomes advice.
            result.add(
                "crossref_active_vs_done",
                False,
                f"Pipeline {top_status} but story is already Done",
            )
        else:
            result.add(
                "crossref_consistency", True, "Pipeline and story status are consistent"
            )
    else:
        result.add(
            "story_file_exists",
            False,
            f"Story file not found for {story_id}",
            "warning",
        )

    return result


def _done_stages(data: dict) -> list[str]:
    """The completed or bypassed stages, in pipeline order."""
    stages = _mapping(data.get("stages"))
    return [
        k
        for k in STAGE_ORDER
        if _mapping(stages.get(k)).get("status") in DONE_STAGE_STATUSES
    ]


def _order_problems(story_id: str, data: dict) -> list[str]:
    """`current_stage` follows the furthest done stage (TD-197, US-400 AC4)."""
    if data.get("status") == "abandoned" or not data.get("stages"):
        return []
    done = _done_stages(data)
    furthest = done[-1] if done else "none"
    after = STAGE_ORDER.index(done[-1]) + 1 if done else 0
    expected = STAGE_ORDER[min(after, len(STAGE_ORDER) - 1)]
    if data.get("status") == "completed":
        expected = STAGE_ORDER[-1]
    current = data.get("current_stage")
    if current == expected:
        return []
    return [
        f"{story_id}: current_stage is {current!r}, expected {expected!r}"
        f" (furthest done stage: {furthest})"
    ]


def _started(data: dict) -> str:
    """The day a record started, else the day its S0 completed, else ""."""
    s0 = _mapping(_mapping(data.get("stages")).get("S0_SELECT"))
    for value in (data.get("initiated_at"), s0.get("completed_at")):
        if _DATE.match(str(value or "")):
            return str(value)[:10]
    return ""


def _recheck(root: Path, story_id: str, data: dict) -> tuple[int, Counter, list[str]]:
    """Re-run the lasting checks of each done stage (US-400 AC4): whether the record
    was re-checked, what was not checked, and the problems. An undated record is
    re-checked, and so is one the verbs wrote whatever date it states: a date is no
    way round."""
    started = "" if data.get("state_writer") else _started(data)
    if started and started < AUDIT_RECHECK_SINCE:
        before = f"stage checks (record started before {AUDIT_RECHECK_SINCE})"
        return 0, Counter({before: 1}), []
    if not data.get("stages"):
        return 1, Counter(), [f"{story_id}: the record has no stages"]
    done = _done_stages(data)
    problems = []
    if data.get("status") == "completed":
        wanted = STAGE_ORDER
    else:
        wanted = STAGE_ORDER[: STAGE_ORDER.index(done[-1])] if done else ()
    if data.get("status") != "abandoned":
        problems += [
            f"{k} is not completed or bypassed" for k in wanted if k not in done
        ]
    unchecked: Counter[str] = Counter()
    stages = _mapping(data.get("stages"))
    for stage in done:
        if stages[stage]["status"] == "bypassed":
            if stage in NEVER_BYPASSED:
                problems.append(f"{stage} is bypassed: S8 to S10 never are")
            continue
        result = ValidationResult(story_id=story_id, action="audit", stage=stage)
        verify_record(root, story_id, stage, data, result, lasting_only=True)
        unchecked.update(f"{stage} {c.name}" for c in result.checks if c.passed is None)
        problems += [
            f"{stage} {c.name}: {c.message}"
            for c in result.checks
            if c.passed is False and not c.name.startswith("crossref_")
        ]
    return 1, unchecked, problems


def _load_beside(filename: str):
    """A module beside this script, loaded by path: no folder joins the import path."""
    path = Path(__file__).resolve().with_name(filename)
    name = f"copper_{path.stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # @dataclass resolves its module by name
    # The source itself, never a cached .pyc: the plugin hashes the source only.
    exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)  # noqa: S102
    return module


def _repeated_key(path: Path) -> str:
    """The first key a record gives twice, or "": YAML keeps the last without a word."""
    import yaml

    edits = _load_beside("pipeline_record_edit.py")
    text = path.read_text(encoding="utf-8")
    try:
        edits.refuse_duplicates(yaml.compose(text, Loader=_yaml_loader()))
    except edits.Refused as refusal:
        return str(refusal)
    return ""


def _stamp_problems(story_id: str, data: dict) -> list[str]:
    """Stage fields changed without the verbs (US-400 AC5)."""
    stamps = _load_beside("pipeline_stamp.py")
    found = stamps.problems(story_id, data, _done_stages(data))
    return [f"{story_id}: {problem}" for problem in found]


def _status_problems(root: Path, story_id: str, data: dict) -> list[str]:
    """Statuses outside the vocabularies, or at odds with the story card's."""
    errors = []
    top = data.get("status", "")
    if top not in PIPELINE_TOP_LEVEL_STATUSES:
        errors.append(f"Invalid top-level status: {top!r}")
    for stage, fields in (data.get("stages") or {}).items():
        status = _mapping(fields).get("status", "")
        if status and status not in STAGE_LEVEL_STATUSES:
            errors.append(f"Invalid stage status: {stage}={status!r}")

    story_path = _find_story(root, story_id)
    if not story_path:
        return [*errors, "Story file not found"]
    card = _parse_story_frontmatter(story_path).get("status", "")
    if card not in STORY_FRONTMATTER_STATUSES:
        errors.append(f"Invalid story frontmatter status: {card!r}")
    elif top == "completed" and card != "Done":
        errors.append(f"Pipeline completed but story is {card!r}")
    elif top != "completed" and card == "Done":
        errors.append(f"Pipeline {top} but story is already Done")
    return errors


def _read_record(path: Path) -> tuple[dict, str]:
    """The record, or why it is not one: a broken record is a failure, not a crash."""
    import yaml

    try:
        data = _yaml_safe_load(path)
    except (yaml.YAMLError, UnicodeDecodeError) as error:
        return {}, f"Could not parse YAML: {' '.join(str(error).split())}"[:300]
    if not data:
        return {}, "Could not parse YAML"
    if not isinstance(data, dict):
        return {}, "The record is not a mapping"
    if not isinstance(data.get("stages") or {}, dict):
        return data, "stages is not a mapping"  # a legacy one is skipped
    return data, ""


def _audit_record(root: Path, path: Path, data: dict) -> tuple[int, Counter, list[str]]:
    """Whether a record was re-checked, what was not checked, and its problems."""
    story_id = path.stem
    errors = _status_problems(root, story_id, data) + _order_problems(story_id, data)
    rechecked, unchecked, problems = _recheck(root, story_id, data)
    errors += problems + _stamp_problems(story_id, data)
    repeated = _repeated_key(path)
    if repeated and rechecked:
        errors.append(f"{story_id}: {repeated}")
    elif repeated:
        unchecked["key given twice, last value read (older record)"] += 1
    if "state_writer" not in data:
        unchecked["write stamp (record begun without the verbs)"] += 1
    return rechecked, unchecked, errors


def audit_all(root: Path) -> dict[str, Any]:
    """Full consistency audit across all pipeline YAMLs."""
    pipeline_dir = root / PIPELINE_DIR
    if not pipeline_dir.exists():
        errors = [f"Pipeline directory not found: {PIPELINE_DIR}"]
        return {"passed": False, "failed_count": 0, "errors": errors}

    # TD-171 D5: glob EVERY record. The previous "US-*.yaml" glob left 35 of 187
    # records (BUG-/SEC-/SP-/TD- prefixes) permanently unaudited, and 4 stale
    # records hid there. A gate that reports "total" over a subset overstates
    # what it verified.
    yaml_files = sorted(pipeline_dir.glob("*.yaml"))
    if not yaml_files:
        errors = ["No pipeline YAML files found"]
        return {"passed": False, "failed_count": 0, "errors": errors}

    legacy_skipped = 0
    recheck_count = 0
    not_checked: Counter[str] = Counter()
    could_not_check: list[str] = []
    results: list[dict] = []

    for yf in yaml_files:
        row: dict[str, Any] = {"story_id": yf.stem, "passed": None, "errors": []}
        results.append(row)
        try:
            data, problem = _read_record(yf)
            # TD-171 AC1: legacy quarantine , distinct outcome, never a pass or fail.
            # str() coercion: a hand-tagged '1' (string) means the same as 1 (int),
            # and '1' never legitimately means schema v2 , so coercing cannot
            # smuggle a current record past the audit.
            version = str(data.get("schema_version", "")).strip()
            if version == str(LEGACY_SCHEMA_VERSION):
                legacy_skipped += 1
                row["legacy_skipped"] = True
                continue
            if problem:
                row["errors"] = [problem]
            else:
                rechecked, unchecked, row["errors"] = _audit_record(root, yf, data)
                recheck_count += rechecked
                not_checked.update(unchecked)
            row["passed"] = not row["errors"]
        except Exception as error:  # one record must not hide the others
            could_not_check.append(f"{yf.stem}: {error!r}"[:300])
            row["errors"] = [f"could not check: {error!r}"[:300]]

    failed = sum(row["passed"] is False for row in results)
    checked = len(results) - legacy_skipped - len(could_not_check)
    if not checked and not could_not_check:  # nothing judged is no pass
        could_not_check.append(f"{PIPELINE_DIR}: every record is legacy")
    return {
        "passed": failed == 0 and not could_not_check,
        "read_from": PIPELINE_DIR,
        "total": len(results),
        "checked": checked,
        "legacy_skipped": legacy_skipped,
        "passed_count": sum(row["passed"] is True for row in results),
        "failed_count": failed,
        "could_not_check": could_not_check,
        "rechecked": recheck_count,
        "recheck_since": AUDIT_RECHECK_SINCE,
        "not_checked": dict(sorted(not_checked.items())),
        "results": results,
    }


# ---------------------------------------------------------------------------
# Stage-specific check implementations
# ---------------------------------------------------------------------------


def _run_stage_check(
    root: Path,
    story_id: str,
    stage: str,
    yaml_data: dict,
    stage_data: dict,
    check_name: str,
    result: ValidationResult,
):
    """Dispatch to a specific check implementation."""
    check_fn = _CHECK_DISPATCH.get(check_name)
    if check_fn:
        check_fn(root, story_id, stage, yaml_data, stage_data, result)
    else:
        result.add(check_name, False, f"{stage} names a check with no implementation")


def _check_branch_exists(root, story_id, stage, yaml_data, stage_data, result):
    # TD-171 D6: `feature_branch` is canonical; `branch` is tolerated because the
    # cu-pipe Phase 3 template documented it for months and records conforming to
    # the documented template must not fail verification.
    branch = yaml_data.get("feature_branch", "") or yaml_data.get("branch", "")
    if not branch:
        result.add("branch_exists", False, "No feature_branch recorded in YAML")
        return
    if _git_branch_exists(branch, root):
        result.add("branch_exists", True, f"Branch {branch} exists")
    else:
        result.add("branch_exists", False, f"Branch {branch} not found", "warning")


def _check_yaml_exists(root, story_id, stage, yaml_data, stage_data, result):
    result.add("yaml_exists", True, "YAML loaded successfully")


def _check_story_in_progress(root, story_id, stage, yaml_data, stage_data, result):
    story_path = _find_story(root, story_id)
    if not story_path:
        result.add("story_in_progress", False, "Story file not found")
        return
    fm = _parse_story_frontmatter(story_path)
    status = fm.get("status", "")
    if status == "In Progress":
        result.add("story_in_progress", True, "Story status is In Progress")
    else:
        result.add(
            "story_in_progress",
            False,
            f"Story status is {status!r}, expected 'In Progress'",
        )


def _check_artifact_s1_exists(root, story_id, stage, yaml_data, stage_data, result):
    artifacts_dir = root / ARTIFACTS_DIR
    candidates = (
        list(artifacts_dir.glob(f"{story_id}-s1-kickoff*"))
        if artifacts_dir.exists()
        else []
    )
    if candidates:
        result.add("artifact_s1_exists", True, str(candidates[0].relative_to(root)))
    else:
        result.add(
            "artifact_s1_exists",
            False,
            f"No S1 kickoff artifact found in {ARTIFACTS_DIR}/",
        )


def _check_artifact_s2_exists(root, story_id, stage, yaml_data, stage_data, result):
    artifacts_dir = root / ARTIFACTS_DIR
    candidates = (
        list(artifacts_dir.glob(f"{story_id}-s2-plan*"))
        if artifacts_dir.exists()
        else []
    )
    if candidates:
        result.add("artifact_s2_exists", True, str(candidates[0].relative_to(root)))
    else:
        result.add(
            "artifact_s2_exists",
            False,
            f"No S2 plan artifact found in {ARTIFACTS_DIR}/",
        )


_COMMIT = re.compile(r"[0-9a-f]{7,40}\b")


def _stage_commit(root: Path, stage_data: object) -> str:
    """The full SHA of the commit a stage records, or "" (none, or not found here)."""
    named = _COMMIT.match(str(_mapping(stage_data).get("commit") or ""))
    if not named:
        return ""
    ref = f"{named[0]}^{{commit}}"
    code, out = _git_out(root, "rev-parse", "-q", "--verify", ref)
    return out.strip() if code == 0 else ""


def _earlier_commit(root: Path, data: dict, stage: str, commit: str) -> str:
    """The nearest earlier stage's commit that is not `commit`: S2 is no commit
    checkpoint, so its record often names the S3 commit."""
    stages = _mapping(data.get("stages"))
    for earlier in reversed(STAGE_ORDER[: STAGE_ORDER.index(stage)]):
        found = _stage_commit(root, stages.get(earlier))
        if found and found != commit:
            return found
    return ""


def _work_left_out(root: Path, data: dict, stage: str, commit: str) -> tuple[str, str]:
    """(problem, unknown): the earlier checkpoint whose commit is not in the history of
    `commit`, and the completed one whose commit is not found here, so not compared. The
    commit of another stage is optional and need not be work (TD-206's S5 is not)."""
    stages = _mapping(data.get("stages"))
    unknown = ""
    for earlier in CHECKPOINTS[: CHECKPOINTS.index(stage)]:
        fields = _mapping(stages.get(earlier))
        found = _stage_commit(root, fields)
        if not found and fields.get("status") == "completed":
            text = f"{earlier} records no commit found here: after a rebase, reopen it"
            unknown = unknown or text  # the earliest is the one to reopen
        elif found and _git_out(root, "merge-base", "--is-ancestor", found, commit)[0]:
            text = f"{commit[:12]} does not hold the {earlier} commit {found[:12]}"
            return text, ""
    return "", unknown


def _no_commit(result: ValidationResult, stage: str, name: str) -> None:
    text = f"{stage} records no commit found here (`complete` needs --commit <sha>)"
    _not_checked(result, text, name)


def _check_commit_holds_work(root, story_id, stage, yaml_data, stage_data, result):
    """S6, S9: the commit holds the work of the stages before it. An equal commit is
    allowed: a stage may change no file."""
    commit = _stage_commit(root, stage_data)
    if not commit:
        _no_commit(result, stage, "commit_holds_work")
        return
    problem, unknown = _work_left_out(root, yaml_data, stage, commit)
    if unknown:
        _not_checked(result, unknown, "commit_holds_work")
        return
    if problem and not yaml_data.get("state_writer"):
        # by hand, S6 could be run again after S9 (TD-206); `complete` refuses this too
        text = f"{problem} (record begun without the verbs)"
        _not_checked(result, text, "commit_holds_work")
        return
    text = problem or f"{commit[:12]} holds the commits of the stages before it"
    result.add("commit_holds_work", not problem, text)


def story_digest(text: str) -> str:
    """A story's content without its white space, which a commit hook may change."""
    return "sha256:" + hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def _cards_in(root: Path, story_id: str, commit: str) -> list[str] | None:
    """The paths of the story's cards in `commit`; None when git cannot say."""
    folder = f"{STORY_DIR}/"
    code, out = _git_out(root, "ls-tree", "-z", "--name-only", commit, "--", folder)
    if code:
        return None
    start = f"{folder}{story_id}-"
    return [p for p in out.split("\0") if p.startswith(start) and p.endswith(".md")]


def _changed_since_s0(root: Path, yaml_data: dict, commit: str, card: str):
    """Whether the card in `commit` differs from the one S0 recorded; None when S0
    recorded none."""
    s0 = _mapping(_mapping(yaml_data.get("stages")).get("S0_SELECT"))
    if not s0.get("story_digest"):
        return None
    code, text = _git_out(root, "show", f"{commit}:./{card}")
    return None if code else story_digest(text) != s0["story_digest"]


def _check_story_changed(root, story_id, stage, yaml_data, stage_data, result):
    """S1: the story file changed in the S1 commit range (US-400 AC3)."""
    commit = _stage_commit(root, stage_data)
    if not commit:
        _no_commit(result, stage, "story_changed")
        return
    cards = _cards_in(root, story_id, commit)
    if cards is None:
        _not_checked(result, f"git cannot list {commit[:12]}", "story_changed")
        return
    if len(cards) != 1:  # a deleted card is not a refined one; of two, which?
        text = f"{commit[:12]} holds {len(cards)} story cards, expected 1"
        result.add("story_changed", False, text)
        return
    changed = _changed_since_s0(root, yaml_data, commit, cards[0])
    if changed is not None:  # S0 edits the story too, often in the S1 commit
        message = "changed" if changed else "did not change"
        text = f"story file {message} between S0 and {commit[:12]}"
        result.add("story_changed", changed, text)
        return
    base = _earlier_commit(root, yaml_data, stage, commit) or f"{commit}^"
    pathspec = f":(glob){STORY_DIR}/{story_id}-*.md"
    code, out = _git_out(root, "diff", "--name-only", base, commit, "--", pathspec)
    if code:
        _not_checked(result, f"git cannot compare {base[:12]}", "story_changed")
        return
    span = f"{base[:12]}..{commit[:12]}"
    message = "changed" if out.strip() else "did not change"
    result.add("story_changed", bool(out.strip()), f"story file {message} in {span}")


def _check_evidence_non_empty(root, story_id, stage, yaml_data, stage_data, result):
    evidence = stage_data.get("evidence", [])
    if evidence:
        result.add(
            "evidence_non_empty", True, f"{len(evidence)} evidence items recorded"
        )
    else:
        result.add("evidence_non_empty", False, "No evidence recorded", "warning")


# BUG-004 AC5 , RESOLVED BY MEASUREMENT AS "NOT FIXABLE AT THIS LAYER".
#
# The check below is a SUBSTRING match, and the story asked whether that is worth
# keeping. Two stricter designs were IMPLEMENTED and MEASURED against all 1,914
# completed stages. Both were worse than the permissive form:
#
#   1. WORD-BOUNDARY TOKENS , newly failed 5 stages, including US-121's genuine
#      "271/271 tests passing" (no standalone "pass" token). Stricter, not more
#      correct.
#   2. NON-VERIFICATION PHRASE LIST ("unverified", "did not verify", "could not
#      check") , reddened 15 stages, ALL FALSE POSITIVES: TD-172 describing "
#      signatures that did not verify" (the bug it FIXED), US-349 quoting its own
#      rule that '"could not check" must never share a code with checked-and-
#      clean', SP-105 recording capabilities "honestly declared (unverified), not
#      falsely claimed". Narrowing to first-person ("we/I skipped verifying") cut
#      it to 3 , STILL all false positives.
#
# The last of those three is why this stops here. SEC-004's S9 evidence reads
# "...and I never checked the result. Exactly the self-attestation this pipeline
# exists to prevent." That is a first-person admission of not checking, inside
# evidence that is otherwise exemplary , a RETROSPECTIVE account of a past
# mistake, not a claim about this stage. No lexical rule separates it from the
# target case ("we skipped verifying this stage"): the difference is SEMANTIC, in
# what the sentence refers to, and quote-detection separates only the two quoted
# instances, not this one.
#
# So the permissive form is KEPT DELIBERATELY. Making the check stricter would
# punish precisely the candid self-reporting the pipeline is built to encourage,
# and a fail-CLOSED evidence check would be a worse trade than the narrow
# fail-open it removes. The real fix is STRUCTURED status (a parsed field rather
# than prose), which is a schema change to the evidence contract , recorded here
# so the next reader inherits the measurement rather than repeating it.


def _check_evidence_has_pass_fail(root, story_id, stage, yaml_data, stage_data, result):
    """Evidence must carry a status indicator.

    BUG-004 AC5 asked whether this substring match is worth keeping. It is , and
    that verdict is MEASURED, not assumed: see the block comment above, which
    records the two stricter designs that were implemented, run against all 1,914
    completed stages, and found WORSE than this one. This check's residual
    weakness (evidence that says verification did not happen still contains a
    status word) is real but is not closable by matching prose; it needs a
    structured status field, which is an evidence-schema change.
    """
    evidence = stage_data.get("evidence", [])
    text = " ".join(str(e) for e in evidence).lower()

    if "pass" in text or "fail" in text or "skip" in text:
        result.add("evidence_has_pass_fail", True, "Evidence contains status indicator")
    else:
        result.add(
            "evidence_has_pass_fail",
            False,
            "Evidence does not contain PASS/FAIL/SKIP status",
            "warning",
        )


def _check_has_commits_since_s2(root, story_id, stage, yaml_data, stage_data, result):
    """S3: the branch's own commits between the S2 and S3 records (US-400 AC3). A merge
    of the default branch brings in others' work, which is no work of this story."""
    name = "has_commits_since_s2"
    commit = _stage_commit(root, stage_data)
    if not commit:
        _no_commit(result, stage, name)
        return
    s1 = _stage_commit(root, _mapping(yaml_data.get("stages")).get("S1_KICKOFF"))
    problem, unknown = _work_left_out(root, yaml_data, stage, commit)
    if commit == s1:  # only S2, which has no commit of its own, may share it
        problem = "S3 records the same commit as S1"
    if problem:
        result.add(name, False, problem)
        return
    base = _earlier_commit(root, yaml_data, stage, commit)
    if not base:
        if _earlier_commit(root, yaml_data, stage, ""):
            result.add(
                name, False, "S3 records the same commit as the stages before it"
            )
        else:
            _not_checked(result, "no earlier stage records a commit found here", name)
        return
    # S2 has no commit of its own: its plan, like the record, is no S3 work
    own = (
        f"{story_id}.yaml",
        f"artifacts/{story_id}-s1-*",
        f"artifacts/{story_id}-s2-*",
    )
    but_record = [":(top)", *(f":(exclude){PIPELINE_DIR}/{name}" for name in own)]
    span = f"{base}..{commit}"
    own_line = ("--first-parent", "--no-merges")
    code, out = _git_out(
        root, "rev-list", "--count", *own_line, span, "--", *but_record
    )
    if code:
        _not_checked(result, f"git cannot count from {base[:12]}", name)
        return
    count = int(out)
    if count and unknown:  # with no work at all, the failure below is certain
        _not_checked(result, unknown, name)
        return
    message = f"{count} commit(s) beyond the record and the plan in {base[:12]}..{commit[:12]}"
    result.add(name, count > 0, message)


def _check_quality_gates_pass(root, story_id, stage, yaml_data, stage_data, result):
    """S6 gate check , PASS only if every gate passed or did not apply.

    BUG-004: the previous implementation was FAIL-OPEN by vacuous truth. It read
    ``all(g.get("status") == "pass" for g in gates if isinstance(g, dict))`` over
    ``quality_gates``, which is a MAPPING , so ``for g in gates`` yielded KEYS
    (strings), every ``isinstance(g, dict)`` was False, the comprehension was
    empty, and ``all([])`` is True. The check reported "All 6 quality gates pass"
    while never reading a single status, and did so on records that recorded
    ``unit_tests: fail``.

    Statuses are classified into three CLASSES (see ``quality_gate_status`` in
    status-vocabulary.json), because a gate has three meaningful outcomes , not
    two. Anything unrecognised FAILS: fail-closed is the whole lesson of this
    defect, and without it the same vacuity returns via a new spelling.
    """
    gates = yaml_data.get("quality_gates")
    if gates is None or gates == {} or gates == []:
        _not_checked(result, "no quality_gates recorded", "quality_gates_pass")
        return

    # AC2/AC3: the mapping is the only supported shape (180/180 real records use
    # it). An unrecognised shape REFUSES rather than passing , an unreadable gate
    # record is an unverified gate, and silently passing it is this very defect.
    if not isinstance(gates, dict):
        result.add(
            "quality_gates_pass",
            False,
            f"quality_gates must be a mapping of name -> {{status}}, got "
            f"{type(gates).__name__}. Refusing rather than reporting green on a "
            f"shape this check cannot read.",
        )
        return

    vocab = _load_quality_gate_vocabulary()
    passing, not_applicable, failing, unknown = [], [], [], []
    for name, entry in gates.items():
        status = entry.get("status") if isinstance(entry, dict) else entry
        # S4 review finding: a non-string status must be classified as UNKNOWN
        # WITHOUT being used as a set key. An unhashable value (list/dict) raised
        # TypeError here and the caller got NO verdict at all , strictly worse
        # than the fail-open this story removes, since a crash is not a result.
        if not isinstance(status, str):
            unknown.append(f"{name}={status!r}")
            continue
        status_key = status.strip().lower()
        if status_key in vocab["pass"]:
            passing.append(name)
        elif status_key in vocab["not_applicable"]:
            not_applicable.append(name)
        elif status_key in vocab["fail"]:
            failing.append(f"{name}={status!r}")
        else:
            unknown.append(f"{name}={status!r}")

    if failing or unknown:
        parts = []
        if failing:
            parts.append(f"failing: {failing}")
        if unknown:
            parts.append(f"unrecognised status (fail-closed): {unknown}")
        result.add("quality_gates_pass", False, "; ".join(parts))
        return

    detail = f"{len(passing)} pass"
    if not_applicable:
        detail += f", {len(not_applicable)} not-applicable ({not_applicable})"
    result.add(
        "quality_gates_pass", True, f"All {len(gates)} quality gates OK , {detail}"
    )


def _journal_paths(root: Path, text: str) -> list[str]:
    """The dev-journal files a text names: all of it as one path, which may hold a
    space, else each path in the sentence."""

    def inside(name: str) -> bool:
        path = Path(name)
        within = path.is_relative_to(DEV_JOURNAL_DIR) and ".." not in path.parts
        return within and name.endswith(".md")

    whole = text.strip()
    words = [w.strip("`'\"()[]<>,;:").rstrip(".") for w in text.split()]
    named = [w for w in words if inside(w)]
    # isfile answers False, not an error, on a name the system cannot hold
    if inside(whole) and (not named or os.path.isfile(root / whole)):
        return [whole]
    return named


def _check_dev_journal_exists(root, story_id, stage, yaml_data, stage_data, result):
    """Every journal the closure check names is on disk. The evidence counts only when
    the closure check names none: it may cite an older one."""
    noted = _mapping(yaml_data.get("closure_checks")).get("dev_journal", "")
    if isinstance(noted, dict) and noted.get("reason"):
        status = str(noted.get("status") or "").strip()
        if status.lower() not in _load_quality_gate_vocabulary()["pass"]:
            text = (
                f"closure_checks.dev_journal has a reason, yet its status is {status!r}"
            )
            result.add("dev_journal_exists", False, text)
            return
    noted = str((noted.get("reason") if isinstance(noted, dict) else noted) or "")
    named = _journal_paths(root, noted)
    # A word that points at a journal, yet gave no path, must not go by in silence
    pointers = [w for w in noted.split() if "dev-journal/" in w]
    unread = len(pointers) > len(named) or (not named and ".md" in noted.lower())
    if not named and not unread:
        cited = (_journal_paths(root, str(e)) for e in stage_data.get("evidence") or [])
        named = next(filter(None, cited), [])[:1]
    missing = [p for p in named if not os.path.isfile(root / p)]
    if unread:
        message = (
            "closure_checks.dev_journal names a file this check cannot read: give the"
            f" plain path, {DEV_JOURNAL_DIR}/... .md"
        )
    elif missing:
        message = f"Dev-journal path recorded but file not on disk: {missing[0]}"
    elif named:
        message = f"Dev-journal found: {', '.join(named)}"
    else:
        message = f"No {DEV_JOURNAL_DIR}/... .md path in closure_checks.dev_journal or evidence"
    passed = bool(named) and not missing and not unread
    result.add("dev_journal_exists", passed, message)


def _check_story_status_done(root, story_id, stage, yaml_data, stage_data, result):
    story_path = _find_story(root, story_id)
    if not story_path:
        result.add("story_status_done", False, "Story file not found")
        return
    fm = _parse_story_frontmatter(story_path)
    status = fm.get("status", "")
    if status == "Done":
        result.add("story_status_done", True, "Story status is Done")
    else:
        result.add(
            "story_status_done", False, f"Story status is {status!r}, expected 'Done'"
        )


REVIEW_STAGES = ("S4_CODE_REVIEW", "S5_ARCH_SEC_COMP_REVIEW", "S7_CRITICAL_REVIEW")
_SHA = re.compile(r"[0-9a-f]{40}")


def _program(name: str, root: Path) -> str:
    """The program's absolute path, never one the project holds: Windows looks in the
    current folder first, and PATH may name a folder of the project."""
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


def _git_out(root: Path, *args: str) -> tuple[int, str]:
    proc = subprocess.run(
        [_program("git", root), "-C", str(root), *args],
        capture_output=True,
        encoding="utf-8",  # not the system's: stories are UTF-8 on every platform
        errors="replace",
        check=False,
    )
    return proc.returncode, proc.stdout


def _recorded_reviews(yaml_data: dict) -> dict:
    """The `reviewed_commit` of each completed review stage (None when absent)."""
    stages = _mapping(yaml_data.get("stages"))
    return {
        k: _mapping(stages.get(k)).get("reviewed_commit")
        for k in REVIEW_STAGES
        if _mapping(stages.get(k)).get("status") == "completed"
    }


def _all_reviews_bypassed(yaml_data: dict) -> bool:
    stages = _mapping(yaml_data.get("stages"))
    on_record = {_mapping(b).get("stage") for b in yaml_data.get("bypasses") or []}
    return all(
        _mapping(stages.get(k)).get("status") == "bypassed" and k in on_record
        for k in REVIEW_STAGES
    )


def _review_problems(root: Path, recorded: dict, head: str) -> list[str]:
    if head != "HEAD" and not _SHA.fullmatch(head):
        return [f"pr_head {head!r} is not a 40-character SHA"]
    problems = []
    for k, sha in recorded.items():
        if not sha:
            problems.append(f"{k} records no reviewed_commit")
            continue
        if not _SHA.fullmatch(str(sha)):
            problems.append(f"{k} reviewed_commit {sha!r} is not a 40-character SHA")
            continue
        code = _git_out(root, "merge-base", "--is-ancestor", str(sha), head)[0]
        if code == 1:
            problems.append(
                f"{k} reviewed_commit {str(sha)[:12]} is not an ancestor of {head}"
            )
        elif code:
            problems.append(
                f"{k} reviewed_commit {str(sha)[:12]} or {head} not found locally (fetch it)"
            )
    return problems


AFTER_REVIEW = "Changed after review:"


def _listed_after_review(stage_data: dict) -> set[str]:
    """The paths on the S10 evidence's `Changed after review:` line(s), whole."""
    listed: set[str] = set()
    for line in _mapping(stage_data).get("evidence") or []:
        text = str(line)
        if AFTER_REVIEW in text:
            tail = text.split(AFTER_REVIEW, 1)[1]
            # shortcut: a path containing a comma cannot be listed; none is tracked today.
            listed |= {p.strip() for p in tail.split(",") if p.strip()}
    return listed


def _unlisted_changes(
    root: Path, latest: str, head: str, stage_data: dict
) -> list[str]:
    """Problems with the S10 evidence's list of files changed after `latest`."""
    whole = ("--no-renames", "--ignore-submodules=none")  # a moved file is two paths
    code, out = _git_out(root, "diff", "--name-only", "-z", *whole, latest, head)
    if code:
        return [f"cannot diff {latest[:12]}..{head}"]
    missing = sorted(
        {f for f in out.split("\0") if f} - _listed_after_review(stage_data)
    )
    if not missing:
        return []
    return [f"S10 evidence '{AFTER_REVIEW}' does not list: " + ", ".join(missing)]


NOT_RECORDED = "not recorded:"


def _not_checked(
    result: ValidationResult, message: str, check: str = "reviewed_commits"
) -> None:
    """Rule 07 C5: unverified has its own state and is listed as a warning, never
    counted as passed. It does not fail a `verify`; `complete` refuses it (US-400)."""
    text = message if message.startswith("not checked") else f"not checked: {message}"
    result.add(check, None, text, "warning")


def _latest(root: Path, shas: list[str]) -> str:
    """The reviewed commit every other one is an ancestor of (a rework can make an
    earlier stage's review the newest); stage order when none is."""
    for sha in shas:
        if all(
            o == sha or not _git_out(root, "merge-base", "--is-ancestor", o, sha)[0]
            for o in shas
        ):
            return sha
    return shas[-1]


def _check_reviewed_commits(root, story_id, stage, yaml_data, stage_data, result):
    """US-395 (SP-130 rank 2): each review stage records the 40-character commit
    its fresh reviewer read. At S10 each is an ancestor of the merged head (the
    recorded `pr_head`, else HEAD), and the S10 evidence lists every file changed
    after the latest review. Provenance, not a binding: an unreviewed later commit
    still passes the ancestor test, which is why its files must be listed."""
    recorded = _recorded_reviews(yaml_data)
    if not recorded and _all_reviews_bypassed(yaml_data):
        message = "not applicable: S4, S5 and S7 were bypassed, each on record"
        result.add("reviewed_commits", True, message, "info")
        return
    if not any(recorded.values()):
        _not_checked(result, "no review stage records a reviewed_commit")
        return
    marked = [k for k, v in recorded.items() if str(v or "").startswith(NOT_RECORDED)]
    for k in marked:
        _not_checked(result, f"{k} {recorded.pop(k)}")
    head = str(_mapping(stage_data).get("pr_head") or "HEAD")
    problems = _review_problems(root, recorded, head)
    if not problems and recorded:
        latest = _latest(root, [str(v) for v in recorded.values()])
        problems = _unlisted_changes(root, latest, head, stage_data)
    if problems:
        result.add("reviewed_commits", False, "; ".join(problems))
    elif recorded:
        result.add(
            "reviewed_commits", True, f"reviewed commits are ancestors of {head}"
        )


# US-399: S10 records completed before this date predate the merge_approval record.
MERGE_APPROVAL_SINCE = "2026-11-13"
_PR_URL = re.compile(
    r"https://[^/\s]+/[^/\s]+/[^/\s]+/pull/\d+/?"  # GitHub, GitHub Enterprise
    r"|https://[^/\s]+/[^/\s]+(?:/[^/\s]+)+/-/merge_requests/\d+/?"  # GitLab
)


def _is_iso_time(value: object) -> bool:
    """An ISO 8601 date AND time; a date alone (or a YAML `date`) is not one."""
    if isinstance(value, datetime):  # YAML loads an unquoted timestamp as a datetime
        return True
    if not isinstance(value, str) or "T" not in value:
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


NAME_THE_BRANCH = (
    "`git remote set-head origin -a`, or without a remote"
    " `git symbolic-ref refs/remotes/origin/HEAD refs/heads/<branch>`"
)


def _default_branch(root: Path) -> str:
    """The branch a merge lands on: the full ref origin/HEAD names, else
    `refs/heads/main`. Not HEAD:
    on the PR branch every head is in HEAD's history (S4 F1)."""
    # Full ref names: a tag named `main` would shadow a bare `main` (TD-216 S5).
    code, out = _git_out(root, "symbolic-ref", "-q", "refs/remotes/origin/HEAD")
    return out.strip() if code == 0 and out.strip() else "refs/heads/main"


_DATE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]|$)"
)  # a date, then a time or nothing (S7)


def _s10_date(yaml_data: dict, stage_data: dict) -> str:
    """The date an S10 completed, or "" (then the check runs). A completed S10
    with no date of its own in a completed record (15 records predate the field)
    is dated by the record's completed_at, then its initiated_at. A value that is
    not a date counts as none, so it can never sort before the cutoff (S5 F1)."""
    dates = [stage_data.get("completed_at")]
    if (
        stage_data.get("status") == "completed"
        and yaml_data.get("status") == "completed"
    ):
        dates += [yaml_data.get("completed_at"), yaml_data.get("initiated_at")]
    first = next((str(d) for d in dates if str(d or "").strip()), "")
    return first[:10] if _DATE.match(first) else ""


def _taken_by_a_merge(root: Path, head: str, branch: str) -> bool:
    """Whether a merge commit on the branch's own line took `head` in. An older commit
    of the pull request is contained too, but is not what was merged.
    shortcut: the head of another merged branch passes, until US-402 proves the PR."""
    line = ("--first-parent", "--merges", "--parents")
    out = _git_out(root, "rev-list", *line, branch)[1]
    return any(head in row.split()[2:] for row in out.splitlines())


def _merge_approval_problems(root: Path, stage_data: dict) -> list[str]:
    approval = _mapping(stage_data.get("merge_approval"))
    problems = []
    if not str(approval.get("quote") or "").strip():
        problems.append("merge_approval.quote is missing or empty")
    if not _is_iso_time(approval.get("at") or ""):
        problems.append(
            f"merge_approval.at {approval.get('at')!r} is not an ISO 8601 time"
        )
    pr_head = str(stage_data.get("pr_head") or "")
    head = str(approval.get("head") or "")
    if not _SHA.fullmatch(pr_head):
        problems.append(f"pr_head {pr_head!r} is not a 40-character SHA")
    elif head != pr_head:
        problems.append(f"merge_approval.head {head!r} is not pr_head {pr_head[:12]}")
    else:
        branch = _default_branch(root)
        code = _git_out(root, "merge-base", "--is-ancestor", pr_head, branch)[0]
        if code == 1 or (not code and not _taken_by_a_merge(root, pr_head, branch)):
            problems.append(
                f"pr_head {pr_head[:12]} is not in {branch} (not merged, or merged"
                " by squash or rebase: the check needs a merge commit) or is older"
                " than the head that was merged"
            )
        elif code:
            problems.append(
                f"pr_head {pr_head[:12]} or {branch} not found locally (fetch it;"
                f" without origin/HEAD run {NAME_THE_BRANCH})"
            )
    pr_url = str(stage_data.get("pr_url") or "")
    if not _PR_URL.fullmatch(pr_url):
        problems.append(
            f"pr_url {pr_url!r} is not a PR URL (form checked, not fetched)"
        )
    return problems


def _check_merge_approval(root, story_id, stage, yaml_data, stage_data, result):
    """US-399 (SP-130 rank 1): S10 records the user's approving sentence verbatim,
    its time and the PR head it approved, plus the PR URL. Recorded, not proven:
    the quote is agent-written (proof is US-402)."""
    stage_data = _mapping(stage_data)
    if str(_mapping(yaml_data).get("schema_version", "")) == str(LEGACY_SCHEMA_VERSION):
        _not_checked(result, "legacy schema_version 1 record", "merge_approval")
        return
    done = _s10_date(_mapping(yaml_data), stage_data)
    if done and done < MERGE_APPROVAL_SINCE:
        message = f"S10 completed {done}, before the merge_approval record (US-399)"
        _not_checked(result, message, "merge_approval")
        return
    problems = _merge_approval_problems(root, stage_data)
    if problems:
        result.add("merge_approval", False, "; ".join(problems))
        return
    at = _mapping(stage_data.get("merge_approval")).get("at")
    result.add(
        "merge_approval",
        True,
        f"merge approval recorded, not proven: head {str(stage_data['pr_head'])[:12]},"
        f" at {at}; pr_url form ok (not fetched)",
    )


# TD-246 D22: a story runs the full battery once, at S10. From this start date on, S6
# names the run it holds and S10 the commit the full battery passed on.
TEST_RUN_SINCE = "2026-12-31"
TEST_RUNS = ("limited", "full")


def _predates_test_run(yaml_data, value, name, result) -> bool:
    """An older record without the fact: said as a warning, not as a check that did not
    run, which would stop `complete` on a story already under way."""
    started = _started(_mapping(yaml_data))
    if value or not started or started >= TEST_RUN_SINCE:
        return False
    text = f"not checked: {name} (record started {started}, before {TEST_RUN_SINCE})"
    result.warnings.append(text)
    return True


def _check_test_run(root, story_id, stage, yaml_data, stage_data, result):
    value = _mapping(stage_data).get("test_run")
    if _predates_test_run(yaml_data, value, "test_run", result):
        return
    good = value in TEST_RUNS
    message = (
        f"S6 holds the {value} run"
        if good
        else (
            f"test_run is {value!r}: record which run S6 holds, {' or '.join(TEST_RUNS)}"
        )
    )
    result.add("test_run", good, message)


def _check_battery_commit(root, story_id, stage, yaml_data, stage_data, result):
    """The commit is recorded by the agent: compared with the head, not proven."""
    stage_data = _mapping(stage_data)
    value = str(stage_data.get("battery_commit") or "")
    if _predates_test_run(yaml_data, value, "battery_commit", result):
        return
    head = str(stage_data.get("pr_head") or "")
    good = bool(_SHA.fullmatch(value)) and value == head
    message = (
        f"the full battery is recorded on pr_head {head[:12]}"
        if good
        else (
            f"battery_commit {value!r} is not pr_head {head!r}: run the full battery on"
            " the head to be merged and record its 40-character commit"
        )
    )
    result.add("battery_commit", good, message)


def _security_audit_dir() -> Path:
    """The vendored skill beside this tools folder (kit source, hosts, plugin)."""
    return Path(__file__).resolve().parent.parent / "skills" / "security-audit"


def _check_security_review(root, story_id, stage, yaml_data, stage_data, result):
    """US-393: the S5 security-review evidence, checked by `security_review.py`."""
    path = Path(__file__).resolve().with_name("security_review.py")
    if not path.is_file():
        result.add("security_review", False, f"not found: {path} (cannot check S5)")
        return
    record = _mapping(yaml_data)
    branch = record.get("feature_branch") or record.get("branch") or None
    mismatch = _branch_mismatch(root, branch) or _record_uncommitted(
        root, story_id, stage, record, _mapping(stage_data)
    )
    if mismatch:
        result.add("security_review", False, mismatch)
        return
    try:
        sr = _load_beside(path.name)
        errors, warnings = sr.problems(
            root,
            PIPELINE_DIR,
            record,
            _this_attempt(record, stage, _mapping(stage_data)),
            _security_audit_dir(),
            sr.Git(root, branch),
            story_id=story_id,
        )
    except Exception as error:  # fail closed with a reason, never a traceback
        result.add("security_review", False, f"could not check S5: {error!r}")
        return
    for error in errors:
        result.add("security_review", False, error)
    for warning in warnings:  # each says whether it is a skipped check or advice
        if warning.startswith("not checked"):
            _not_checked(result, warning, "security_review")
            continue
        result.add("security_review", True, warning, "warning")
        result.warnings.append(f"security_review: {warning}")
    if not errors and not warnings:
        result.add("security_review", True, "security-review evidence checked")
    if not errors:  # a failed branch copy already fails S5; main's cannot change it
        _check_default_branch_gate(root, story_id, result)


# TD-216 AC1: S5 is also judged by the default branch's copy of the gate, run as a
# child process, whenever the default branch carries one (this framework repository).
# It runs on every S5 verify, not only when a diff touches the gate: a trigger read
# from the record's `feature_branch` or from history let a branch, or an uncommitted
# or generated-copy edit, skip it (S4 #1, #2). The call lives in the branch's own
# copy, so a branch can delete it: that residual is recorded in ADR-055. The child
# sets the guard so it does not run itself again.
BASELINE_ENV = "COPPER_S5_BASELINE"
GATE_DIRS = ("kits/core/tools", "kits/core/skills/security-audit")
# Below the OpenCode plugin's 120 s cap on the whole validator call (S4 A1).
BASELINE_TIMEOUT_S = 90


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [_program("git", root), "-C", str(root), *args],
        capture_output=True,
        check=False,
    )


def _gate_base(root: Path) -> str:
    """As `security_review.Git.base`, restated: this check must not trust the
    branch's `security_review.py`, the file it guards. Not `_default_branch` (US-399,
    no origin/main fallback): S5 judges against what `security_review` reads."""
    head = _git(root, "symbolic-ref", "-q", "refs/remotes/origin/HEAD")
    if head.returncode == 0 and head.stdout.strip():
        return head.stdout.decode().strip()
    remote = _git(root, "rev-parse", "--verify", "-q", "refs/remotes/origin/main")
    return "refs/remotes/origin/main" if remote.returncode == 0 else "refs/heads/main"


def _branch_mismatch(root: Path, branch: str | None) -> str | None:
    """S5 judges the checked-out commit, the code that runs (TD-216 S4 re-review
    #1): a record naming another existing branch pointed both copies of the gate
    at a decoy. Here, not in `security_review.py`, so weakening that file cannot
    skip it; the default branch's copy enforces it once this is merged."""
    if not branch:
        return None
    named = _git(root, "rev-parse", "--verify", "-q", f"{branch}^{{commit}}")
    head = _git(root, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    if named.returncode or head.returncode:
        return f"git cannot resolve the record's feature_branch {branch!r} or HEAD"
    if named.stdout != head.stdout:
        return (
            f"the record's feature_branch {branch!r} is not the checked-out commit:"
            " S5 judges the code that runs; check out the story branch and verify again"
        )
    return None


def _record_uncommitted(
    root: Path, story_id: str, stage: str, record: dict, stage_data: dict
):
    """The flag and the S5 evidence S5 reads are the ones committed at HEAD
    (TD-216 S5 audit): the working copy could claim what the branch does not."""
    import yaml

    path = _find_yaml(root, story_id)
    if path is None:
        return f"no pipeline record for {story_id}"
    if path.is_symlink():  # a link would read another committed record (S5 review 4)
        return f"the pipeline record {path.name} is a symbolic link: S5 reads the file"
    try:  # the record's own path: a linked folder on the way is not followed
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = ""
    if not rel:  # a root reached through a link, an override naming the real path
        try:
            rel = path.relative_to(root.resolve()).as_posix()
        except ValueError:
            rel = ""
    if not rel:  # an override outside the project: nothing to commit it in
        return f"the pipeline record {path} is outside the project: S5 cannot check it"
    try:
        shown = _git(root, "show", f"HEAD:./{rel}")
    except OSError as error:  # no git: a reason, never a traceback
        return f"could not check S5: {error!r}"
    try:
        committed = yaml.safe_load(shown.stdout) if not shown.returncode else None
    except yaml.YAMLError:
        committed = None
    if not isinstance(committed, dict):  # a link or an empty blob is no record
        committed = None
    if committed is None:
        return f"the pipeline record {rel} is not committed at HEAD: commit it, S5 judges the tip"

    def flag(data: dict):  # typed: `1 == True`, yet S5 routes on `is True`
        value = _mapping(data.get("change_surface")).get("security_sensitive")
        return type(value), value

    tip_stage = _mapping(_mapping(committed.get("stages")).get(stage))
    # The reopen record too: it says where this attempt's evidence starts
    at_head = flag(committed), tip_stage.get("evidence"), committed.get("reopens")
    here = flag(record), stage_data.get("evidence"), record.get("reopens")
    if at_head != here:
        return (
            f"the record's security_sensitive flag, reopens or {stage} evidence differs from"
            " the copy committed at HEAD: commit the record, then verify"
        )
    return None


def _check_default_branch_gate(root: Path, story_id: str, result) -> None:
    if os.environ.get(BASELINE_ENV) == "1":
        note = f"default-branch gate not run: {BASELINE_ENV}=1 (the child run; set by a caller, it is not S5 evidence)"
        _not_checked(result, note, "security_review")
        return
    base = _gate_base(root)
    resolved = _git(root, "rev-parse", "--verify", "-q", f"{base}^{{commit}}")
    if resolved.returncode:
        result.add(
            "security_review",
            False,
            f"default-branch gate: git cannot resolve {base}, so the default"
            " branch's copy of the gate cannot run",
        )
        return
    gate = f"{GATE_DIRS[0]}/pipeline_validator.py"
    commit = resolved.stdout.decode().strip()
    # From the tree, not the file: a blob missing here (a partial clone) is no absence
    listed = _git(root, "ls-tree", "--name-only", commit, "--", gate)
    if listed.returncode:
        text = f"default-branch gate: git cannot list {base}"
        result.add("security_review", False, text)
        return
    if not listed.stdout.strip():
        # An adopter: the gate is installed, not carried by its default branch.
        result.add(
            "security_review",
            True,
            f"not applicable: no default-branch gate to compare ({base} has no {gate})",
            "info",
        )
        return
    error = _run_default_branch_gate(root, story_id, base, commit, gate, result)
    if error:
        result.add("security_review", False, f"default-branch gate ({base}): {error}")


def _run_default_branch_gate(root, story_id, base, commit, gate, result) -> str | None:
    """Extract the gate at `base` and run it; None when it passed."""
    if not hasattr(tarfile, "data_filter"):
        return "this Python's tarfile has no 'data' filter (3.11.4+): cannot extract"
    archive = _git(root, "archive", "--format=tar", commit, *GATE_DIRS)
    if archive.returncode != 0:
        return f"git archive failed: {archive.stderr.decode(errors='replace')[:200]}"
    folder = tempfile.mkdtemp(prefix="copper-s5-base-")
    try:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(folder, filter="data")
        proc = subprocess.run(
            [sys.executable, "-I", str(Path(folder) / gate), "verify", story_id]
            + ["S5_ARCH_SEC_COMP_REVIEW", "--root", str(root)],
            capture_output=True,
            text=True,
            errors="replace",  # a non-UTF-8 child reply still gives a reason (S4 #6)
            env={**os.environ, BASELINE_ENV: "1"},
            timeout=BASELINE_TIMEOUT_S,
            check=False,
        )
    except (tarfile.TarError, OSError, subprocess.TimeoutExpired) as error:
        return f"could not run it: {error}"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    try:
        report = _mapping(json.loads(proc.stdout))
    except ValueError:
        report = {}
    if proc.returncode == 0:
        result.add("security_review", True, f"default-branch gate ({commit}) passed")
        for note in report.get("warnings") or []:  # an older gate has no other list
            if "not checked" in str(note) and BASELINE_ENV not in str(note):
                _not_checked(result, f"default-branch gate: {note}", "security_review")
        return None
    errors = report.get("errors") or []
    if proc.returncode == 1 and errors:
        return "; ".join(str(e) for e in errors)
    tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or [""]
    hint = ""
    if proc.returncode == 2:
        hint = " (it runs with python -I: PyYAML must be in the interpreter's own site-packages, not the user site)"
    return f"could not check (exit {proc.returncode}): {tail[0][:200]}{hint}"


_CHECK_DISPATCH = {
    "branch_exists": _check_branch_exists,
    "yaml_exists": _check_yaml_exists,
    "story_in_progress": _check_story_in_progress,
    "artifact_s1_exists": _check_artifact_s1_exists,
    "artifact_s2_exists": _check_artifact_s2_exists,
    "story_changed": _check_story_changed,
    "evidence_non_empty": _check_evidence_non_empty,
    "evidence_has_pass_fail": _check_evidence_has_pass_fail,
    "has_commits_since_s2": _check_has_commits_since_s2,
    "commit_holds_work": _check_commit_holds_work,
    "quality_gates_pass": _check_quality_gates_pass,
    "dev_journal_exists": _check_dev_journal_exists,
    "story_status_done": _check_story_status_done,
    "reviewed_commits": _check_reviewed_commits,
    "merge_approval": _check_merge_approval,
    "test_run": _check_test_run,
    "battery_commit": _check_battery_commit,
    "security_review": _check_security_review,
}


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


WRITE_VERBS = ("init", "complete", "force", "reopen")
ACTIONS = " | ".join(("verify", "status", "audit", *WRITE_VERBS))


def _audit_exit(output: dict) -> int:
    """0 passed, 1 a record failed, 2 something could not be checked."""
    unread = output.get("could_not_check") or []
    for line in unread:  # stderr, which the OpenCode plugin shows on exit 2
        print(f"pipeline_validator: could not check {line}", file=sys.stderr)
    if output.get("passed"):
        return 0
    return 2 if unread and not output["failed_count"] else 1


def main():
    # Without PyYAML every record reads as unparseable, a false FAIL (TD-226):
    # say it could not check. Stderr, which the OpenCode plugin shows on exit 2.
    try:
        import yaml  # noqa: F401
    except ImportError:
        print(
            "pipeline_validator: PyYAML is needed to read pipeline records and story "
            "frontmatter; run it with a Python that has PyYAML installed",
            file=sys.stderr,
        )
        sys.exit(2)

    args = sys.argv[1:]
    if not args:
        print(json.dumps({"error": f"No action specified. Use: {ACTIONS}"}))
        sys.exit(2)

    action = args[0]

    # Resolve project root
    root_flag = "--root" in args
    if root_flag:
        idx = args.index("--root")
        root = Path(args[idx + 1])
    else:
        root = (
            Path(__file__).resolve().parent.parent.parent
        )  # .opencode/tools -> .opencode -> project root
    _bind_docs_root(root)

    if action == "audit":
        output = audit_all(root)
        print(json.dumps(output, indent=2))
        sys.exit(_audit_exit(output))

    if action in WRITE_VERBS:  # US-400, ADR-058: the writer of stage fields
        result = _load_beside("pipeline_state.py").run(
            sys.modules[__name__], root, args
        )
        print(json.dumps(result.to_json(), indent=2))
        sys.exit(0 if result.passed else 1)

    if action in ("verify", "status"):
        if len(args) < 2:
            print(
                json.dumps(
                    {"error": f"Usage: {action} <story_id> [stage] [--root DIR]"}
                )
            )
            sys.exit(2)

        story_id = args[1]
        stage = args[2] if len(args) > 2 and not args[2].startswith("--") else None

        if action == "verify":
            if not stage:
                print(
                    json.dumps(
                        {"error": "verify requires a stage argument (e.g. S8_CAPTURE)"}
                    )
                )
                sys.exit(2)
            result = verify_stage(root, story_id, stage)
        else:
            result = show_status(root, story_id)

        print(json.dumps(result.to_json(), indent=2))
        sys.exit(0 if result.passed else 1)

    print(json.dumps({"error": f"Unknown action: {action!r}. Use: {ACTIONS}"}))
    sys.exit(2)


if __name__ == "__main__":
    # A crash is "could not check" (exit 2), never a failed check (exit 1): the
    # OpenCode plugin and direct callers read 1 as a verdict (TD-207 S4).
    try:
        main()
    except Exception as exc:  # every uncaught error, reported
        import traceback

        traceback.print_exc()
        print(json.dumps({"error": f"pipeline_validator crashed: {exc!r}"}))
        sys.exit(2)
