---
description: 'Release COPPER: bump the version tracks, land the release by PR, tag
  the merge commit, then publish the plugins'
---

# /cu:version-bump

Release the framework at: **$ARGUMENTS** (one of `major` | `minor` | `patch` | `X.Y.Z`).

A release is one checked procedure: the version tracks agree, the release lands by pull request, the
merge commit is tagged, and the plugins are published only after a check of what publishing would
change. The version lives in four spots (the tracks): `pyproject.toml` (which
`uv run python -m deploy --version` reads), the README badge, the README footer and
`kits/core/VERSION` (the core plugin's version, which every kit plugin pins). A backing script
rewrites them; you (the agent) write the CHANGELOG prose; every outward step stops for the user's
approval.

> **Git safety**: never push to `main`, never force-push, never bypass a hook. Each outward step
> stops for an explicit go-ahead: one approval covers the release commit, the release-branch push
> and the PR (Phase 4); the merge, the tag push and the plugin push each need their own. Merging
> needs the user's explicit approval.

---

## Inputs

- `$ARGUMENTS`: `major`, `minor`, `patch`, or an explicit `X.Y.Z`. Empty: ask which, and stop.

## Phase 0: Pre-flight

1. **Clean tree on an updated `main`**: `git status --short` is empty; `git checkout main` and
   `git pull --ff-only`. Unrelated changes: surface them and stop. Then
   `uv run python -m deploy.regenerate`, so the generated tree holds this commit's scripts (steps 2
   and 3 run them from there); non-zero: stop and report.
2. **Tracks**: `uv run python ${CLAUDE_PLUGIN_ROOT}/skills/framework-authoring/scripts/bump-version.py --check`.
   Exit 0: they agree. Exit 1: they differ, and the script refuses `major`, `minor` and `patch`; ask
   the user for an explicit `X.Y.Z` greater than every value shown.
3. **Reviewed shipped changes (TD-219, TD-220)**: when `deploy/plugin/` exists, run in ONE bash
   command (a variable does not survive into a later shell call):

   ```bash
   PATHS=$(uv run python -m deploy.plugin shipped-paths) \
     && uv run python ${CLAUDE_PLUGIN_ROOT}/skills/framework-authoring/scripts/release-coverage.py --paths $PATHS
   ```

   `shipped-paths` lists `kits/`, `deploy/plugin/assets/` and every `deploy/` module the plugin CLI
   imports (build and publish among them) (it refuses uncommitted changes under `deploy/`, so the
   list describes `HEAD`); when it fails, `&&` stops before the check: stop and report why, and
   never fall back to `kits/` alone. `$PATHS` stays unquoted, so bash splits it into one argument
   per path; the script refuses a path holding whitespace or absent from `HEAD` (exit 2), so an
   unsplit list cannot pass as checked. The summary's last line names the path count: it must equal
   the number of lines `shipped-paths` printed (a narrower hand-typed `--paths` checks less: rerun
   the one command). A file renamed into a checked path, before or since the tag, is checked under
   its earlier names too (on any branch; a rename git detects, 50% similar), and a file later
   re-created under an old name is listed too. Without `deploy/plugin/`, run `release-coverage.py`
   with no `--paths` (it checks `kits/`). The script lists each commit since the nearest annotated
   `vX.Y.Z` tag that changes those paths (a merge too, when they differ from git's own merge of its
   parents) and that no pipeline record covers (no story id in the `type(ID):` scope or the merge
   branch, no record, `S4_CODE_REVIEW` not `completed`, or completed without the named reviewers and
   `reviewed_commit` the pipeline validator records); version and signature commits are exempt, a
   kit's `CHANGELOG.md` only beside that kit's own, and a commit that also changes a checked file
   outside `kits/` never is. A `NOTE` on stderr names a covered commit made after its story's latest
   reviewed commit: shown, never gating. Records are read as committed at `HEAD`. Coverage is per
   story: a commit scoped to a reviewed story counts as covered even if that review did not read it.
   Exit 0: go on. Exit 1: show the list and stop; the release waits unless the user accepts each
   listed commit by its sha (a review clears only a commit listed `no record`, `S4 not completed` or
   `S4 not recorded`, once its record is merged to `main`; a `no story id` commit is accepted or the
   release waits). Rerun the same one command with one `--accept <sha>` per accepted commit until it
   exits 0, and keep the accepted shas (the full 40 characters the script prints) and reasons for
   the release PR body (Phase 4). Exit 2: not checked; stop and report why.

4. **Published `cu`**: `uv run python -m deploy.plugin check --remote` (it clones every marketplace
   into a temporary folder with the user's existing git credentials, Decision Q8; never ask for a
   token). Each row reads plugin, marketplace, built version, published version, verdict; read the
   published version (the fourth column) on the `cu` row: the new version must be above it as well
   as above every track (a marketplace can be ahead of the tracks, the 4.1.0 trap). If the requested
   bump does not get there, ask the user for an explicit `X.Y.Z` that does. Exit 2: not checked;
   stop and report why. Other rows are dealt with in Phase 3.
5. **Release date**: today, `YYYY-MM-DD`.
6. **Release branch**: `git checkout -b release/vX.Y.Z`.

## Phase 1: Mechanical bump (script)

```bash
uv run python ${CLAUDE_PLUGIN_ROOT}/skills/framework-authoring/scripts/bump-version.py BUMP --date YYYY-MM-DD --dry-run
```

Show the planned edits (each track's old and new value, and the README zip examples). Then run it
without `--dry-run`. The script writes nothing and exits 2 when a track spot is missing or appears
more than once, the new version is not above every track, or the date is not `YYYY-MM-DD`: fix the
cause, never edit around it. Then `uv lock --offline`: `uv.lock` records the project's own version,
and the next `uv run` would rewrite it outside the release commit; only its `copper-harness` version
line changes (anything else: stop and report). If the offline lock fails (metadata not in the
cache), run `uv lock` only with the user's approval, then apply the same diff check.

## Phase 2: CHANGELOG prose (agent judgement)

In the root `CHANGELOG.md` (Keep a Changelog), turn `## [Unreleased]` into
`## [X.Y.Z] - YYYY-MM-DD`, keeping its entries: one lead paragraph, then `### Added`, `### Changed`,
`### Fixed`, `### Notes` as needed; plain hyphens only. Above it, leave an empty `## [Unreleased]`
with its fold note, so nothing released stays stranded under it. Per-file history lives in each
kit's `CHANGELOG.md` (US-339): there is no `AGENTS.md` changelog. Choose the level honestly: MAJOR
breaks a contract, MINOR adds a capability, PATCH fixes.

## Phase 3: Validate

1. `uv run python ${CLAUDE_PLUGIN_ROOT}/skills/framework-authoring/scripts/bump-version.py --check` exits 0 at
   the new version.
2. **Plugins, before anything is tagged**: `uv run python -m deploy.plugin check --remote`. A
   warning that the tree has uncommitted changes is expected here. Exit 2: not checked; stop and
   report why. Exit 0 with `cu` reading `will publish`: go on. A `cu` row reading anything else (the
   marketplace moved since Phase 0): stop; restart at Phase 1 with an explicit `X.Y.Z` above it,
   after `git branch -m release/v<new>` and renaming the `## [<old>]` CHANGELOG heading to
   `## [<new>]`. Exit 1, by verdict:
   - `changed under a published version` on a kit: bump it in this release. First
     `uv run python -m deploy.kit bump <slug> patch --cascade --dry-run` lists the dependents whose
     pins it repoints; each of those changes too. Then run
     `uv run python -m deploy.kit bump <slug> patch --cascade` for the kit and once for each listed
     dependent, a dependency before its dependents (a kit reached twice is bumped once). Then the
     user re-signs them all once, with `! uv run python -m deploy.kit.sign_kits` or in a separate
     terminal (an agent never reads or uses the custody key). Then
     `uv run python -m deploy.kit.sign_kits --check` and run this check again.
   - `lower than published` on a kit: published content is missing from this source (a publish from
     an unmerged branch, for example), and a patch bump can stay below it. Stop and report where
     that version came from. Only on the user's decision, bump to an explicit version above it,
     `uv run python -m deploy.kit bump <slug> X.Y.Z --cascade`, then re-sign as above.
   - `published, not built`, `deprecated, still needed`, `deprecated, last of its marketplace`: stop
     and report; each needs its own change (a deprecation release, the dependant changed, or a
     marketplace emptied by hand) before this release.

## Phase 4: Release PR (GATE 1)

Stage exactly the release files: `pyproject.toml`, `README.md`, `kits/core/VERSION`, `uv.lock`,
`CHANGELOG.md`, and for each kit bumped in Phase 3 `kits/<slug>/cu:kit.md`, `kits/<slug>/CHANGELOG.md`
and its signature `kits/<slug>.sig`, plus `kits/<slug>.files` and `kits/publishers.allowlist.json`
if the re-sign changed them. Show the staged diff and check `git status --short` shows nothing else;
stop for approval (it covers the commit, the push and the PR). Then commit
(`chore(release): bump framework to vX.Y.Z`) and run `uv run python -m deploy.kit.sign_kits --check`
on the commit: the commit hook formats Markdown, and a signed file it changed no longer verifies. On
failure, stop: the user re-signs, the commit is amended, `sign_kits --check` runs again, and
`git show --stat HEAD` is shown for a fresh approval before anything is pushed. Then run
`npm run ci:local` on that commit: only exit 0 is a pass (exit 2: it could not check the commit, for
example a file is not committed). On anything else, stop and report, push nothing. A mistake in the
release files alone: correct it, run Phase 3 again, amend the commit, then `sign_kits --check`, a
fresh approval and the battery again. Any other fix never goes into the release commit (no review
covers it, and Phase 5 refuses it for a shipped file): it goes through its own PR, and the release
starts again at Phase 0, once the user agrees to delete the unpushed release branch. Push the
release branch (`git push -u origin release/vX.Y.Z`) and open the PR with the battery result and the
Phase 0 acceptances (sha and reason each) in its body (`/cu:mr-create`). Ask for the merge only once
the PR's checks are green; merge only on the user's explicit approval, as a merge commit, on the
platform.

## Phase 5: Tag the merge commit (GATE 2)

1. Read the release PR's merge commit from the platform, for example
   `MERGE_SHA=$(gh pr view <n> --json mergeCommit -q .mergeCommit.oid)` (40 characters). A host
   whose shell keeps no variables between calls (Claude Code's Bash tool) sets `MERGE_SHA=<the sha>`
   at the start of each later command, or pastes the SHA in its place; an empty value fails closed.
   `git checkout main && git pull --ff-only`, then
   `git merge-base --is-ancestor "$MERGE_SHA" origin/main`; a non-zero exit: stop and report.
2. `git checkout "$MERGE_SHA"` (detached), then `uv run python -m deploy.regenerate` (the generated
   tree is not part of the checkout; non-zero: stop, nothing is tagged). There,
   `uv run python ${CLAUDE_PLUGIN_ROOT}/skills/framework-authoring/scripts/bump-version.py --check` exits 0 at
   `X.Y.Z`, and `uv run python -m deploy.plugin check --remote` exits 0 with `cu` at `will publish`
   and no WARNING. These are the bytes the tag names: a PR merged before the release can have
   changed a kit since Phase 3. Anything else: stop and report; nothing is tagged. `main` then holds
   an untagged `X.Y.Z`: fix the cause in a follow-up PR (a kit bump and re-sign, as in Phase 3),
   leaving the tracks at `X.Y.Z`, and run this phase again on that PR's merge commit.
3. Still at `$MERGE_SHA`, run the check as in Phase 0 step 3, in one bash command
   (`PATHS=$(uv run python -m deploy.plugin shipped-paths) && ... release-coverage.py --paths $PATHS`
   when `deploy/plugin/` exists; a failing `shipped-paths`: stop, tag nothing, and never fall back
   to `kits/` alone; the summary's path count equals the lines `shipped-paths` printed), with one
   `--accept <sha>` for each commit the release PR body accepted (a sha no longer listed, because
   its story was reviewed since, is noted and ignored). Exit 0: go on. Exit 1: a commit is listed
   for the first time: one merged after Phase 0, or the release commit itself when it changed a file
   that is not a version or signature file (`kits/publishers.allowlist.json` after a re-sign, for
   example), or a merge of `main` into `release/vX.Y.Z` that resolved a conflict in a checked path.
   Show it and stop; nothing is tagged unless the user accepts it by sha. Then rerun the same one
   command with its `--accept <sha>` added until the script exits 0, and keep its sha and reason for
   the tag message (step 4). If the user does not accept it, nothing is tagged. Only a commit listed
   `no record`, `S4 not completed` or `S4 not recorded` can be cleared: its story goes through the
   pipeline to a completed S4, the record lands on `main` by a follow-up PR (tracks left at
   `X.Y.Z`), and this phase runs again on that PR's merge commit, as in step 2. A commit listed
   `no story id` (the release commit included) never becomes covered, and a revert does not remove
   it from the range: it is accepted by sha, or `X.Y.Z` is not tagged. Not tagged, the release stops
   there: `main` keeps an untagged `X.Y.Z`, nothing is published, and the commit stays listed until
   a later release accepts it by sha; report this and stop. When the script exits 2, nothing was
   checked: stop, report why, and tag nothing.
4. Show the tag name and `$MERGE_SHA`; stop for approval. Then tag that commit, never an implicit
   HEAD (another PR may have merged after the release):

```bash
git tag -a vX.Y.Z -m "COPPER vX.Y.Z - <summary>" "$MERGE_SHA"
```

Every accepted commit, the release PR body's (Phase 0) and step 3's alike, adds a
`-m "Accepted without a pipeline record: <40-character sha> <reason>"`, so the tag is the one
durable record of the acceptances (the PR body stays editable after the merge). Then check the local
tag, before anything is pushed: `git cat-file -p vX.Y.Z` shows every accepted 40-character sha, and
`git rev-parse vX.Y.Z^{commit}` equals `$MERGE_SHA`. One missing or wrong: confirm
`git ls-remote --tags origin vX.Y.Z` prints nothing (the tag was never pushed), then
`git tag -d vX.Y.Z` (local only), tag again with all the lines, check again. Only then push the tag,
never a branch:

```bash
git push origin refs/tags/vX.Y.Z
```

A tag already pushed without an acceptance line: stop and report it; never delete or force-push a
remote tag (a correction is a new release).

## Phase 6: Plugins (GATE 3)

Run from the tag: `git checkout vX.Y.Z` (detached at the released commit), so the source each
publish records is the released commit and `drift` can rebuild it; `git checkout main` when done.
The scratch root is outside the repository (publish refuses one inside it).

1. **Clone** every marketplace repository into a new folder, `<scratch>/mk`, which must not exist
   yet. Each repository must already exist, a new tier's too (created by hand, private unless the
   tier is public): one that is missing stops the clone for every tier (the private ones use the
   user's existing git credentials; never ask for a token):

   ```bash
   uv run python -c "from pathlib import Path; from deploy.plugin.drift import clone_remotes; clone_remotes(Path('<scratch>/mk'))"
   ```

2. **Check**: `uv run python -m deploy.plugin check --from <scratch>/mk`. One row per plugin: built
   version, published version, verdict. This is the final gate, on the clone publish will write;
   Phase 5 checked the tagged commit. Exit 1, or any WARNING, means something moved since then: stop
   and report, publish nothing, and fix it in a new release (the remedies are Phase 3 step 2's).
   Exit 2: not checked; stop and report why (a tier with no marketplace yet, a vendor's first
   plugin, is always "not checked": its repository is created by hand first). The check covers
   versions, content and retirements, not publish's tier, closed-IP or pin checks, which publish
   still runs.
3. **Publish**: `uv run python -m deploy.plugin publish --to <scratch>/mk`. It commits and tags in
   the local clones only. Show the per-plugin version table (the `check` rows marked
   `will publish`).
4. **Push** (stop for approval): `uv run python -m deploy.plugin push --from <scratch>/mk`.
5. **Drift**: `uv run python -m deploy.plugin drift --remote` exits 0.

A clone or push that fails for credentials is reported as not done; the user runs that step with
`! <command>`.

## Phase 7: Report

The old and new version, the release PR and its merge commit, the tag, the plugins published (name,
marketplace, version), the drift result, and any step not done with its reason.

---

## Example usage

```bash
/cu:version-bump patch # 4.2.0 -> 4.2.1 (fixes only)
/cu:version-bump minor # 4.2.0 -> 4.3.0 (new capability)
/cu:version-bump 5.0.0 # explicit, required when the tracks differ
```

## Cross-references

- **Script**: `${CLAUDE_PLUGIN_ROOT}/skills/framework-authoring/scripts/bump-version.py` (`--check`, the bump)
- **Battery gate**: `version tracks (TD-211)` in `deploy/local_ci.py`
- **Plugins**: `uv run python -m deploy.plugin check | publish | push | drift`
  (`deploy/plugin/README.md`)
- **Tests**: `tests/unit/test_bump_version.py`, `tests/deploy/test_plugin_check.py`
