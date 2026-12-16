#!/usr/bin/env python3
"""List kit changes since the last release tag that no pipeline record covers (TD-219).

`--paths P [P ...]` (TD-220) checks those paths in place of `kits/`: this
repository's `/cu-version-bump` passes `uv run python -m deploy.plugin shipped-paths`,
the plugin content that lives outside `kits/` too. Paths are read as of HEAD; a
file renamed into a checked path is checked under its earlier names too (a rename
git detects: 50% similar). Below,
`kits/` stands for the paths checked; the exemption rules name `kits/` files only, so
a commit changing any other checked file is never exempt.

Read-only: it writes nothing to the repository (git merge-tree's objects go to a
temporary object directory, removed on return). Needs git 2.38+ (tested on 2.56)
and a SHA-1 repository (any other object format is not checked: exit 2).

Listed unless exempt or covered: each non-merge commit since the nearest annotated
`vX.Y.Z` tag (or `--since TAG`) that changes `kits/`, and each merge whose `kits/`
differ from git's own merge of its parents (an octopus: from its first parent).
Exempt (non-merge only): every kits/ file it changes is `kits/core/VERSION`,
`kits/<slug>.sig` or `.files`, a `kits/<slug>/kit.md` whose body is unchanged and
whose frontmatter changes only strict `version: 'X.Y.Z'` values, or a
`kits/<slug>/CHANGELOG.md` beside its own kit's.
Covered: `<docs root>/roadmap/pipeline-audit-trail/<ID>.yaml` at HEAD records a review
as the pipeline validator does (S4_CODE_REVIEW completed, named reviewers, a
40-character reviewed_commit), for the `type(ID):` scope, else the branch a merge was
made on, else that of the first-parent merge that brought it. Coverage is per story:
a scoped commit counts whether or not that review read it; a NOTE on stderr names one
made after the latest reviewed commit (S7, else S5, else S4; never gating).

Exit 0 nothing open (all listed accepted by `--accept SHA`), 1 one open, 2 not checked
(no repository or tag, bad input, any error).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

DOCS_ROOT_ENV = "COPPER_DOCS_ROOT"
DOCS_ROOT_CANDIDATES = ("docs-copper", "docs")
TRAIL_REL = Path("roadmap/pipeline-audit-trail")
SCOPE_ID = re.compile(r"^\w+\(([A-Z]+-\d+[a-z]?)\)!?:")
# One branch per subject. BRANCH: what a merge brought in (PR source, X in `Merge
# branch 'X' into Y`); TARGET: the branch it was made on, which owns its content.
PR = r"^Merge (?:pull request #\d+ from (\S+)|branch "
MERGE_BRANCH = re.compile(PR + r"'([^']+)'(?: into \S+)?)$")
MERGE_TARGET = re.compile(PR + r"'[^']+' into '?([^' ]+?)'?)$")
RELEASE_TAG = re.compile(r"v\d+\.\d+\.\d+")
SHA = re.compile(r"[0-9a-fA-F]{7,40}")
# The only form a bump writes: any other byte could be a YAML line break or quote.
VERSION_LINE = re.compile(rb"([ \t]*)version: '\d+\.\d+\.\d+'(\r?)")
FENCE = re.compile(rb"---[ \t]*\r?")  # deploy/frontmatter.py's fence, per line
VERSION_PATH = re.compile(r"kits/(?:core/VERSION|[^/\n]+\.(?:sig|files))")
CHANGELOG_PATH = re.compile(r"kits/[^/\n]+/CHANGELOG\.md")  # exempt beside a version
FULL_SHA = re.compile(r"[0-9a-f]{40}")
KIT_MANIFEST = re.compile(r"kits/[^/\n]+/kit\.md")
# Plain, uncoloured, literal output whatever the user's git config says.
GIT_PLAIN = ("--literal-pathspecs", "-c", "log.showSignature=false")
GIT_PLAIN += ("-c", "color.ui=never")


DEFAULT_PATHS = ("kits/",)


class CannotCheck(Exception):
    """The check could not run; exit 2."""


def _run(root: Path, args: tuple, env: dict | None = None, stdin: bytes | None = None):
    cmd = ["git", "-C", str(root), *GIT_PLAIN, *args]
    env = {**os.environ, **(env or {})}
    return subprocess.run(cmd, capture_output=True, env=env, input=stdin)


def _git_bytes(root: Path, *args: str, ok: tuple = (0,), env=None, stdin=None) -> bytes:
    """Raw bytes: no universal newlines, so a lone CR or FF stays where git put it."""
    proc = _run(root, args, env, stdin)
    if proc.returncode not in ok:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise CannotCheck(f"git {' '.join(args)}: {err}")
    return proc.stdout


def _git(root: Path, *args: str, env=None, stdin=None) -> str:
    out = _git_bytes(root, *args, env=env, stdin=stdin)
    return out.decode("utf-8", "surrogateescape")


def _inside(path: str, checked: tuple) -> bool:
    """A literal pathspec's match: the checked path itself or anything under it."""
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in checked)


def _is_ancestor(root: Path, sha: str, of: str) -> bool | None:
    """None when git cannot tell (a commit missing locally): a note, never a gate."""
    code = _run(root, ("merge-base", "--is-ancestor", sha, of)).returncode
    return None if code not in (0, 1) else code == 0


def _lines(out: str) -> list[str]:  # newline only: splitlines also splits on FF
    return [line for line in out.split("\n") if line]


def _find_repo_root(start: Path) -> Path:
    """The checked-out tree is the one judged, so walk from `start`, not `__file__`."""
    try:
        root = Path(_git(start, "rev-parse", "--show-toplevel").strip())
    except (CannotCheck, OSError) as exc:
        raise CannotCheck(f"not a git repository: {start}") from exc
    fmt = _git(root, "rev-parse", "--show-object-format").strip()
    fmt = "unknown (git older than 2.27?)" if fmt.startswith("-") else fmt
    if fmt != "sha1":  # commit ids and records are 40-character SHA-1
        raise CannotCheck(f"{root}: object format {fmt}, only sha1 is supported")
    return root


def _docs_root(root: Path) -> Path:
    override = os.environ.get(DOCS_ROOT_ENV)
    names = [override] if override else list(DOCS_ROOT_CANDIDATES)
    for name in names:
        cand = Path(name) if Path(name).is_absolute() else root / name
        if (cand / TRAIL_REL).is_dir():
            return cand
    raise CannotCheck(f"no {TRAIL_REL} under {', '.join(names)}")


def _last_tag(root: Path) -> str:
    """The nearest annotated `vX.Y.Z` tag (as a release makes); no other tag counts."""
    pattern = ("--match", "v[0-9]*", "--exclude", "*-*")
    try:
        tag = _git(root, "describe", "--abbrev=0", *pattern).strip()
    except CannotCheck as exc:
        raise CannotCheck("no release tag (vX.Y.Z) reachable from HEAD") from exc
    if not RELEASE_TAG.fullmatch(tag):
        raise CannotCheck(f"nearest v* tag {tag!r} is not vX.Y.Z; pass --since")
    return tag


def _since_tag(root: Path, since: str) -> str:  # a tag name: no option, no `v1~2`
    if since.startswith("-") or re.search(r"[~^:@{}\s]", since):
        raise CannotCheck(f"--since {since}: not a tag name")
    try:
        tag = _git(root, "rev-parse", "--verify", f"refs/tags/{since}^{{commit}}")
        base = _git(root, "merge-base", tag.strip(), "HEAD")
        head = _git(root, "rev-parse", "HEAD")
    except CannotCheck as exc:
        raise CannotCheck(f"--since {since}: no such tag") from exc
    if base != tag or base == head:
        why = (
            "HEAD is that tag: nothing since it" if base == head else "not before HEAD"
        )
        raise CannotCheck(f"{since}: {why}")
    return tag.strip()  # the checked commit, so git never resolves the name again


def _with_earlier_names(root: Path, paths: tuple) -> tuple:
    """The checked paths plus every earlier name of a file renamed into them, in all of
    HEAD's history: `git log -- new` shows a reviewed rename but not an unreviewed edit
    made under the old name, on this branch, a parallel one, or one cut before the tag
    that renamed it. One walk, children before parents (`--topo-order`), so a later
    rename's old name is known before the earlier rename that produced it is read (a
    chain). Only a rename git detects counts (`-M`, 50% similar; no rename limit, as a
    skipped detection only warns): a rename with a rewrite still hides older edits. A
    file later re-created under an old name is listed too (accept it by sha)."""
    args = ("-c", "diff.renameLimit=0", "log", "--no-merges", "--topo-order", "-M")
    args += ("--diff-filter=R", "--name-status", "-z", "--format=", "HEAD")
    out = _git(root, *args)
    words = iter(out.split("\0"))
    renames = []  # each prints as `R<score>`, old name, new name; read in order, so a
    for word in words:  # file named like a score is never taken for one
        status = word.strip("\n")  # names stay verbatim; a status may follow a newline
        if status:
            if not re.fullmatch(r"R\d+", status):
                raise CannotCheck(f"git log --name-status: unexpected {status!r}")
            renames.append((next(words, ""), next(words, "")))
    found = list(paths)
    for old, new in renames:
        # pathspecs go to git one per line, and its reader drops a CR: refuse any
        if "\n" in old or "\r" in old:
            raise CannotCheck(f"renamed file name holds a line break: {old!r}")
        if _inside(new, tuple(found)) and old not in found:
            found.append(old)
    return tuple(found)


def _kit_commits(root: Path, since: str, paths: tuple) -> list[tuple[str, str]]:
    args = ("--no-merges", "--full-history", "--format=%H%x00%s")
    spec = "".join(f"{p}\n" for p in ("--", *paths))  # stdin: no argument-length limit
    stdin = spec.encode("utf-8", "surrogateescape")
    out = _git(root, "log", *args, "--stdin", f"{since}..HEAD", stdin=stdin)
    return [tuple(line.split("\0", 1)) for line in _lines(out)]


def _split_frontmatter(root: Path, rev: str, path: str):
    """(frontmatter lines, rest from the closing fence on) of a blob, else None."""
    try:
        lines = _git_bytes(root, "show", f"{rev}:{path}").split(b"\n")
    except CannotCheck:
        return None  # no such blob (added file, root commit)
    if not FENCE.fullmatch(lines[0]):
        return None
    for end in range(1, len(lines)):
        if FENCE.fullmatch(lines[end]):
            return lines[1:end], lines[end:]
    return None


def _version_only(root: Path, sha: str, path: str) -> bool:
    """Same body byte for byte; frontmatter differs only in `version:` values."""
    old = _split_frontmatter(root, f"{sha}^", path)
    new = _split_frontmatter(root, sha, path)
    if old is None or new is None or old[1] != new[1] or len(old[0]) != len(new[0]):
        return False
    pairs = [(a, b) for a, b in zip(old[0], new[0]) if a != b]
    # each a strict `version: 'X.Y.Z'` line on both sides, same indent and line ending
    found = [(VERSION_LINE.fullmatch(a), VERSION_LINE.fullmatch(b)) for a, b in pairs]
    return bool(pairs) and all(x and y and x.groups() == y.groups() for x, y in found)


def _is_exempt(root: Path, sha: str, checked: tuple = DEFAULT_PATHS) -> bool:
    """Only version and signature files; a CHANGELOG.md only beside its kit's own."""
    args = ("--no-commit-id", "-r", "--root", "--name-only", "-z")
    out = _git(root, "diff-tree", *args, sha)
    paths = [p for p in out.split("\0") if p and _inside(p, checked)]
    versioned, changelogs = set(), set()  # kit slugs
    for path in paths:
        if not path.startswith("kits/"):  # nothing else is a version file, and
            return False  # _kit_slug reads a kits/<slug> path only
        slug = _kit_slug(path)
        if VERSION_PATH.fullmatch(path):
            versioned.add(slug)
        elif KIT_MANIFEST.fullmatch(path) and _version_only(root, sha, path):
            versioned.add(slug)
        elif CHANGELOG_PATH.fullmatch(path):
            changelogs.add(slug)
        else:
            return False
    # no path, or a CHANGELOG.md without its own kit's version change: never exempt
    return bool(versioned) and changelogs <= versioned


def _kit_slug(path: str) -> str:
    """`kits/<slug>.sig` and `kits/<slug>/...` alike name the kit <slug>."""
    head = path.split("/")[1]
    return head.rsplit(".", 1)[0] if path.count("/") == 1 else head


def _quoted_alternate(path: str) -> str:
    """git splits alternates on the path separator unless the entry is C-quoted."""
    if os.pathsep not in path and not path.startswith('"'):
        return path
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _content_merges(root: Path, since: str, paths: tuple) -> list[tuple[str, str]]:
    """Merges whose kits/ differ from git's own merge of their two parents (a conflict
    fix, an evil merge, a hand-picked mix of sides); an octopus, any kits/ change.
    merge-tree writes objects, so they go to a temporary object directory (the
    repository's own as an alternate) that is removed on return: nothing persists."""
    out = _git(root, "log", "--merges", "--format=%H%x00%P%x00%s", f"{since}..HEAD")
    objects = _git(root, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    found = []
    with tempfile.TemporaryDirectory(prefix="release-coverage-") as scratch:
        alternates = [_quoted_alternate(objects.strip())]
        alternates += [os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES") or ""]
        env = {"GIT_OBJECT_DIRECTORY": scratch}
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = os.pathsep.join(
            filter(None, alternates)
        )
        for merge, parents, subject in (line.split("\0", 2) for line in _lines(out)):
            p = parents.split()
            auto = p[0]
            if len(p) == 2:  # exit 1 is a conflicted merge: its tree is still printed
                mt = ("merge-tree", "--write-tree", "--allow-unrelated-histories")
                tree = _git_bytes(root, *mt, *p, ok=(0, 1), env=env)
                auto = tree.split(b"\n", 1)[0].decode("ascii", "replace")
                if not FULL_SHA.fullmatch(auto):  # exit 1 without a tree is an error
                    raise CannotCheck(f"git merge-tree {merge[:12]}: no tree printed")
            diff = ("diff-tree", "-r", "--name-only", "-z", auto, merge)
            changed = _git(root, *diff, env=env).split("\0")
            if any(p and _inside(p, paths) for p in changed):
                found.append((merge, subject))
    return found


def _brought_by(root: Path, since: str) -> dict[str, str]:
    """sha -> subject of the first-parent merge whose side brought it (one walk)."""
    args = ("--first-parent", "--merges", "--reverse", "--format=%H%x00%P%x00%s")
    out = _git(root, "log", *args, f"{since}..HEAD")
    brought: dict[str, str] = {}
    for merge, parents, subject in (line.split("\0", 2) for line in _lines(out)):
        for sha in _git(root, "rev-list", f"{parents.split()[0]}..{merge}").split():
            if sha != merge:  # a merge never brings itself: its content is its own
                brought.setdefault(sha, subject)
    return brought


def _branch_id(subject: str | None, prefixes: set[str], form=MERGE_BRANCH):
    m = form.match(subject or "")
    if not m or not prefixes:
        return None
    alternation = "|".join(sorted(prefixes))  # prefixes are [A-Z]+ only
    pattern = rf"(?<![A-Za-z])({alternation})-(\d+[a-z]?)(?![a-z0-9])"
    ids = re.search(pattern, m.group(1) or m.group(2), re.IGNORECASE)
    return f"{ids.group(1).upper()}-{ids.group(2).lower()}" if ids else None


def _committed_records(root: Path, trail: str) -> set[str]:
    """Record file names committed at HEAD: the working tree cannot add coverage."""
    out = _git(root, "ls-tree", "-z", "--name-only", "HEAD", f"{trail}/")
    return {p.rsplit("/", 1)[-1] for p in out.split("\0") if p.endswith(".yaml")}


REVIEW_STAGES = ("S7_CRITICAL_REVIEW", "S5_ARCH_SEC_COMP_REVIEW", "S4_CODE_REVIEW")


def _stages(record: str, data: object) -> dict:
    """The review stages; a malformed S4 is not checked (exit 2), S5 and S7 only feed
    the NOTE, so a malformed one counts as absent."""
    data = {} if data is None else data
    stages = data.get("stages") if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(stages, dict | None):
        raise CannotCheck(f"{record}: unexpected shape above S4_CODE_REVIEW")
    found = {k: (stages or {}).get(k) or {} for k in REVIEW_STAGES}
    if not isinstance(found["S4_CODE_REVIEW"], dict):
        raise CannotCheck(f"{record}: S4_CODE_REVIEW is not a mapping")
    return {k: v if isinstance(v, dict) else {} for k, v in found.items()}


def _recorded(stage: dict) -> str | None:
    """The reviewed commit of a completed review with named reviewers, else None."""
    reviewed, people = stage.get("reviewed_commit"), stage.get("reviewers")
    reviewed = reviewed if isinstance(reviewed, str) else ""  # a YAML number is no sha
    named = isinstance(people, list) and people
    named = named and all(isinstance(p, str) and p.strip() for p in people)
    ok = stage.get("status") == "completed" and FULL_SHA.fullmatch(reviewed) and named
    return reviewed if ok else None


def _coverage(root: Path, trail: str, records: set, story: str | None):
    """(reason, latest reviewed commit): reason None when covered. Covered is what the
    pipeline validator records for a review: S4 completed, named reviewers, and a
    40-character reviewed_commit; the commit returned is the latest review stage's."""
    if story is None:
        return "no story id", None
    if f"{story}.yaml" not in records:
        return "no record", None
    record = f"{trail}/{story}.yaml"
    try:
        stages = _stages(record, yaml.safe_load(_git(root, "show", f"HEAD:{record}")))
    except yaml.YAMLError as exc:
        raise CannotCheck(f"{record} does not parse: {exc}") from exc
    if stages["S4_CODE_REVIEW"].get("status") != "completed":
        return "S4 not completed", None
    if _recorded(stages["S4_CODE_REVIEW"]) is None:
        return "S4 not recorded", None
    return None, next(r for k in REVIEW_STAGES if (r := _recorded(stages[k])))


def find_uncovered(
    root: Path, since: str, notes: list | None = None, paths: tuple = DEFAULT_PATHS
) -> list:
    """(sha, reason, subject): listed non-merge commits, then listed content merges."""
    paths = _with_earlier_names(root, tuple(paths))
    try:
        trail_dir = (_docs_root(root) / TRAIL_REL).resolve()
        trail = trail_dir.relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise CannotCheck(f"{DOCS_ROOT_ENV} is outside the repository {root}") from exc
    records = _committed_records(root, trail)
    prefixes = {n.split("-", 1)[0] for n in records if re.match(r"^[A-Z]+-", n)}
    kit = _kit_commits(root, since, paths)
    commits = [(*c, None) for c in kit if not _is_exempt(root, c[0], paths)]
    merges = [(*m, m[1]) for m in _content_merges(root, since, paths)]
    listed, brought = [], None
    for sha, subject, own_merge in commits + merges:
        scope = SCOPE_ID.match(subject)
        target = _branch_id(own_merge, prefixes, MERGE_TARGET)
        story = scope.group(1) if scope else target
        if story is None:  # a real merge's own branch, else the merge that brought it
            brought = _brought_by(root, since) if brought is None else brought
            story = _branch_id(brought.get(sha), prefixes)
        reason, reviewed = _coverage(root, trail, records, story)
        if reason:
            listed.append((sha, reason, subject))
        elif notes is not None and own_merge is None:
            _note_late(root, sha, story, reviewed, notes)
    return listed


def _note_late(root: Path, sha: str, story: str, reviewed: str, notes: list) -> None:
    """R1 made visible, never a gate: a covered commit made after the reviewed one."""
    inside = _is_ancestor(root, sha, reviewed)
    if not inside:
        where = "after" if inside is False else "unknown against"
        notes.append(f"{sha[:12]} covered by {story}, {where} its reviewed commit")


def _check_paths(root: Path, paths: list[str]) -> tuple:
    """Repository-relative paths in HEAD's tree only, spelled as git prints them: a
    path that matches nothing (a typo, a whole list passed unsplit as one argument, a
    file given as a folder) would check nothing, and `_inside` compares text, so
    `./kits` or `kits//x` (which git would normalise) must not pass either."""
    for path in paths:
        parts = path.rstrip("/").split("/")
        if path.startswith(("/", "-", "\\")) or {"", ".", ".."} & set(parts):
            raise CannotCheck(f"--paths {path!r}: not a repository-relative path")
        if any(c.isspace() or not c.isprintable() for c in path):
            raise CannotCheck(f"--paths {path!r}: whitespace (was the list split?)")
        kind = _tree_entry(root, path.rstrip("/"))
        if kind is None:
            raise CannotCheck(f"--paths {path!r}: not in HEAD's tree")
        if path.endswith("/") and kind != "tree":
            raise CannotCheck(f"--paths {path!r}: a file given as a folder")
    return tuple(paths)


def _tree_entry(root: Path, path: str) -> str | None:
    """The type of HEAD's entry named exactly `path`, byte for byte, else None: a
    spelling git would resolve to another name (macOS precomposes argv to NFC) must
    not pass, as the pathspec and `_inside` compare the text."""
    out = _git(root, "ls-tree", "-z", "HEAD", "--", path)
    for entry in out.split("\0"):
        meta, _, name = entry.partition("\t")
        if name == path:
            return meta.split(" ")[1]  # `<mode> <type> <object>`
    return None


def _resolve_accepts(root: Path, accepts: list[str], listed: set[str]) -> set[str]:
    resolved = set()
    for raw in accepts:
        if not SHA.fullmatch(raw):
            raise CannotCheck(f"--accept {raw}: not a commit sha (7 to 40 hex digits)")
        try:
            sha = _git(root, "rev-parse", "--verify", f"{raw}^{{commit}}").strip()
        except CannotCheck as exc:
            raise CannotCheck(f"--accept {raw}: unknown commit") from exc
        if sha not in listed:
            print(f"NOTE: --accept {raw}: not listed, ignored", file=sys.stderr)
        else:
            resolved.add(sha)
    return resolved


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument("--since", help="tag to start from (default: nearest vX.Y.Z)")
    ap.add_argument("--accept", action="append", default=[], metavar="SHA")
    ap.add_argument("--paths", nargs="+", default=list(DEFAULT_PATHS), metavar="P")
    args, notes = ap.parse_args(argv), []
    try:
        root = _find_repo_root(args.root)
        since = args.since or _last_tag(root)
        paths = _check_paths(root, args.paths)
        listed = find_uncovered(root, _since_tag(root, since), notes, paths)
        accepted = _resolve_accepts(root, args.accept, {s for s, _, _ in listed})
    except Exception as exc:  # CannotCheck, or an unforeseen input: never 0/1 unchecked
        why = exc if isinstance(exc, CannotCheck) else f"{type(exc).__name__}: {exc}"
        print(_shown(f"NOT CHECKED: {why}"), file=sys.stderr)
        return 2
    for note in notes:
        print(f"NOTE: {note}", file=sys.stderr)
    for sha, reason, subject in listed:
        mark = "accepted" if sha in accepted else reason
        print(f"{sha}  {mark:<16}  {_shown(subject)}")  # full sha: the tag records it
    open_ = [s for s, _, _ in listed if s not in accepted]
    counts = f"{len(listed)} listed, {len(accepted)} accepted, {len(open_)} open"
    noun = "path" if len(paths) == 1 else "paths"
    print(_shown(f"{since}..HEAD, {len(paths)} {noun}: {counts}"))
    return 1 if open_ else 0


def _shown(text: str) -> str:
    """Printable ASCII only: a console in any encoding prints it, never exits 1."""
    text = "".join(c if c.isprintable() else "?" for c in text)
    return text.encode("ascii", "backslashreplace").decode("ascii")


if __name__ == "__main__":
    sys.exit(main())
