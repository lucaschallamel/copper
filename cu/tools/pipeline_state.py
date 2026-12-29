#!/usr/bin/env python3
"""The verbs that write a pipeline record's stage fields (US-400, ADR-058).

Run through pipeline_validator.py, which loads this file by path. Their arguments are in
pipeline_args.py.

A verb checks first and writes only when every check ran and passed. It changes the
characters of the fields it owns and nothing else: evidence and reviewers stay the
agent's. The stamp catches an accidental hand edit; anyone can compute it, so it is not
a defence against a deliberate one.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

COMMIT_RE = re.compile(r"[0-9a-f]{7,40}")


def _load(name: str):
    """A module beside this one, by path: no folder joins the import path."""
    path = Path(__file__).resolve().with_name(f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"copper_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    # The source itself, never a cached .pyc: the plugin hashes the source only.
    exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)  # noqa: S102
    return module


_args = _load("pipeline_args")
_edit = _load("pipeline_record_edit")
_new = _load("pipeline_new_record")
_stamp = _load("pipeline_stamp")
Refused = _edit.Refused


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _folder(pv: Any, root: Path) -> Path:
    """The audit-trail folder, inside the project unless the user named another root."""
    folder = root / pv.PIPELINE_DIR
    if os.environ.get(pv.DOCS_ROOT_ENV, "").strip():
        return folder
    if not folder.resolve().is_relative_to(root.resolve()):
        raise Refused(
            f"{pv.PIPELINE_DIR} is a link out of the project; if that is meant,"
            f" name the real documentation root in {pv.DOCS_ROOT_ENV}"
        )
    return folder


def _open_record(pv: Any, root: Path, story_id: str) -> tuple[Path, str, dict]:
    _folder(pv, root)
    path = pv._find_yaml(root, story_id)
    if path is None:
        raise Refused(f"no pipeline record for {story_id} under {root}: run init")
    text = _edit.read(path)
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("stages"), dict):
        raise Refused(f"{path.name} has no stages mapping")
    if str(data.get("schema_version", "")).strip() == str(pv.LEGACY_SCHEMA_VERSION):
        raise Refused(f"{path.name} is a legacy schema_version 1 record")
    if data.get("status") != "active":
        raise Refused(f"the pipeline is {data.get('status')!r}, not active")
    changed = _stamp.problems(story_id, data, pv._done_stages(data))
    if changed:
        raise Refused(f"undo the hand edit first: {'; '.join(changed)}")
    return path, text, data


def _expect_next(pv: Any, data: dict, stage: str, commit: str = "") -> dict:
    """The stage's fields, when it is the next open one."""
    done = pv._done_stages(data)
    wanted = next((k for k in pv.STAGE_ORDER if k not in done), "none")
    if stage != wanted:
        raise Refused(f"the next open stage is {wanted}, not {stage}")
    fields = data["stages"].get(stage)
    if not isinstance(fields, dict):
        raise Refused(f"the record has no {stage} mapping")
    if fields.get("commit") and not commit:
        raise Refused(
            f"{stage} holds a commit no verb checked: clear that field;"
            " only `complete --commit` names one"
        )
    return fields


def _after(pv: Any, stage: str) -> str:
    at = pv.STAGE_ORDER.index(stage) + 1
    return pv.STAGE_ORDER[min(at, len(pv.STAGE_ORDER) - 1)]


def _resolve(pv: Any, root: Path, stage: str, commit: str) -> str:
    if not COMMIT_RE.fullmatch(commit):
        raise Refused(f"--commit {commit!r} is not a commit SHA (7 to 40 hex digits)")
    code, out = pv._git_out(root, "rev-parse", "-q", "--verify", f"{commit}^{{commit}}")
    if code:
        raise Refused(f"--commit {commit} is not a commit of this repository")
    sha = out.strip()
    if pv._git_out(root, "merge-base", "--is-ancestor", sha, "HEAD")[0]:
        raise Refused(f"--commit {commit} is not in the history of HEAD")
    base = pv._gate_base(root)  # origin's copy first: a local `main` may lag
    on_base = pv._git_out(root, "merge-base", "--is-ancestor", sha, base)[0]
    if stage in pv.CHECKPOINTS and on_base != 1:  # 1: no; S0 may start on the base
        raise Refused(
            f"--commit {commit} is already on {base}, or that branch is missing"
            f" ({pv.NAME_THE_BRANCH} names it): pass a commit of this story"
        )
    return sha


def _completion(pv: Any, root: Path, args: argparse.Namespace) -> dict:
    """The fields `complete` writes on the stage."""
    new = {"status": "completed", "completed_at": _now()}
    if args.commit:
        new["commit"] = _resolve(pv, root, args.stage, args.commit)
    if args.stage == pv.STAGE_ORDER[0]:  # S1 must change the story from here
        story = pv._find_story(root, args.story)
        if story is not None:
            new["story_digest"] = pv.story_digest(story.read_text(encoding="utf-8"))
    return new


def complete(pv: Any, root: Path, args: argparse.Namespace):
    story_id, stage = args.story, args.stage
    path, text, data = _open_record(pv, root, story_id)
    fields = _expect_next(pv, data, stage, args.commit)
    if _stamp.stale(fields, pv._kept_evidence(data, stage)):
        raise Refused(f"{stage} was reopened: append the new evidence, keep the old")
    new = _completion(pv, root, args)
    sets = _stamp.edits(story_id, stage, fields, new)
    sets[("current_stage",)] = _after(pv, stage)
    if stage == pv.STAGE_ORDER[-1]:
        sets[("status",)] = "completed"
        sets[("completed_at",)] = new["completed_at"]
    new_text, record = _edit.edit(text, sets, {})
    result = pv.ValidationResult(story_id=story_id, action="complete", stage=stage)
    pv.verify_record(root, story_id, stage, record, result)
    if stage in pv.REVIEW_STAGES:  # now, not at S10 after the merge
        named = {stage: fields.get("reviewed_commit")}
        for problem in pv._review_problems(root, named, "HEAD"):
            result.add("reviewed_commits", False, problem)
    for item in result.not_checked:
        result.add("not_checked", False, f"complete needs this check to run: {item}")
    if result.passed:
        _edit.replace(path, new_text, text)
        result.details["written"] = str(path)
        result.details["current_stage"] = record["current_stage"]
    return result


def force(pv: Any, root: Path, args: argparse.Namespace):
    story_id, stage = args.story, args.stage
    if stage in pv.NEVER_BYPASSED:
        raise Refused(f"{stage} is never bypassed (S8, S9 and S10)")
    path, text, data = _open_record(pv, root, story_id)
    fields = _expect_next(pv, data, stage)
    now = _now()
    new = {"status": "bypassed", "completed_at": now}
    sets = _stamp.edits(story_id, stage, fields, new)
    sets[("current_stage",)] = _after(pv, stage)
    bypass = {
        "stage": stage,
        "reason": args.reason,
        "risk_accepted": args.risk,
        "approved_by": args.approved_by,
        "timestamp": now,
    }
    new_text, record = _edit.edit(
        text, sets, {"bypasses": _stamp.stamped(story_id, "bypasses", bypass)}
    )
    _edit.replace(path, new_text, text)
    return _written(pv, "force", story_id, stage, path, record)


def _resets(pv: Any, story_id: str, stage: str, data: dict) -> tuple[dict, list]:
    """The edits that open the stage and the later ones, and what is kept of each. A
    later one still open is reset too when it holds a reviewed commit, or evidence
    added since it was last reset."""
    sets: dict = {}
    reset = []
    for k in pv.STAGE_ORDER[pv.STAGE_ORDER.index(stage) :]:
        fields = data["stages"].get(k)
        if not isinstance(fields, dict):
            continue
        if not isinstance(fields.get("evidence") or [], list):
            raise Refused(f"{k} evidence is not a list: make it one first")
        stale = _stamp.stale(fields, pv._kept_evidence(data, k))
        new = fields.get("evidence") and not stale
        begun = new or fields.get("reviewed_commit")
        if fields.get("status") == "pending" and not begun:
            continue
        edits, kept = _stamp.reset(story_id, k, fields)
        sets |= edits
        reset.append(kept)
    return sets, reset


def reopen(pv: Any, root: Path, args: argparse.Namespace):
    """Back to pending, with every later stage: their work rested on this one."""
    story_id, stage = args.story, args.stage
    path, text, data = _open_record(pv, root, story_id)
    if stage not in pv._done_stages(data):
        raise Refused(f"{stage} is not completed or bypassed: nothing to reopen")
    sets, reset = _resets(pv, story_id, stage, data)
    words = frozenset().union(*pv._load_quality_gate_vocabulary().values())
    for section, filled_by in _edit.SECTION_OF.items():
        if pv.STAGE_ORDER.index(stage) <= pv.STAGE_ORDER.index(filled_by):
            sets |= _edit.open_section(data, section, words)
    sets[("current_stage",)] = stage
    item = {
        "stage": stage,
        "reason": args.reason,
        "attempt": sets[("stages", stage, "attempts")],
        "timestamp": _now(),
        "reset": reset,
    }
    new_text, record = _edit.edit(
        text, sets, {"reopens": _stamp.stamped(story_id, "reopens", item)}
    )
    _edit.replace(path, new_text, text)
    return _written(pv, "reopen", story_id, stage, path, record)


def _written(pv: Any, verb: str, story_id: str, stage: str, path: Path, record: dict):
    result = pv.ValidationResult(story_id=story_id, action=verb, stage=stage)
    result.add(verb, True, f"{stage} is {record['stages'][stage]['status']}")
    result.details["written"] = str(path)
    result.details["current_stage"] = record["current_stage"]
    return result


def _branch(pv: Any, root: Path) -> str:
    code, out = pv._git_out(root, "symbolic-ref", "-q", "--short", "HEAD")
    if code or not (branch := out.strip()):
        raise Refused("HEAD is not on a branch: check out the story branch")
    default = pv._default_branch(root)
    refs = (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}")
    if branch in ("main", "master") or default in refs:
        raise Refused(f"{branch} is the default branch: create the story branch first")
    return branch


def init(pv: Any, root: Path, args: argparse.Namespace):
    story_id = args.story
    story = pv._find_story(root, story_id)
    if story is None:
        raise Refused(f"no story file for {story_id} in {pv.STORY_DIR}")
    folder = _folder(pv, root)
    path = folder / f"{story_id}.yaml"
    if path.exists() or path.is_symlink():
        raise Refused(f"{path.name} already exists")
    branch = _branch(pv, root)
    name = f"{pv.STORY_DIR}/{story.name}"
    head = {
        _stamp.WRITER_KEY: _stamp.WRITER,
        "story_id": story_id,
        "story_path": _edit.scalar(name),
        "feature_branch": _edit.scalar(branch),
        "review_profile": args.profile,
    }
    text = _new.text(pv.STAGE_ORDER, head, args.surface, _now())
    record = yaml.safe_load(text)
    folder.mkdir(parents=True, exist_ok=True)
    _edit.create(path, text)
    return _written(pv, "init", story_id, pv.STAGE_ORDER[0], path, record)


def run(pv: Any, root: Path, argv: list[str]):
    """Run one verb; `pv` is the pipeline_validator module that called."""
    args = _args.parser(pv.STAGE_ORDER).parse_args(argv)
    if args.root:  # `--root=DIR` too, which the validator's own parsing misses
        root = args.root
        pv._bind_docs_root(root)
    verb = {"init": init, "complete": complete, "force": force, "reopen": reopen}
    try:
        return verb[args.verb](pv, root, args)
    except Refused as refusal:
        stage = getattr(args, "stage", None)
        result = pv.ValidationResult(args.story, args.verb, stage)
        result.add(args.verb, False, f"{refusal} (nothing written)")
        return result
