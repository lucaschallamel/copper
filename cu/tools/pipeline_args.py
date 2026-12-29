"""The command line of the pipeline verbs (US-400):

    init     <story> --profile <p> [--surface code,docs]
    complete <story> <stage> [--commit <sha>]
    force    <story> <stage> --reason <r> --risk <r> --approved-by <who>
    reopen   <story> <stage> --reason <r>

Loaded by path from pipeline_state.py.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

VERBS = ("init", "complete", "force", "reopen")
PROFILES = ("lightweight", "standard", "hardened")
SURFACES = (
    "code",
    "docs",
    "tests",
    "architecture",
    "security_sensitive",
    "compliance_sensitive",
)
STORY_RE = re.compile(r"[A-Z]{2,4}-\d{1,4}[a-z]?")


def _story(value: str) -> str:
    if not STORY_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"{value!r} is not a story ID")
    return value


def _prose(value: str) -> str:
    """One line of printable text: a line break or control character is refused."""
    if not value.strip() or not value.isprintable():
        raise argparse.ArgumentTypeError("needs one line of printable text")
    return value.strip()


def _surface(value: str) -> dict[str, str]:
    """Each surface as YAML true or false: true when named."""
    names = {n for n in value.split(",") if n}
    unknown = sorted(names - set(SURFACES))
    if unknown:
        raise argparse.ArgumentTypeError(
            f"unknown surface {', '.join(unknown)}; use {', '.join(SURFACES)}"
        )
    return {k: str(k in names).lower() for k in SURFACES}


def parser(stages: tuple[str, ...]) -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="pipeline_validator", allow_abbrev=False)
    verbs = top.add_subparsers(dest="verb", required=True)
    for verb in VERBS:
        sub = verbs.add_parser(verb, allow_abbrev=False)
        sub.add_argument("story", type=_story)
        sub.add_argument("--root", type=Path)
        if verb == "init":
            sub.add_argument("--profile", choices=PROFILES, required=True)
            sub.add_argument("--surface", type=_surface, default="")
            continue
        sub.add_argument("stage", choices=stages)
        if verb == "complete":
            sub.add_argument("--commit", default="")
        else:
            sub.add_argument("--reason", type=_prose, required=True)
        if verb == "force":
            sub.add_argument("--risk", type=_prose, required=True)
            sub.add_argument("--approved-by", type=_prose, required=True)
    return top
