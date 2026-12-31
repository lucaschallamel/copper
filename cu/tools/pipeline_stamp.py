"""The write stamp of a pipeline record, and what the audit reads from it (US-400).

Loaded by path from pipeline_state.py, which writes the stamps, and from
pipeline_validator.py, whose audit compares them. A stamp catches an accidental hand
edit; anyone can compute it, so it is not a defence against a deliberate one (ADR-058).
"""

from __future__ import annotations

import hashlib
import json

WRITER_KEY = "state_writer"  # set by `init`: each done stage must have a stamp
WRITER = "pipeline-validator"


def _digest(parts: list) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def evidence_digest(items: list) -> str:
    """Digest of the evidence a reopening keeps: new items go below it."""
    return _digest([str(item) for item in items])


def stamp(story_id: str, stage: str, fields: dict) -> str:
    """Digest of the stage fields the verbs own."""
    owned = [str(fields.get(k) or "") for k in ("status", "completed_at", "commit")]
    owned.append(str(fields.get("attempts") or 1))
    if fields.get("story_digest"):  # S0 only
        owned.append(str(fields["story_digest"]))
    return _digest([story_id, stage, *owned])


def stamped(story_id: str, section: str, item: dict) -> dict:
    """A bypass or reopen record with its own stamp."""
    body = {k: v for k, v in item.items() if k != "stamp"}
    text = json.dumps(body, sort_keys=True, default=str)
    return {**body, "stamp": _digest([story_id, section, text])}


def edits(story_id: str, stage: str, fields: dict, new: dict) -> dict:
    """The edits that write `new` on a stage, with the stamp they lead to."""
    merged = {**fields, **new}
    new = {**new, "stamp": stamp(story_id, stage, merged)}
    return {("stages", stage, k): v for k, v in new.items()}


def reset(story_id: str, stage: str, fields: dict) -> tuple[dict, dict]:
    """The edits that open a stage again, and what the reopen record keeps of it."""
    kept = {"stage": stage}
    for key in ("status", "completed_at", "commit", "reviewed_commit"):
        kept[key] = str(fields.get(key) or "")
    items = fields.get("evidence") or []
    kept["evidence_items"] = len(items)
    kept["evidence_digest"] = evidence_digest(items)
    new = {"status": "pending", "completed_at": "", "commit": ""}
    new["attempts"] = int(fields.get("attempts") or 1) + 1
    for key in ("reviewed_commit", "test_run", "battery_commit"):
        if fields.get(key):  # the next attempt names its own
            new[key] = ""
    return edits(story_id, stage, fields, new), kept


def stale(fields: dict, kept: int | None) -> bool:
    """Whether a reopened stage got no evidence since; `kept`: how many items it had."""
    return kept is not None and len(fields.get("evidence") or []) <= kept


def problems(story_id: str, data: dict, done: list[str]) -> list[str]:
    """What was changed without the verbs. A record `init` wrote needs a stamp on all
    they own; in an older one, only the stamps that are there are compared. Attempts
    typed by hand count in both: a verb would stamp them and then refuse them."""
    whole = bool(data.get(WRITER_KEY))
    found = []
    for stage, fields in (data.get("stages") or {}).items():
        if not isinstance(fields, dict):
            continue
        if "stamp" in fields:
            found += _stage_problems(story_id, data, stage, fields)
        elif str(fields.get("attempts") or 1) != "1":  # `reopen` stamps what it counts
            found.append(f"{stage} holds an attempts count no verb wrote: remove it")
        elif whole and stage in done:
            found.append(f"{stage} is {fields.get('status')} without a write stamp")
        elif whole and _touched(fields):
            found.append(f"{stage} is open, yet holds a status, time or commit")
    for section in ("bypasses", "reopens"):
        for item in _dicts(data, section):
            if (whole or "stamp" in item) and stamped(story_id, section, item) != item:
                name = f"the {section} record of {item.get('stage')}"
                found.append(f"{name} was changed without the pipeline verbs")
    return found + (_end_problems(data) if whole else [])


def _stage_problems(story_id: str, data: dict, stage: str, fields: dict) -> list[str]:
    found = []
    if fields["stamp"] != stamp(story_id, stage, fields):
        found.append(f"{stage} was changed without the pipeline verbs")
    at = (stage, str(fields.get("completed_at")))
    bypassed = [
        (b.get("stage"), str(b.get("timestamp"))) for b in _dicts(data, "bypasses")
    ]
    if fields.get("status") == "bypassed" and at not in bypassed:
        found.append(f"{stage} is bypassed without its bypass record")
    resets = [
        r.get("stage") for o in _dicts(data, "reopens") for r in _dicts(o, "reset")
    ]
    if str(fields.get("attempts") or 1) != str(1 + resets.count(stage)):
        found.append(f"{stage} attempts do not match the reopen records")
    return found


def _end_problems(data: dict) -> list[str]:
    """The top-level completion time is S10's. An abandoned story is set by hand."""
    if data.get("status") == "abandoned":
        return []
    last = (data.get("stages") or {}).get("S10_MERGE")
    wanted = last.get("completed_at") if isinstance(last, dict) else ""
    if str(data.get("completed_at") or "") == str(wanted or ""):
        return []
    return ["the top-level completed_at is not the one of S10_MERGE"]


def _dicts(data: dict, key: str) -> list[dict]:
    items = data.get(key)
    items = items if isinstance(items, list) else []
    return [item for item in items if isinstance(item, dict)]


def _touched(fields: dict) -> bool:
    set_by_hand = fields.get("completed_at") or fields.get("commit")
    return bool(set_by_hand) or fields.get("status") != "pending"
