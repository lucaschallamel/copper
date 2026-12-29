"""Edits to a pipeline record that change the named fields and nothing else (US-400).

Loaded by path from pipeline_state.py. A value is replaced at the position PyYAML
reports for it; the result is parsed and compared with the intended record before it
is written.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import yaml


class Refused(Exception):
    """The verb wrote nothing; the message says why."""


# ---------------------------------------------------------------------------
# In-place YAML edits, by the position of each value
# ---------------------------------------------------------------------------


def compose(text: str) -> yaml.Node:
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(root, yaml.MappingNode):
        raise Refused("the record is not a YAML mapping")
    return root


def refuse_duplicates(node: yaml.Node) -> None:
    """A key given twice has one value for the reader and another for the parser."""
    if isinstance(node, yaml.MappingNode):
        keys = [k.value for k, _ in node.value if isinstance(k, yaml.ScalarNode)]
        for key in keys:
            if keys.count(key) > 1:
                line = node.start_mark.line + 1
                raise Refused(f"key {key!r} is given twice (mapping at line {line})")
        children = [v for _, v in node.value]
    else:
        children = node.value if isinstance(node, yaml.SequenceNode) else []
    for child in children:
        refuse_duplicates(child)


def _child(node: yaml.Node, key: str) -> yaml.Node | None:
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            if k.value == key:
                return v
    return None


def scalar(value: object) -> str:
    if isinstance(value, int):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _insert_key(text: str, mapping: yaml.Node, line: str) -> str:
    """Add `key: value` to a mapping: first in a flow one, else after `status`."""
    if mapping.flow_style:
        at = mapping.start_mark.index + 1
        return text[:at] + " " + line + ("," if mapping.value else " ") + text[at:]
    anchor = _child(mapping, "status")
    if anchor is None:
        raise Refused("a mapping to extend has no status field")
    at = text.find("\n", anchor.end_mark.index)
    at = len(text) if at < 0 else at
    if text[at - 1] == "\r":
        at -= 1
    indent = " " * mapping.start_mark.column
    body = line.replace("\n", _newline(text) + indent)
    return text[:at] + _newline(text) + indent + body + text[at:]


def _set(text: str, path: tuple[str, ...], value: object) -> str:
    node = compose(text)
    for key in path[:-1]:
        node = _child(node, key)
    if not isinstance(node, yaml.MappingNode):
        raise Refused(f"{'.'.join(path[:-1])} is not a mapping")
    old = _child(node, path[-1])
    if old is None:
        return _insert_key(text, node, f"{path[-1]}: {scalar(value)}")
    if not isinstance(old, yaml.ScalarNode):
        raise Refused(f"{'.'.join(path)} is not a single value")
    start, end = old.start_mark.index, old.end_mark.index
    gap = " " if start == end else ""  # `key:` with nothing after it
    return text[:start] + gap + scalar(value) + text[end:]


def _append(text: str, key: str, item: dict) -> str:
    """Add an item to a top-level list, last."""
    root = compose(text)
    dumped = yaml.safe_dump(
        [item], sort_keys=False, allow_unicode=True, width=10_000
    ).rstrip("\n")
    node = _child(root, key)
    if node is None:
        return _insert_key(text, root, f"{key}:\n  " + dumped.replace("\n", "\n  "))
    if not isinstance(node, yaml.SequenceNode):
        raise Refused(f"{key} is not a list")
    nl = _newline(text)
    start, end = node.start_mark.index, node.end_mark.index
    if not node.value:
        block = nl + "  " + dumped.replace("\n", nl + "  ")
        return text[:start].rstrip(" ") + block + text[end:]
    if node.flow_style:
        flow = json.dumps(item, ensure_ascii=False)
        body = text[: end - 1].rstrip().rstrip(",")
        return f"{body}, {flow}{text[end - 1 :]}"
    indent = " " * node.start_mark.column
    end = len(text[:end].rstrip())
    return text[:end] + nl + indent + dumped.replace("\n", nl + indent) + text[end:]


def _unshared(value: object) -> object:
    """A copy where an alias is its own mapping: an edit through one then shows."""
    if isinstance(value, dict):
        return {k: _unshared(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_unshared(v) for v in value]
    return value


def edit(text: str, sets: dict[tuple[str, ...], object], appends: dict[str, dict]):
    """`(new text, new record)`: the edits applied to the text, proven by parsing it to
    be exactly the edits applied to the record."""
    refuse_duplicates(compose(text))
    want = _unshared(yaml.safe_load(text))
    try:
        text, got = _apply(text, want, sets, appends)
    except yaml.YAMLError as error:  # a layout the edit does not handle
        raise Refused("the edit would break the record; edit refused") from error
    if got != want:
        raise Refused("the edit would change more than the stage fields; edit refused")
    return text, want


def _apply(text: str, want: dict, sets: dict, appends: dict) -> tuple[str, dict]:
    """The edits made to `text` and to `want`; what `text` now reads as."""
    for path, value in sets.items():
        text = _set(text, path, value)
        target = want
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
    for key, item in appends.items():
        text = _append(text, key, item)
        want[key] = [*(want.get(key) or []), item]
    return text, yaml.safe_load(text)


# What a stage fills in beside its own entry: reopened, it does so again.
SECTION_OF = {
    "quality_gates": "S6_TEST_QUALITY_VERIFY",
    "closure_checks": "S8_CAPTURE",
}


def open_section(data: dict, section: str, words: frozenset) -> dict:
    """The edits that put each entry of the section back to pending; `words` are the
    status words an entry written as plain text may hold."""
    entries = data.get(section)
    sets: dict = {}
    for name, entry in entries.items() if isinstance(entries, dict) else ():
        if isinstance(entry, dict) and entry.get("status"):
            sets[(section, name, "status")] = "pending"
        elif isinstance(entry, str) and entry:  # `lint: pass` is read as a status too
            if entry.strip().lower() not in words:  # a path or a note would be lost
                raise Refused(
                    f"{section}.{name} is plain text: give it status and reason"
                )
            sets[(section, name)] = "pending"
    return sets


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def read(path: Path) -> str:
    if path.is_symlink():
        raise Refused(f"{path.name} is a symbolic link")
    return path.read_bytes().decode("utf-8")


def create(path: Path, text: str) -> None:
    """Write a new record; one that is there already, or a link, is left alone."""
    try:
        handle = path.open("xb")
    except FileExistsError as exc:
        raise Refused(f"{path.name} already exists") from exc
    try:
        with handle:
            handle.write(text.encode("utf-8"))
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def replace(path: Path, text: str, before: str) -> None:
    """Write beside the record, then swap it in: a failure leaves the old record."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        if read(path) != before:
            raise Refused(f"{path.name} changed while the verb ran; run it again")
        shutil.copymode(path, name)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
