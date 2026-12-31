---
description: Track and guide a hardened story delivery pipeline for COPPER work items
---

> **Documentation root (TD-178)**: paths below are written against the default `docs-copper/`. A
> project whose documentation lives elsewhere (for example `docs/`) is discovered automatically by
> the guard scripts, or pinned with `COPPER_DOCS_ROOT`. Read `docs-copper/` here as "the
> documentation root", not as a literal path.

# /cu:pipe

Track and guide the lean COPPER story delivery pipeline for: **$ARGUMENTS**

---

## Overview

This command is a **pure orchestrator** (v2.0.0) that manages a hardened delivery pipeline for
COPPER backlog stories. All substantive actions (review, quality gates, capture, closure) are
delegated to standalone commands. cu-pipe handles only YAML state management, stage advancement,
commit discipline, and the hard gate protocol.

**Migration from v1.x**: v2.0.0 is a breaking architectural change. The inline stage implementations
have been extracted into standalone commands. If you previously relied on cu-pipe performing reviews
inline, those reviews now happen via the delegated commands listed in the delegation table below.

State is stored in:

```text
docs-copper/roadmap/pipeline-audit-trail/<story-id>.yaml
```

Stage artefacts are stored in:

```text
docs-copper/roadmap/pipeline-audit-trail/artifacts/<story-id>-s<stage>-<type>.md
```

Any stage that produces a substantive deliverable (challenge log, implementation plan, review
findings, risk register, etc.) MUST write it to the `artifacts/` subfolder using the standardised
naming pattern. This ensures all pipeline deliverables are co-located and discoverable.

Pipeline stages:

```mermaid
flowchart LR
    S0[SELECT] --> S1[KICKOFF]
    S1 --> S2[PLAN]
    S2 --> S3[EXECUTE]
    S3 --> S4[CODE REVIEW]
    S4 --> S5[ARCH SEC COMP REVIEW]
    S5 --> S6[TEST QUALITY VERIFY]
    S6 --> S7[CRITICAL REVIEW]
    S7 --> S8[CAPTURE]
    S8 --> S9[CLOSE]
    S9 --> S10[MERGE]
```

---

## Delegation Reference Table

| Stage | Delegated Command(s)                                       | Expected Inputs                  | Expected Outputs                                                    | Artefact Path                                                      | Verification Method                                              |
| ----- | ---------------------------------------------------------- | -------------------------------- | ------------------------------------------------------------------- | ------------------------------------------------------------------ | ---------------------------------------------------------------- |
| S1    | `/cu:story-kickoff`                                        | Story ID, review profile         | Challenge log table, implementation plan, risk register             | `pipeline-audit-trail/artifacts/<id>-s1-kickoff.md`                | Challenge log has >= profile minimum entries; story file changed |
| S2    | Agent produces inline                                      | S1 challenge log, story ACs      | Implementation plan with alternatives and "what could go wrong"     | `pipeline-audit-trail/artifacts/<id>-s2-plan.md`                   | At least one alternative considered; risk section present        |
| S4    | `/cu:quality-review`                                       | Fresh-context inputs (Phase 4.7) | Structured findings table, PASS/FAIL status                         | (optional: `artifacts/<id>-s4-review.md` for significant findings) | `**Overall Status**:` line parsed                                |
| S5    | `/cu:arch-review`                                          | Fresh-context inputs (Phase 4.7) | Structured findings table, risk register, PASS/FAIL status          | (optional: `artifacts/<id>-s5-review.md` for significant findings) | `**Overall Status**:` line parsed; risk register present         |
| S6    | `/cu:qa-gate`                                              | Change surface, file list        | `quality_gates.status: pass\|fail`, verified_claims with exit codes | (none - evidence captured in YAML)                                 | Exit code 0 on all gates; verified_claims recorded               |
| S7    | `/cu:dod-verify`                                           | Fresh-context inputs (Phase 4.7) | PASS/FAIL/SKIP/WARN per criterion                                   | (none - evidence captured in YAML)                                 | All criteria have definitive status                              |
| S8    | `/cu:dev-journal` + `/cu:memory-update` + `/cu:readme-update` | Story context, change summary    | Journal file artifact, memory-bank updates, README file updates     | `docs-copper/dev-journal/YYYY/MM/YYYY-MM-DD-<slug>.md`             | Files exist on disk; closure_checks show pass                    |
| S9    | `/cu:story-update` + `/cu:readme-update`                   | Story ID, review outcomes        | Close docs committed; README updates; story stays In Progress       | (none - evidence captured in YAML)                                 | Close docs committed; story still In Progress (Done at merge)    |
| S10   | `/cu:mr-create` + `/cu:kanban` (post-merge)                | Branch, review outcomes          | MR URL, user confirms merge, then story Done + card DONE            | (none - MR is the deliverable)                                     | `pr_url`, `merge_approval` recorded; story Done; card in DONE    |

---

## Command Forms

```text
/cu:pipe init <story-id>
/cu:pipe status [story-id]
/cu:pipe next [story-id]
/cu:pipe complete [story-id]
/cu:pipe force <stage> "<reason>" [story-id]
/cu:pipe reopen <stage> "<reason>" [story-id]
```

---

## Phase 1: Parse Intent and Resolve Story

1. Parse `$ARGUMENTS` into: `init` | `status` | `next` | `complete` | `force` | `reopen`
2. Resolve story ID: (a) explicit in args, (b) branch pattern `feature/us-123-...`, (c) ask user
3. Validate story file exists under `docs-copper/roadmap/backlog/`

---

## Phase 2: Ensure Pipeline Location Exists

1. Ensure `docs-copper/roadmap/pipeline-audit-trail/` exists
2. Use `<story-id>.yaml` as state filename

---

## Phase 3: State Model

### YAML Shape

```yaml
schema_version: 2
state_writer: pipeline-validator
story_id: US-123
story_path: docs-copper/roadmap/backlog/US-123-slug.md
feature_branch: ''
review_profile: standard
change_surface:
  code: false
  docs: true
  tests: false
  architecture: true
  security_sensitive: false
  compliance_sensitive: false
current_stage: S0_SELECT
status: active
status_reason: ''
initiated_at: '2026-05-07T00:00:00Z'
completed_at: ''
stages:
  S0_SELECT: { status: pending, completed_at: '', reviewers: [], evidence: [], commit: '' }
  S1_KICKOFF: { status: pending, completed_at: '', reviewers: [], evidence: [], commit: '' }
  S2_PLAN: { status: pending, completed_at: '', reviewers: [], evidence: [], commit: '' }
  S3_EXECUTE: { status: pending, completed_at: '', reviewers: [], evidence: [], commit: '' }
  S4_CODE_REVIEW: { status: pending, completed_at: '', reviewers: [], evidence: [], commit: '' }
  S5_ARCH_SEC_COMP_REVIEW:
    { status: pending, completed_at: '', reviewers: [], evidence: [], commit: '' }
  S6_TEST_QUALITY_VERIFY:
    { status: pending, completed_at: '', reviewers: [], evidence: [], commit: '' }
  S7_CRITICAL_REVIEW: { status: pending, completed_at: '', reviewers: [], evidence: [], commit: '' }
  S8_CAPTURE: { status: pending, completed_at: '', reviewers: [], evidence: [], commit: '' }
  S9_CLOSE: { status: pending, completed_at: '', evidence: [], commit: '' }
  S10_MERGE: { status: pending, completed_at: '', evidence: [], commit: '' }
closure_checks:
  backlog_status: { status: pending, reason: '' }
  board_status: { status: pending, reason: '' }
  dev_journal: { status: pending, reason: '' }
  memory_bank: { status: pending, reason: '' }
  readme_review: { status: pending, reason: '' }
  commit_evidence: { status: pending, reason: '' }
  pr_readiness: { status: pending, reason: '' }
  pr_creation:
    { status: pending, reason: 'Created at S10 after all close docs committed and pushed' }
  deliverables_resolved: { status: pending, reason: '' }
  dod_verified: { status: pending, reason: '' }
quality_gates:
  lint: { status: pending, evidence: '' }
  unit_tests: { status: pending, evidence: '' }
  integration_tests: { status: pending, evidence: '' }
  functional_tests: { status: pending, evidence: '' }
  docs_quality: { status: pending, evidence: '' }
  validators: { status: pending, evidence: '' }
verified_claims: []
pr_readiness:
  { status: pending, branch: '', branch_clean: false, ready_for_pr: false, evidence: [] }
bypasses: []
notes: ''
```

`init` writes this record; never create it by hand.

### Who Writes What (US-400, ADR-058)

| Fields                                                                                                                                                                            | Written by                                         |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| Stage `status`, `completed_at`, `commit`, `attempts`, `stamp`, S0's `story_digest`; `current_stage`; top-level `status` and `completed_at`; `bypasses`; `reopens`; `state_writer` | the verbs `init`, `complete`, `force` and `reopen` |
| Stage `evidence`, `reviewers`, `reviewed_commit`, S6's `test_run`, the S10 fields; `closure_checks`; `quality_gates`; `verified_claims`; `pr_readiness`; `notes`                  | the agent                                          |

`reopen` also touches the second row: it clears each reopened stage's `reviewed_commit`, `test_run`
and `battery_commit`, and puts back to `pending` every `quality_gates.*.status` (from S6 or an
earlier stage) and `closure_checks.*.status` (from S8 or an earlier stage).

Never edit a field of the first row by hand. Each stage a verb writes carries a `stamp`, and the
audit fails a stage that no longer matches it, a bypassed or reopened stage without its record, and
an open stage that holds a status, time or commit. A verb refuses to build on such a record: undo
the edit first. Never type a stage's `commit`: pass `--commit`, which checks it. The stamp catches
an accidental hand edit; anyone can compute it, so it is not a defence against a deliberate one. The
one exception is an abandoned story: no verb sets `abandoned`, so set the top-level `status` and
`status_reason` by hand.

### YAML Formatting Convention

The template above uses **flow style** (single-line) for the initial scaffold. When populating
evidence during pipeline execution, always expand to **block style** (multi-line) for readability:

```yaml
# BAD: flow style (hard to read in diffs and editors)
S0_SELECT: { status: completed, evidence: ['Created branch', 'Updated story'], commit: 'abc123' }

# GOOD: block style (readable, diff-friendly)
S0_SELECT:
  status: completed
  completed_at: '2026-05-14T10:00:00Z'
  evidence:
    - 'Created branch'
    - 'Updated story'
  commit: 'abc123'
```

Apply block style to: `stages.*`, `closure_checks.*`, `quality_gates.*`, `verified_claims`, and
`pr_readiness`. This matches the convention established by US-131 onwards.

### Status Enums (Two Levels)

The pipeline uses **two separate status enums** that MUST NOT be conflated:

**1. Pipeline Top-Level Status** (`status` field at YAML root):

`active` | `completed` | `abandoned`

| Value       | Meaning                                       | Transition                |
| ----------- | --------------------------------------------- | ------------------------- |
| `active`    | Story is in progress through the pipeline     | Initial state at `init`   |
| `completed` | All 11 stages done, S10 MERGE succeeded       | Set by Phase 5 `complete` |
| `abandoned` | Story dropped without completing the pipeline | Set by user disposition   |

**Critical rule**: Top-level status becomes `completed` only after S10 MERGE, not S9 CLOSE.

**2. Stage-Level Status** (each `stages.SX_*.status` field):

`pending` | `in_progress` | `completed` | `blocked` | `bypassed` | `abandoned`

| Value         | Meaning                                      | Used For           |
| ------------- | -------------------------------------------- | ------------------ |
| `pending`     | Stage not yet started                        | Initial state      |
| `in_progress` | Stage currently being executed               | Older records only |
| `completed`   | Stage finished with verified evidence        | Done stage         |
| `blocked`     | Stage cannot proceed (dependency/decision)   | Older records only |
| `bypassed`    | Stage skipped with recorded justification    | Soft gate skip     |
| `abandoned`   | Stage abandoned (story dropped mid-pipeline) | Older records only |

The verbs write only `pending`, `completed` and `bypassed`. The stage under way is the one
`current_stage` names; a stage that waits stays `pending`, and its evidence says what it waits for.

**3. Story Frontmatter Status** (in the Markdown story file under `docs-copper/roadmap/backlog/`):

The canonical story-lifecycle set , defined ONCE in `tools/status-vocabulary.json` and loaded by
both `pipeline_validator.py` and `user-story-validator.py` (TD-171 AC3):

`Draft` | `Ready` | `In Progress` | `Done` | `Blocked` | `Cancelled`

| Value         | Meaning                          | Pipeline Mapping                      |
| ------------- | -------------------------------- | ------------------------------------- |
| `Draft`       | Story not yet groomed            | No pipeline record                    |
| `Ready`       | Groomed, actionable, not started | No pipeline record (or parked pre-S1) |
| `In Progress` | Story being worked on            | Pipeline `active`                     |
| `Done`        | Story fully delivered and merged | Pipeline `completed`                  |
| `Blocked`     | Story cannot proceed             | Pipeline `active`, stage `pending`    |
| `Cancelled`   | Story dropped                    | Pipeline `abandoned` (if one exists)  |

**Cross-Reference Consistency Rule**: When the pipeline top-level status is `completed`, the story
frontmatter status MUST be `Done`. When the story frontmatter is `Done`, the pipeline top-level
status MUST be `completed` (records quarantined as `schema_version: 1` are exempt , they are legacy
histories, skipped and counted by the audit). Violations are caught by TWO independent mechanisms:
`tests/regression/test_pipeline_status_consistency.py` (self-contained corpus test in the pytest
suite) and the `pipeline-validator audit` gate line in `deploy/local_ci.py`, mirrored in
`.github/workflows/quality.yml` (TD-171 AC5).

### Bypass Record

```yaml
bypasses:
  - stage: S5_ARCH_SEC_COMP_REVIEW
    reason: 'Docs-only release path accepted'
    risk_accepted: 'Lightweight review performed'
    approved_by: 'Maintainer'
    timestamp: '2026-05-07T00:00:00Z'
```

### Verified Claim Shape

```yaml
verified_claims:
  - claim: 'Framework pytest suite passes'
    command: 'uv run pytest tests/ --tb=short -q'
    expected: 'exit_code=0'
    actual: 'exit_code=0'
    exit_code: 0
    scope: 'framework'
    category: 'test_suite'
```

Required fields: `claim`, `command`, `expected`, `actual`, `exit_code`, `scope`, `category`.

---

## Phase 4: Stage Definitions

| Stage | Purpose                                     | Evidence Expectation                                                                                                                                                       |
| ----- | ------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| S0    | Confirm story, create branch, create YAML   | branch created, story status In Progress, Kanban TODO -> DOING                                                                                                             |
| S1    | Critically refine scope, ACs, dependencies  | challenge log (per profile minimum), story file updated; `cu:grilling` decisions in `## Decisions` (or "no open grey areas"; unattended: open questions in the log)           |
| S2    | Define execution approach with alternatives | implementation plan with alternatives and "what could go wrong"                                                                                                            |
| S3    | Produce working artefacts                   | changed files linked to story intent, AC self-review                                                                                                                       |
| S4    | Formal code/content review                  | `/cu:quality-review` output with PASS/FAIL status (fresh-context review, Phase 4.7)                                                                                        |
| S5    | Architecture, security, compliance review   | `/cu:arch-review` findings and risk register (fresh-context review, Phase 4.7); full audit (`cu:security-audit`) for a security-sensitive story, else the trust-boundary line |
| S6    | Test and quality verification               | `/cu:qa-gate` output with verified_claims and exit codes                                                                                                                   |
| S7    | Critical readiness review                   | `/cu:dod-verify` output (fresh-context review, Phase 4.7), challenge log, perspectives                                                                                     |
| S8    | Capture continuity and narrative            | dev-journal + memory-bank + readme-update executed                                                                                                                         |
| S9    | Close internal bookkeeping                  | close docs committed (no push yet); story stays In Progress                                                                                                                |
| S10   | Push, create MR, await merge, then close    | push, MR created, user confirms merge; POST-MERGE story -> Done + card -> DONE                                                                                             |

---

## Phase 4.1: Critical Thinking Protocol

Before advancing any stage from S1 onward, answer these four mandatory questions:

1. **Challenge**: What assumption am I making that could be wrong?
2. **Sceptic**: What would a reasonable sceptic say?
3. **Gap**: What am I not seeing?
4. **Downstream**: If this is wrong, what breaks?

### Challenge Log Format

```markdown
| #   | Aspect | Challenge             | Disposition              | Status                     |
| --- | ------ | --------------------- | ------------------------ | -------------------------- |
| 1   | Scope  | <question or concern> | <resolution or decision> | resolved / open / deferred |
```

### Minimum Entries by Profile

| Profile       | S1 minimum | S7 minimum                     |
| ------------- | ---------- | ------------------------------ |
| `lightweight` | 2          | 2 perspectives, 1 entry each   |
| `standard`    | 3          | 2 perspectives, 2 entries each |
| `hardened`    | 5          | 3 perspectives, 2 entries each |

### Anti-Patterns

- Confirmation bias, mechanical review, deferred criticality, vague evidence

---

## Phase 4.5: Story Document Maintenance

Pipeline commands (`init`, `complete`, `force`, `reopen`) are explicit permission to update the
story document and Kanban board via `/cu:story-update` and `/cu:kanban`.

> [!danger] No new story without the user's formal approval
>
> That permission covers **this story only**. The pipeline never creates a backlog story (any type)
> and never widens another story's scope on its own. A finding outside this story's scope, from any
> stage or reviewer, is recorded in the stage artefact and listed in the next report to the user
> under **Proposed stories**: a title, a one-line reason and a size. A story file is created only
> after the user formally approves that story by name; silence, a merge approval or an approval of
> another story is not approval. Without it, the finding stays in the artefact.

### Progress Update Checkpoints

| Stage | Progress Entry                                     |
| ----- | -------------------------------------------------- |
| S0    | Story selected, branch created, pipeline initiated |
| S1    | Scope refined, ACs reviewed, profile chosen        |
| S3    | Execution completed, artefacts produced            |
| S8    | Dev-journal, memory-bank, readme-update captured   |
| S9    | Close docs committed (status/board flip at merge)  |
| S10   | Pushed, MR created, merged; story Done, card DONE  |

Format: `> - **YYYY-MM-DD**: [SX_STAGE] One-line summary`

### Kanban Board Transitions

Delegate to `/cu:kanban`:

| Transition     | From    | To        | Character                                                      |
| -------------- | ------- | --------- | -------------------------------------------------------------- |
| Work started   | `TODO`  | `DOING`   | `- [ ]` -> `- [/]`                                             |
| Work merged    | `DOING` | `DONE`    | `- [/]` -> `- [x]` (post-merge, with the status flip , TD-173) |
| Work abandoned | `DOING` | `CARPARK` | `- [/]` -> `- [-]`                                             |

### Story Frontmatter Status

| Event               | `status`                                                        |
| ------------------- | --------------------------------------------------------------- |
| init (S0)           | `In Progress`                                                   |
| complete at S9      | `In Progress` (unchanged , close docs only)                     |
| **after the merge** | `Done`, together with top-level `status: completed` in the YAML |
| force abandon       | `Blocked`                                                       |

**A story is `Done` only when its pipeline is `completed`, which happens at or after the merge**
(TD-173). S9 commits the close documentation; it does not assert delivery. Setting `Done` at S9 was
unsatisfiable: `verify S9_CLOSE` demanded it while `audit` refuses `Done` whilst the pipeline is
active, and with S10 pending the pipeline cannot be `completed`. The status flip belongs in the
post-merge close: a `chore/<story-id>-close` branch cut from the updated `main`, one commit, its own
PR, merged only on a second explicit approval (TD-205; for example PRs #266 and #268).

---

## Phase 4.6: Commit Discipline

### Commit Checkpoint Stages

| Stage | Commit Message Pattern                               |
| ----- | ---------------------------------------------------- |
| S1    | `docs(<story-id>): complete S1 : <one-line summary>` |
| S3    | `docs(<story-id>): complete S3 : <one-line summary>` |
| S6    | `docs(<story-id>): complete S6 : <one-line summary>` |
| S9    | `docs(<story-id>): S9 close documentation`           |

### Commit Procedure

For each checkpoint stage:

1. Stage all changed files with `git add`
2. If no files changed: skip step 3 and pass, in step 4, the commit that already holds the work
3. Create commit: `git commit -m "docs(<story-id>): complete S<stage> : <summary>"`
4. Pass that commit to the verb: `complete <story-id> <stage> --commit <sha>`; without it, the verb
   refuses these four stages. The commit must hold the commits of the checkpoints before it, and S3
   may not name the S1 commit. After a rebase the recorded commits are no longer in the branch:
   `reopen` the earliest checkpoint and complete the stages again. The verb also refuses, at these
   stages, a commit the default branch already has, or any commit when it finds no default branch: a
   repository without a remote names one with
   `git symbolic-ref refs/remotes/origin/HEAD refs/heads/<branch>`. At S10, pass the story PR's
   merge commit; at any other stage a commit is optional. The verb writes the record, so the record
   change is committed with the next commit. After S9, commit it on its own before the S10 battery,
   so the branch is clean when it is tested.

### Test runs (TD-195, TD-246)

Run the cheapest check that can catch what the stage changed.

| Stage                  | Run                                                                                                                                                           |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| S0-S2, S8              | None required (state and documentation). Run any guard the change touches.                                                                                    |
| S3, S4, S5, S6, S7, S9 | **Limited run**: `npm run ci:local:limited`: every gate, and the tests that cover the files changed against the default branch. It names what it did not run. |
| S10                    | **Full battery**: `npm run ci:local` on the exact commit to be pushed, exit 0.                                                                                |

The full battery runs once per story, at S10. A new head after it needs it again (**Approval and
head**). A project without a limited run uses its full test command at S6. S6 records which run it
holds: `test_run: limited` or `test_run: full`.

A test marked `battery_duplicate` re-runs a battery gate verbatim, so the battery skips it and plain
`pytest` still runs it; the comment above each marker names the gate. A test marked `time_limit`
measures its own speed: both runs give it a gate of its own, without coverage.

### S10 Merge Readiness

**Full battery (MANDATORY, before push).** The stages before S10 ran the limited run, which leaves
tests out. This is the first and only full check of the story, also of one that changes only
documents. Run `npm run ci:local` on the current HEAD. It must exit 0: exit 1 is a failure, and exit
2 means it could not check the commit (for example capability kits are installed, or a file is not
committed), so neither is a pass. Record the commit it passed on as `battery_commit:` (40
characters): commit first, as the gates read the files. `verify S10_MERGE` fails when it is missing
or is not `pr_head`.

If the battery is not exit 0, S10 STOPS: fix on the branch and re-run before pushing. Record the
result (commit, passed/failed/skipped, exit code) in S10 evidence AND in the PR body. GitHub Actions
is disabled (ADR-007): no check runs after the push, so this battery on the pushed commit IS the
merge verification, not a pre-check before one.

Then:

1. `git rev-list --count main..HEAD` must be > 0
2. Record `commit_count: <N>` in S10 evidence
3. Record the merged PR head as `pr_head:` (40 characters), the PR URL as `pr_url:` and, in the
   evidence, a line `Changed after review: <files>` listing every file changed between the latest
   `reviewed_commit` and that head (US-395): `pipeline_validator.py verify S10_MERGE` checks each
   reviewed commit is an ancestor of the head and every such file is listed. A merge of `main` after
   the latest review puts its files in that list too: list them (noisy, but safe).

**Approval and head (TD-205; the story PR and the close PR alike).** A merge approval covers the PR
head it was given for, tested by the battery above. Before merging, run `git fetch origin` and check
the PR branch is up to date with the default branch (`main` here):
`git rev-list --count HEAD..origin/main` is 0, so the merge result is what was tested. Any new head
after the battery or the approval (a merge of `main`, a fix) needs, in order: `npm run ci:local` on
it, the result in the evidence and the PR body, then a fresh approval naming what changed. If `main`
moves again after one such refresh, stop and ask the user whether to refresh again or merge with the
untested gap recorded in the evidence (Rule 07 Control 1: an exit, not a loop). Merge on the
platform (the PR or MR merge, as `/cu:mr-create` detects it), never by a local merge and push.

**Merge approval record (US-399).** In the S10 stage, record what the user said, not a paraphrase:

```yaml
S10_MERGE:
  pr_head: '<40-character head that was merged>'
  battery_commit: '<the commit the full battery passed on, equal to pr_head>'
  pr_url: 'https://github.com/<owner>/<repo>/pull/<n>'
  merge_approval:
    quote: '<the approving sentence, verbatim>'
    at: '<date -u +%Y-%m-%dT%H:%M:%SZ, run when the approval arrives>'
    head: '<the 40-character head it approved, equal to pr_head>'
```

The quote is the approving sentence only, never other text from the reply: the record is committed.
After a refresh (above), record the approval of the head that was merged; earlier ones may stay in
the evidence. The close PR's own approval goes in the close PR's evidence and body: the close PR
merges this record, so it cannot hold its own approval. `pipeline_validator.py verify S10_MERGE`
fails when a field is missing, `at` is not an ISO 8601 date and time, `head` is not `pr_head`,
`pr_head` is not in the default branch (the one `origin/HEAD` names, else `main`; fetch first), or
`pr_url` is not a PR URL; it reports the quote as recorded, not proven (proof is US-402). Records
whose S10 completed before 2026-11-13, and legacy `schema_version: 1` records, are reported not
checked (a warning, never counted as checked).

`pr_head` must be the head a merge commit of the default branch took in: an older commit of the PR,
approved before another was added, fails. The head of a different merged PR is not told apart
(US-402). Stories started before 2026-12-31 may lack `test_run` and `battery_commit`: that is
reported as not checked. The test assumes a merge commit, as the platform merge above makes. After a
squash or rebase merge, or in a clone without `origin/HEAD` whose default branch is not `main` (run
`git remote set-head origin -a`; without a remote, the command in Commit Procedure), it fails
although the PR merged. Then stop and tell the user; record the failure in the S10 evidence as
unverified, never change `pr_head` to make it pass (Rule 07 Control 1: an exit, not a workaround).

### S10 Post-merge Close (TD-173, TD-202, TD-205)

After the story PR is merged, close the story through a second PR. Never commit or push on `main`:
an adopter's repository may have no hook to stop it.

1. Update the local default branch (`git checkout main && git pull --ff-only`; it now holds the
   story merge), then cut `chore/<story-id>-close` from it. Read the story PR's merge commit from
   the platform (for example `gh pr view <n> --json mergeCommit`) for the S10 evidence.
2. In ONE commit, make the close changes the S10 row of Phase 5 lists (story `Done`, card DONE,
   pipeline `completed`, the story PR's S10 evidence, the epic's counters); they move together.
3. When the close commit changes only Markdown or YAML under the documentation root, run the
   formatter, the document validators and the project's secret and personal data scans on it, and
   say in the PR body that the battery was not run. A project without such a scan says that too. Any
   other file: `npm run ci:local`, exit 0 only, its result in the PR body. The same applies when
   `main` moved.
4. Push the close branch (user confirmation) and open its PR with `/cu:mr-create`.
5. Merge it only on a **second explicit approval**: the S10 approval covers the story PR, not the
   close PR (TD-205), and only under **Approval and head** above.
6. If `main` moved (with or without a conflict, for example another close changed the same board or
   epic): merge `main` into the close branch and regenerate generated files (`DEPENDENCIES.md`);
   that is a new head, so **Approval and head** applies (the checks of step 3, PR body, fresh
   approval).

---

## Phase 4.7: Hard Gate Protocol (S4-S7)

### Fresh-context review (S4, S5, S7)

At S4, S5 and S7, for every review profile, the review runs in two passes (US-395), as set out in
`${CLAUDE_PLUGIN_ROOT}/skills/framework-authoring/resources/fresh-context-review.md`:

1. **Fresh reviewer first**: a separate subagent, never a fork or other context-inheriting mode,
   whose prompt carries paths only: the review command, the story file, the diff pinned at the
   reviewed commit by the template's command (it leaves out the author's records), the ADRs the
   story names, the resource above, and, for `/cu:dod-verify`, the pipeline status output
   (`pipeline_validator.py status`). Never the build conversation, the S2 plan rationale, the
   author's self-review or earlier findings. Its report opens with an `## Inputs` section listing
   exactly what it was given.
2. **Then the author** adds its own review, knowing the intent.
3. **One findings table** with a `Source` column (`fresh`, `author`, or both).
4. **The stage records** `reviewed_commit:` (the 40-character SHA the fresh reviewer read) and,
   under `reviewers:`, the reviewer, its inputs and `Verdict dictated: no`. A review stage that
   completed before this rule records `reviewed_commit: 'not recorded: <reason>'`, which the S10
   check lists as not checked; never backfill a commit a reviewer did not read. `complete` refuses a
   review stage whose `reviewed_commit` is absent, is not a full SHA or is not in the history of
   HEAD (US-400): S10 checks it again after the merge, when it is too late to review.

When no fresh reviewer is possible (no subagent tool, the reviewer cannot start, the host's
isolation is not measured, or the reviewer was given anything the exclusions list), the author
reviews inline and the report and the stage evidence say `Not independent: <reason>`;
`reviewed_commit` is then the commit the author read. A review that is not independent is never
presented as if it were.

### Stop-and-Present Protocol

At stages S4 through S7, cu-pipe MUST:

1. **Delegate** the stage to the appropriate command (see delegation table), running the
   fresh-context review above at S4, S5 and S7
2. **Collect** the structured output from the command
3. **STOP** and present findings to the user with:
   - Summary of findings (severity, count)
   - The PASS/FAIL status
   - Numbered options for user disposition
4. **Wait** for user response before advancing

### Mandatory Question Format

```
## S4 CODE REVIEW - Hard Gate

**Status**: PASS | FAIL
**Findings**: <count> (Critical: <n>, High: <n>, Medium: <n>, Low: <n>)
**Reviewer**: fresh subagent (inputs: <list>) then author | Not independent: <reason>

| #   | Severity | Source | File            | Issue | Recommendation |
| --- | -------- | ------ | --------------- | ----- | -------------- |
| 1   | High     | fresh  | path/to/file:42 | ...   | ...            |

What would you like to do?
[A] Accept findings and advance to S5
[B] Review specific finding in detail (specify which)
[C] Block advancement - require fixes before S5
[D] Bypass with accepted risk (requires reason)
```

### Evidence Recording

After user disposition, record in pipeline YAML:

```yaml
S4_CODE_REVIEW:
  reviewed_commit: '<40-character SHA>'
  reviewers:
    - 'Fresh reviewer: general-purpose subagent; inputs: story, template diff at <sha>, ADR-0NN;
      Verdict dictated: no'
    - 'Author pass after the fresh report'
  evidence:
    - 'Delegated to /cu:quality-review: PASS, 2 medium findings'
    - 'User disposition: [A] Accept and advance'
    - 'Findings: 0 critical, 0 high, 2 medium, 1 low, 3 info'
```

---

## Phase 4.8: Stage-End Evidence Presentation (ALL stages)

Every stage completion MUST present evidence to the user. The interaction depth varies:

### S0-S3, S8-S10: Acknowledgement Only

Present a summary of what was accomplished, then wait for the user to acknowledge ("continue" or
equivalent) before advancing. No mandatory questions required.

### S4-S7: Full Hard Gate

Present evidence AND mandatory questions with numbered options per Phase 4.7. Block advancement
until user responds.

---

## Two-Layer Enforcement

### Layer 1: Individual Commands

Each delegated command independently enforces quality and presents structured output with PASS/FAIL
status. This is the command's own enforcement, built into its instruction text.

### Layer 2: cu-pipe Verification

cu-pipe verifies that: (a) the delegated command was invoked, (b) structured output was produced,
(c) the PASS/FAIL status is acceptable. Both layers must pass for a stage to advance.

If either layer fails, cu-pipe blocks stage advancement and reports the failure.

---

## Phase 4.9: Mandatory Evidence Verification Protocol

**This protocol is the primary hardening mechanism.** No stage may be marked `completed` until its
evidence has been verified on disk. Self-attestation without disk-level proof is rejected.

### Tool: `pipeline-validator`

Evidence verification is enforced by the `pipeline-validator` engine,
`${CLAUDE_PLUGIN_ROOT}/tools/pipeline_validator.py`. cu-pipe MUST invoke it at every stage boundary.

On OpenCode 2 the deploy registers it as the `pipeline-validator` tool through its
`cu-pipeline-validator` plugin (TD-207, ADR-056). The tool answers `pass`, `fail` or `unverified`;
`unverified` (the script could not run or check: no Python with PyYAML, scripts changed since the
deploy, a timeout) is never a pass, and its notes say why. Where no tool is registered (another
host, the plugin missing), run the script directly with a Python that has PyYAML (without it, it
exits 2: TD-226) and read its JSON and exit code (0 pass, 1 fail, 2 could not check), for example
`python3 ${CLAUDE_PLUGIN_ROOT}/tools/pipeline_validator.py verify <story-id> <stage> --root .` (`${CLAUDE_PLUGIN_ROOT}/tools/`
on Claude Code).

On Claude Code with the `cu` plugin, run it through the plugin's own program (TD-237):
`cu-rules validate verify <story-id> <stage>`, `cu-rules validate status <story-id>` or
`cu-rules validate audit`, from the project root. It finds a Python that has PyYAML, which
`python3 <cache>/tools/pipeline_validator.py` does not. For the pipeline validator the program
accepts only those three forms (any other argument, `--root` included, exits 2), uses the current
folder as the root, and runs the validator under a fixed system Python 3.8+ that imports PyYAML,
else the project's existing `.venv` Python; with neither it exits 2 and says PyYAML is missing. A
variable set before it reaches the validator: an S5 `verify` run with `COPPER_S5_BASELINE=1` skips
the default-branch gate and is never S5 evidence (see Security review below). The other checks run
the same way, by name: `cu-rules validate story [<story-id>]`, `epic [<epic-id>]`, `kanban`,
`journal`, `journal-coverage`, `memory-bank`, `memory-consistency` and `adr` (BUG-428).

**The verbs that write** (US-400, ADR-058) run the same way as the three reading actions below. Each
one checks first, writes nothing when it refuses, and answers with the same JSON and exit codes:

```text
init     <story-id> --profile <lightweight|standard|hardened> [--surface <code,docs,...>]
complete <story-id> <stage> [--commit <sha>]
force    <story-id> <stage> --reason '<why>' --risk '<risk accepted>' --approved-by '<who>'
reopen   <story-id> <stage> --reason '<why>'
```

Put free text in single quotes, as shown: between double quotes a shell runs `$(...)` and backticks.
Write an apostrophe inside the text as `'\''` (`--reason 'it'\''s a docs change'`).

On Claude Code with the `cu` plugin, run them as `cu-rules pipeline <verb> ...`; `cu-rules validate`
stays read-only: to let a session check records without a prompt, allow `Bash(cu-rules validate *)`,
not `Bash(cu-rules *)`, which covers the writing verbs too. On OpenCode 2, pass the verb as the
tool's `action`, with `profile`, `surface`, `commit`, `reason`, `risk` and `approved_by`. Elsewhere,
run the script directly.

**Three actions that read**:

| Action   | Invocation                                                                | When Used                                                                                                                                                                                                                      |
| -------- | ------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `verify` | `pipeline-validator(action="verify", story_id="<id>", stage="S<X>_NAME")` | Before marking any stage `completed`                                                                                                                                                                                           |
| `status` | `pipeline-validator(action="status", story_id="<id>")`                    | At `status` command, before advancing                                                                                                                                                                                          |
| `audit`  | `pipeline-validator(action="audit")`                                      | At `init` to check overall health; also a standing CI gate (`deploy/local_ci.py` + `quality.yml`, TD-171 AC5) over the FULL corpus (`*.yaml`, all story-id prefixes; `schema_version: 1` records reported as `legacy_skipped`) |

### Verification Procedure

A stage is recorded `completed` only by the `complete` verb, which runs the stage's checks on the
record it is about to write. cu-pipe MUST:

1. **Invoke**: run `complete <story-id> <stage>` (`verify` runs the same checks and writes nothing)
2. **Inspect**: Review the JSON output - specifically `passed`, `errors`, and `warnings`
3. **Decide**:

   - If `passed == true`: the stage is recorded; `details.current_stage` names the next one
   - If `passed == false` and `errors` is non-empty: REJECT stage completion, report to user:

     ```
     ## S<X> EVIDENCE VERIFICATION FAILED

     Missing evidence:
     - [ ] <errors[0]>
     - [ ] <errors[1]>

     Stage completion REJECTED. Resolve the missing evidence before retrying.
     ```

4. **No bypass**: Evidence verification failures cannot be bypassed with `force`, with one
   exception: the S5 evidence-rule contradiction under Security review below

**A check that did not run** has the state `not_checked`, is listed under `not_checked`, and is
never a pass. `verify` and `audit` report it without failing; `complete` refuses it. S1 and S3 need
`--commit` for this reason. `audit` checks `current_stage` against the stages on every record. It
re-runs the checks that stay true after the merge on records started on or after 2026-11-01, without
a start date or written by the verbs, and counts everything else as `not_checked`. On a record begun
without the verbs, correct a wrong `current_stage` by hand: that field only. An audit that judged no
record does not pass.

**No verdict, exit 2**: two cards for one story, or a pipeline audit trail under both `docs-copper/`
and `docs/` (remove one, or name the root in `COPPER_DOCS_ROOT`; the audit output says which folder
it read in `read_from`). The checks run `git` and `node` only from absolute `PATH` folders outside
the project.

**A reopened stage** is judged only on the evidence added since its last reopening. The older items
stay first and unchanged; `verify` and `complete` refuse otherwise.

### Per-Stage Verification Rules (Implemented in pipeline_validator.py)

| Stage | Checks Performed by `pipeline-validator verify`                                                                                                                                                                                                                               |
| ----- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| S0    | Feature branch exists; YAML state file parseable; story status is In Progress                                                                                                                                                                                                 |
| S1    | Kickoff artefact file exists; story file changed since S0 completed (its own edits do not count); evidence non-empty                                                                                                                                                          |
| S2    | Plan artefact file exists; evidence non-empty                                                                                                                                                                                                                                 |
| S3    | Evidence non-empty; the branch's own commits exist since S2 (its first-parent line, merges left out), with more in them than the pipeline record and the S1 and S2 artefacts; the commit holds the S1 commit and is not the same one                                          |
| S4    | Evidence contains PASS/FAIL status indicator; `complete` also needs `reviewed_commit` (S4, S5, S7)                                                                                                                                                                            |
| S5    | Evidence contains PASS/FAIL status indicator; `security_review` (US-393): the redacted summary, digest and coverage ledger, or the trust-boundary line                                                                                                                        |
| S6    | Evidence contains PASS/FAIL; `quality_gates` all pass; `test_run` is `limited` or `full`; the commit holds the S1 and S3 commits                                                                                                                                              |
| S7    | Evidence contains PASS/FAIL/SKIP/WARN status indicator                                                                                                                                                                                                                        |
| S8    | Every dev-journal file `closure_checks.dev_journal` names is on disk (give the plain path; the evidence is read only when it names none), and the check's status is a pass when it has a reason; evidence non-empty                                                           |
| S9    | Story frontmatter status is `In Progress` (TD-173 , `Done` is asserted at S10); evidence non-empty; the commit holds the S1, S3 and S6 commits                                                                                                                                |
| S10   | Evidence; story Done; reviewed commits (not applicable when S4, S5 and S7 were all bypassed on record); `merge_approval` (quote, ISO `at`, `head` = `pr_head`, merged into the default branch) and `pr_url` form; `battery_commit` = `pr_head`; recorded, not proven (US-399) |

Work that reached the branch only through a merged side branch does not count at S3: commit on the
branch itself, or, with the user's approval, `force` S3.

### S8-Specific Hardening

S8 has historically been the stage where evidence gaps accumulate. For S8 specifically.

**S8 is documentation capture, and it is delegated, not improvised. The three capture commands MUST
be INVOKED, in this order:**

1. **`/cu:dev-journal`** , create the session journal entry.
2. **`/cu:memory-update`** , synchronise the Memory Bank (the command performs its own full review of
   all 6 files; do NOT substitute ad-hoc hand-edits to one or two files).
3. **`/cu:readme-update`** , review and update README.md files affected by the story's changes (run
   it against the folder(s) the story touched).

**Anti-shortcut rule**: producing an _equivalent_ artefact by hand (writing the journal inline,
hand-editing `activeContext.md`, manually tweaking a README) does NOT satisfy S8. The commands carry
their own rigour (memory-update reviews all 6 bank files; readme-update sweeps a folder hierarchy
and checks cross-references); skipping the command skips that rigour. If a capture command cannot be
invoked in the current environment, record WHY in the stage evidence and flag it to the user , do
not silently substitute manual work.

**Disk-level verification (a stage may not be marked completed until all pass):**

1. **Dev-journal**: the file path recorded in `closure_checks.dev_journal` MUST resolve to an
   existing file. Verification: `test -f <path>` returns 0.
2. **Memory-bank**: `/cu:memory-update` was invoked AND at least `activeContext.md` and `progress.md`
   were modified during this pipeline run. Verification:
   `git diff --name-only HEAD~1 -- memory-bank/` includes these files.
3. **README update**: `/cu:readme-update` was invoked for the story's touched folder(s).
   Verification: README files changed in working tree or last commit (or, if none needed changing,
   the stage evidence records that `/cu:readme-update` ran and found nothing to update).

If any of these three checks fail, S8 completion is REJECTED regardless of other evidence.

---

## S5 Formal Review Protocol

S5 delegates to `/cu:arch-review` which produces:

1. **Structured findings table**: severity, category, issue, recommendation
2. **Risk register**: risk ID, description, probability, impact, mitigation
3. **PASS/FAIL status**

cu-pipe presents the full findings table and risk register to the user with disposition options.
User disposition is recorded in pipeline YAML evidence.

### Security review (US-393)

The security method is the core `cu:security-audit` skill (`${CLAUDE_PLUGIN_ROOT}/skills/security-audit/SKILL.md`).
Which evidence S5 needs depends on the record's `change_surface.security_sensitive`;
`pipeline_validator.py verify <story> S5_ARCH_SEC_COMP_REVIEW` checks it (the `security_review`
check).

**A security-sensitive story** runs the `cu:security-audit` skill in full-audit mode, as the
maintainer's request for its report artefacts: the skill's six phases, its own fresh hunters and
verifiers, and its output directory outside the repository (the skill's default, or one the
maintainer names). The run is scoped to the story's changed paths and may take a strict agent
budget; an exhausted budget leaves `run_status: "incomplete"`, and S5 reports the gap.

The full `findings.json` stays out of version control: it holds traces and reproduction detail, and
Medium, Low and `needs_validation` records may outlive the merge (D20). Into the story's artefact
folder go only a redacted summary, `<story-id>-s5-findings-summary.json` (a JSON list of
`{fingerprint, verdict, severity, title, disposition}`, nothing else), and the coverage ledger,
`<story-id>-s5-coverage-ledger.json`. The S5 evidence names them, the digest of the full file, where
the full file lives, and the commit the audit read (`<audit trail>` is the pipeline audit-trail
folder under the documentation root):

```yaml
- 'Findings summary: <audit trail>/artifacts/US-123-s5-findings-summary.json'
- 'Findings digest: sha256:<64 hex>'
- 'Findings JSON: ~/security-audit-skill/<repo>/run-<N>/findings.json'
- 'Coverage ledger: <audit trail>/artifacts/US-123-s5-coverage-ledger.json'
- 'Audit source ref: <40-hex commit>'
```

In the template's terms the lines are `Findings summary: <path>`, `Findings digest: sha256:<hex>`,
`Findings JSON: <path>`, `Coverage ledger: <path>` and `Audit source ref: <commit>`; each line holds
its value only, and the files are this story's (`<story-id>-s5-`), reached through no symbolic link
and committed: an untracked file, or a working copy that differs from the one at the branch tip,
fails (TD-216). The check runs the skill's validators (`node` required; missing, it fails and says
so; on a platform without `O_NOFOLLOW`, such as Windows, the validators refuse every input, so S5
fails closed there). The ledger must show coverage (at least one unit, none still open, one covered)
and must have reviewed every changed path the trust-boundary list matches, and at least one changed
path. The summary's dispositions enforce the severity rule: a confirmed `critical` or `high` is
`fixed`; a confirmed `medium`, `low` or `informational` is `fixed` or `filed:<STORY-ID>`, and any
other severity word is refused. The audit source ref must be a commit of this story's branch, and
every trust-boundary path changed after it is listed in a `Changed after audit: <paths>` evidence
line (comma-separated exact paths, no glob; a path holding a comma cannot be listed, so S5 fails
closed for it) (the audit did not read those changes; a fresh review covers them). Only units that
reviewed a path (`covered`, `candidate`) count it as reviewed. The record's `security_sensitive`
flag and S5 evidence must be the ones committed at the branch tip, read at the record's own path (a
record that is a symbolic link is refused; the flag is `true` or `false`): commit the record, then
verify. The legacy names `S5_ARCH_SEC_COMP` and `S5_REVIEW_SECURITY` run no security review and are
refused on a record that has `S5_ARCH_SEC_COMP_REVIEW`. When the full file is present on the machine
running the check, it must be untracked (outside the repository or ignored), pass its validator,
match the digest and agree with the summary; when it is absent, the check warns that it did not
compare them.

The fresh `/cu:arch-review` (Phase 4.7) still runs; the audit's records join its findings in one
findings table with a `Source` column (`fresh`, `audit`, `author`). Critical and High findings are
fixed before the merge (S5 stays FAIL until then); Medium and Low findings may be filed as a story,
and the summary names it.

**A reopened S5** needs a new audit, or a new boundary line: the evidence of the attempt before is
kept but not read. Give the new audit's files their own names under the same prefix, for example
`<story-id>-s5-audit2-findings-summary.json`, so the first ones stay.

**A story that is not security-sensitive** states in its S5 evidence
`no trust boundary touched: <reason>`. When its diff (the default branch against the record's
`feature_branch`, renames counted on both sides; an empty diff is an error) touches a path in the
project's trust-boundary list, `trust-boundary-paths.json` in the pipeline audit-trail folder, it
states `trust boundary touched, not security-sensitive: <reason>` instead. The list is read from the
default branch, never from the branch under review, so a story cannot edit the list that judges it.
A project with no list there fails S5 for every story, security-sensitive or not (TD-210): the error
names the starter list, `skills/framework-authoring/resources/trust-boundary-paths.starter.json`, to
copy there, tailor and commit to the default branch. There is no waiver.

A list whose paths equal the starter's passes with a warning to tailor it. In the framework's own
repository, where the default branch carries the gate (`kits/core/tools/`), every S5 verify also
runs the default branch's copy of the gate in a child process, and both must pass (TD-216). ADR-055
records what that leaves open: the call lives in the branch's own copy. S5 judges the checked-out
commit: verify it on the story branch, while it exists, as a record whose `feature_branch` is not
HEAD fails. A story whose evidence rules contradict the default branch's cannot satisfy both copies:
this is the one sanctioned S5 bypass (`force`), approved by the maintainer, whose reason names the
contradiction and quotes the branch copy's passing `verify` output (only the default-branch gate's
errors remain); never remove the call. The default branch's copy runs only once the branch copy
passes, so its errors appear after the branch's own are fixed. An S5 `verify` whose warnings include
`default-branch gate not run` was run with `COPPER_S5_BASELINE=1` set by its caller: it is not S5
evidence; verify again without it. The list also names the dependency manifests (`pyproject.toml`,
`uv.lock`, `package.json`, `package-lock.json`), because the gate runs in an interpreter built from
them: a story that changes them states its boundary line.

**Execution safety**: the pipeline never runs target code without the sandbox controls the skill
lists; without them, the review stays source-only and says so (findings it could not reproduce are
`needs_validation`).

---

## S8 User Hold Protocol

Before advancing past S8, cu-pipe MUST perform disk-level verification of all S8 deliverables, then
present the verified evidence:

1. **Verify dev-journal**: Confirm `test -f docs-copper/dev-journal/YYYY/MM/YYYY-MM-DD-<slug>.md`
   returns 0. If the file does not exist, REJECT S8 completion.
2. **Verify memory-bank**: Confirm `activeContext.md` and `progress.md` have been modified during
   this pipeline run.
3. **Verify readme-update**: Confirm `/cu:readme-update` was executed (README files changed).

Only after all three verifications pass, present the hold:

- Dev-journal location and file existence
- Memory-bank files updated
- `/cu:readme-update` execution and files changed

Then asks:

```
## S8 CAPTURE - User Hold

Evidence:
- Dev-journal: docs-copper/dev-journal/YYYY/MM/YYYY-MM-DD-<slug>.md (VERIFIED: file exists on disk)
- Memory bank: activeContext.md, progress.md, systemPatterns.md (VERIFIED: files modified)
- README update: N files updated via /cu:readme-update (VERIFIED: command executed)

What would you like to do?
[A] Confirm and advance to S9 (CLOSE)
[B] Review capture artefacts before advancing
[C] Hold - do not advance yet
```

Record user decision in pipeline YAML evidence before advancing.

---

## Phase 5: Intent Behaviour

### `init <story-id>`

1. Resolve the story
2. Call `pipeline-validator(action="audit")` to check overall pipeline health
3. Create feature branch: `feature/<story-id>-<slug>` (skip if already on matching branch)
4. Run `init <story-id> --profile <p> --surface <a,b>`: it writes the record with S0 open and the
   branch name in it, and refuses an existing record or the default branch
5. Delegate to `/cu:story-update`: insert S0 progress entry, set status In Progress, update
   last_modified
6. Delegate to `/cu:kanban`: move card TODO -> DOING
7. Write the S0 evidence, then run `complete <story-id> S0_SELECT`
8. Present S0 evidence (acknowledgement mode per Phase 4.8)

### `status [story-id]`

1. Resolve the story
2. Call `pipeline-validator(action="status", story_id)` to get validated pipeline state
3. Present: current stage, completed stages, pending stages, bypass history, next expected evidence,
   any warnings from the validator

### `next [story-id]`

1. Resolve the story
2. Read YAML state file
3. Present checklist for the next pending stage with expected evidence

### `complete [story-id]`

1. Resolve the story, read YAML state file
2. Treat as **advance and complete the current stage**
3. **Stage-specific delegation and verification**:

| Stage | Action                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ----- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| S1    | Delegate to `/cu:story-kickoff`. **Story update gate (AC14)**: verify story file has changed since S0 (`git diff` on story file); if unchanged, REJECT S1 and require challenge findings to be applied. Verify challenge log has >= profile minimum entries. Write artifact to `pipeline-audit-trail/artifacts/<story-id>-s1-kickoff.md`. Delegate to `/cu:story-update` for progress entry.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| S2    | Agent produces implementation plan inline (no delegation needed). Verify: at least one alternative considered, "what could go wrong" section present. Write artifact to `pipeline-audit-trail/artifacts/<story-id>-s2-plan.md`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| S3    | Agent produces deliverables inline. Self-review against each AC. Record deviation log if execution diverged from plan.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| S4    | Delegate to `/cu:quality-review` as a fresh-context review (fresh reviewer, then author). Collect structured output. Apply hard gate protocol (Phase 4.7).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| S5    | Delegate to `/cu:arch-review` as a fresh-context review (fresh reviewer, then author). For a security-sensitive story, also run the full audit (S5 Formal Review Protocol). Collect findings table + risk register. Apply hard gate protocol (Phase 4.7) AND formal review protocol.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| S6    | Delegate to `/cu:qa-gate`. Collect verified_claims. Apply hard gate protocol (Phase 4.7). Block on any non-zero exit code.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| S7    | Delegate to `/cu:dod-verify` as a fresh-context review: each AC clause cited at its `path:line`. Collect PASS/FAIL/SKIP/WARN per criterion. Apply hard gate protocol (Phase 4.7).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| S8    | **INVOKE** `/cu:dev-journal`, then `/cu:memory-update`, then `/cu:readme-update` (in that order , do NOT hand-author equivalents; see S8-Specific Hardening anti-shortcut rule). Verify file artefacts exist on disk. Apply user hold protocol (Phase 4.8).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| S9    | Delegate to `/cu:story-update` (progress entry; status stays In Progress) and `/cu:readme-update`. Commit all close docs. Verify: close docs committed. The status/board flip to Done/DONE happens POST-MERGE (TD-173) , setting it here is unsatisfiable against the audit.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| S10   | **Run the full battery on current HEAD (S10 Merge Readiness, MANDATORY) , exit 0 before push.** Then **push** branch to origin (requires user confirmation). Delegate to `/cu:mr-create`, present merge readiness summary, **stop and ask user to confirm merge**. After user confirms: merge it, then close by PR, per **S10 Post-merge Close**, never on `main`: `status: Done`, delegate to `/cu:kanban` (DOING -> DONE), run `complete <story-id> S10_MERGE --commit <merge commit>`. **Atomically** , the audit refuses a `completed` pipeline over a story that is not `Done`, and refuses a `Done` story over an `active` pipeline, so the three must move together (TD-173). In the same commit, update the parent epic's stated counters (and its status, if this was its last open child): `epic-validator.py` recounts them from the children and fails the battery otherwise (TD-202). |

4. Write the reviewers and the evidence in the stage's entry
5. For checkpoint stages (S1, S3, S6, S9): execute commit procedure (Phase 4.6)
6. **Run `complete <story-id> <stage> [--commit <sha>]`** (a checkpoint stage needs the commit). It
   runs the stage's checks, sets the time from the clock and moves `current_stage`. If
   `passed == false`, nothing was written: present the `errors` array to the user and stop
7. Apply stage-end evidence presentation (Phase 4.8)

`complete <story-id> S10_MERGE` also sets the top-level `status: completed` and `completed_at`. Run
it on the close branch once the story is `Done`, before the close commit, so that all of it moves in
that one commit (S10 Post-merge Close).

### `force <stage> "<reason>" [story-id]`

1. Resolve the story
2. Ask the user for the accepted risk and who approves; never supply either yourself
3. Run `force <story-id> <stage> --reason '<why>' --risk '<risk>' --approved-by '<who>'`. It accepts
   the next open stage only, refuses S8, S9 and S10, writes the bypass record and moves
   `current_stage`
4. Delegate to `/cu:story-update` for progress entry noting bypass
5. Delegate to `/cu:kanban` if abandoned (DOING -> CARPARK)

### `reopen <stage> "<reason>" [story-id]`

1. Resolve the story; the user decides to reopen
2. Run `reopen <story-id> <stage> --reason '<why>'`. The stage and every later one go back to
   `pending` (one still open only when it holds new evidence or a `reviewed_commit`); their evidence
   stays, and the reopen record keeps their old times, commits and `reviewed_commit`, which is
   cleared: the next review names the commit it read. Reopening S6 or an earlier stage puts every
   quality gate back to `pending`, and S8 or an earlier stage every closure check: S8 passes once
   `dev_journal` is a pass again or, when it names no file, once new evidence cites the journal. A
   gate or closure check written as plain text that is not a status word is refused first, so that
   its text is not lost. A completed pipeline cannot be reopened: open a new story
3. Redo the stage and append its new evidence below the old. `complete` refuses the reopened stages
   until each has some, and judges each on the new evidence only

### Resume

A new session continues a pipeline from its record, not from memory:

1. Check out the record's `feature_branch`
2. Run `status <story-id>`, then `audit`. If the audit fails on this record, stop and show the user
   its errors: never repair a stage field by hand
3. Read the artefacts of the completed stages and the evidence of the current one
4. Tell the user the current stage and what it still needs, then continue with `next`

A record written before the verbs existed has no `state_writer`. It continues through the verbs as
it is: its older stages have no stamp, which the audit reports as `not_checked`.

---

## Phase 6: Evidence Heuristics

When giving guidance, inspect the most relevant artefacts:

- **Story source**: `docs-copper/roadmap/backlog/`
- **Analysis notes**: `docs-copper/roadmap/analysis/`
- **Pipeline artifacts**: `docs-copper/roadmap/pipeline-audit-trail/artifacts/` (stage deliverables)
- **Implementation changes**: working tree or recent commits
- **Review evidence**: delegated command output (structured findings, PASS/FAIL)
- **Test and quality evidence**: `/cu:qa-gate` output, verified_claims
- **Capture evidence**: `docs-copper/dev-journal/`, `docs-copper/memory-bank/`
- **Close evidence**: `/cu:mr-create` output, story status, board status, MR confirmation

### Closure Checklist

Each item includes a verification method. S9 completion is REJECTED if any mandatory item fails
verification.

| #   | Item                                   | Verification Method                                      | Mandatory |
| --- | -------------------------------------- | -------------------------------------------------------- | --------- |
| 1   | backlog story status -> Done           | Story frontmatter `status: Done` (verified POST-MERGE)   | S10       |
| 2   | board status -> DONE                   | `/cu:kanban` confirms card in DONE (verified POST-MERGE) | S10       |
| 3   | dev-journal created (file on disk)     | `test -f <journal-path>` returns 0                       | YES       |
| 4   | memory-bank updated                    | `git diff --name-only HEAD~N -- memory-bank/` non-empty  | YES       |
| 5   | `/cu:readme-update` executed           | README files changed in working tree or last commit      | YES       |
| 6   | close docs committed (S9)              | `git log --oneline -1` matches S9 commit message pattern | YES       |
| 7   | DoD verified via `/cu:dod-verify`      | All DoD criteria have definitive status (PASS/SKIP/WARN) | YES       |
| 8   | verified_claims recorded for exec work | `verified_claims` array non-empty in YAML                | CONDITION |
| 9   | branch pushed to origin (S10)          | `git log --oneline origin/main..HEAD` shows commits      | S10       |
| 10  | MR created after push (S10)            | `pr_url` recorded in S10 (PR URL form)                   | S10       |
| 11  | user confirmed merge explicitly (S10)  | `merge_approval` recorded in S10 (US-399)                | S10       |

**CONDITION**: Item 8 is mandatory only when `change_surface.code: true` or
`change_surface.tests: true`.

**Enforcement**: Items 1-7 are verified at S9 completion. Items 9-11 are verified at S10 completion.
Any failed mandatory item blocks stage advancement with a clear error message listing the missing
evidence.

### Testing Scope

- **Framework self-testing** (`scope: framework`): command/skill/rule integrity, governance,
  validators
- **Project delivery guidance** (`scope: project_delivery_guidance`): methodology guidance only

---

## Phase 7: Reporting Format

Return a single Markdown report with:

1. **Story**: resolved ID and file path
2. **Pipeline State**: current stage and status
3. **Profile and Surface**: review profile, change surface
4. **Completed Stages**: with timestamps
5. **Open Gates**: review, quality, readiness items
6. **Next Action**: exact next stage and checklist
7. **Bypasses**: recorded bypass log
8. **Follow-up**: recommended next command

---

## Boundaries

- cu-pipe is a pure orchestrator: all substantive actions delegated to standalone commands
- No backing skill in v2; post-pilot extraction may be considered later
- Feature branch creation mandatory at init; MR creation at S10 after close docs committed
- Merge-to-main and push-to-origin never automatic: user must explicitly confirm
- Intermediate commits at S1, S3, S6, S9 mandatory (Phase 4.6)
- Pipeline commands are explicit permission to update story document and Kanban via delegation
- S8, S9, and S10 are never bypassable
- Hard gates at S4-S7 require user disposition before advancement
- Stage-end evidence presentation at ALL stages (acknowledgement for S0-S3/S8-S10, full gate for
  S4-S7)
- Evidence verification failures at ANY stage cannot be bypassed with `force` (Phase 4.9), except
  the S5 evidence-rule contradiction (Security review)
- No stage may be marked `completed` without disk-level verification of its evidence artefacts

---

## Example Usage

```text
/cu:pipe init US-123
/cu:pipe status US-123
/cu:pipe next
/cu:pipe complete US-123
/cu:pipe force S4_CODE_REVIEW "Maintainer accepted review bypass for urgent release" US-123
```

---
