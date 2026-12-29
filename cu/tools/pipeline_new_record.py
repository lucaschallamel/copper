"""The text of a new pipeline record (US-400): the shape `/cu-pipe` Phase 3 shows.

Loaded by path from pipeline_state.py."""

from __future__ import annotations

CLOSURE_CHECKS = (
    "backlog_status",
    "board_status",
    "dev_journal",
    "memory_bank",
    "readme_review",
    "commit_evidence",
    "pr_readiness",
    "pr_creation",
    "deliverables_resolved",
    "dod_verified",
)
QUALITY_GATES = (
    "lint",
    "unit_tests",
    "integration_tests",
    "functional_tests",
    "docs_quality",
    "validators",
)


def text(stages: tuple[str, ...], head: dict, surface: dict, started: str) -> str:
    """A record with every stage open. `head` holds the first fields, already YAML."""
    lines = ["schema_version: 2", *(f"{k}: {v}" for k, v in head.items())]
    lines += ["change_surface:", *(f"  {k}: {v}" for k, v in surface.items())]
    lines += [f"current_stage: {stages[0]}", "status: active", "status_reason: ''"]
    lines += [f"initiated_at: '{started}'", "completed_at: ''", "stages:"]
    for k in stages:
        lines += [f"  {k}:", "    status: pending", "    completed_at: ''"]
        lines += ["    reviewers: []", "    evidence: []", "    commit: ''"]
    for section, note, names in (
        ("closure_checks", "reason", CLOSURE_CHECKS),
        ("quality_gates", "evidence", QUALITY_GATES),
    ):
        lines.append(f"{section}:")
        lines += [f"  {n}: {{ status: pending, {note}: '' }}" for n in names]
    lines += ["verified_claims: []", "pr_readiness:", "  status: pending"]
    lines += [f"  branch: {head['feature_branch']}", "  branch_clean: false"]
    lines += ["  ready_for_pr: false", "  evidence: []", "bypasses: []", "notes: ''"]
    return "\n".join(lines) + "\n"
