---
name: grilling
description: Grill the user about a plan, story, decision or idea until every branch of its design tree is settled, one question at a time, then write each decision where it belongs. Use when the user wants to stress-test their thinking, challenge a story's scope at kickoff, or uses any 'grill' trigger phrase.
version: 1.0.2
last_updated: '2026-11-21'
maintained_by: Lucas Challamel
upstream:
  repository: https://github.com/mattpocock/skills
  commit: 4ae2317ddb22b046e26455e4f9c9b3aaaf62212d
  path: skills/productivity/grilling, skills/productivity/grill-me, skills/engineering/grill-with-docs
  licence: MIT
---

# Grilling

Interview the user until you reach a shared understanding of the plan. Map it as a **design tree**:
every decision branches into the decisions that hang off it. The session ends in recorded decisions,
not in chat.

## The design tree

The **frontier** is every decision whose prerequisites are already settled: the questions you can
ask _now_ without guessing at answers you have not heard yet. A question whose answer depends on
another open question waits until that one is settled.

Each answer reshapes the tree: a settled decision pushes the frontier outward and unblocks the
questions that hung off it. Recompute the frontier after every answer and pick the next question
from it, the one that unblocks the most.

**Facts are your job, never the user's.** When a frontier question needs a fact from the environment
(the code, the files, the backlog, a tool), look it up yourself by reading, or dispatch a sub-agent
with a fresh context to find it. Do not ask the user anything you could look up. Do not block on it
either: a running look-up is an unsettled prerequisite, so only the questions downstream of it wait;
keep asking the rest. Look-ups only read: nothing is changed, and nothing is fetched from outside
the project without the user's consent. A dispatched sub-agent is told so in its brief; before any
outside fetch, the agent the user talks to asks the user for consent. **Decisions are the user's**:
put each one to them and wait.

## Grey areas only

Ask only what is genuinely open. A question whose answer is already settled by the request, the
code, a recorded decision (a story's Decisions section, an ADR, the host's memory) or a sensible
default is not asked: state the answer and the source in one line, and record it with the others
(Applying and recording). A rhetorical confirmation of something already decided wastes a turn and
teaches the user to click through.

When nothing is open, ask no question: close with the summary table of stated answers and ask for
the go. Never invent a question to have one.

## Asking

Ask **one question per round, and one question per structured-question call**. Never put several
questions in one box. Ask from the agent the user talks to: a sub-agent cannot reach the user, so it
only looks up facts.

- Use the host's structured-question tool where it has one (`AskUserQuestion` on Claude Code, the
  equivalent elsewhere). Where it has none, write the question with plain numbered options.
- Give **2 to 4 options**. Put your recommendation first and label it `(Recommended)`. Each option
  carries a one-line consequence: what follows if the user picks it. The free-text "Other" answer is
  always available, so never add an option that only means "something else".
- Make each question **self-contained**. The user may see only the question dialog, not your
  preceding text, so the question names its context: the client, project, story or plan it is about,
  a one-line summary of the finding that raised it, and clickable links to the source (file, story,
  ADR, issue).
- Keep the wording short and plain. One decision per question.

## Reading answers

Read a free-text answer for what it actually says. It may pick an option in other words, change
course, ask for clarification, refuse the premise or open a new branch. Never force it into the
nearest option. When an answer opens a fork, ask a follow-up question before moving on.

**A fact found mid-session that changes a settled decision is put back to the user as a revisited
question**, naming the decision, the new fact and its source. Never apply the change silently. A
revisited answer also updates, in the next batch, any record already written for that decision.

## Applying and recording

Apply the answers **in one batch** at the end of the session, or at natural checkpoints for a long
session; do not drip a change after every answer. Applying means recording the decisions, nothing
more: the work the grilling was about still waits for the closing go. Every file written, new or
existing, is named in the summary table's "Recorded in" column, so the user sees it before the go.
Log each decision where it belongs:

| Decision kind                     | Where it is written                                                                                    |
| --------------------------------- | ------------------------------------------------------------------------------------------------------ |
| Scope, ACs or approach of a story | the story card, in a `## Decisions` section (create it if absent), one line per decision with its date |
| Architectural                     | an ADR draft from the `cu:architecture-documentation` skill's ADR template, status `proposed`             |
| A term defined or disambiguated   | the project's existing glossary; if none is found, ask the user where to create it (one question)      |
| A standing preference or rule     | the host's memory, when the host has one and the user agrees the rule should outlive the session       |

A decision that fits none of these stays in the summary table only. Record decisions without client
names or personal identifiers beyond what the target file already holds, and never put a client's
identity in the host's memory.

## Closing

The session is done when the frontier is empty: every branch visited, nothing left silently assumed.
Close with a summary table:

```markdown
| #   | Decision | Answer | Source of the answer       | Recorded in                 |
| --- | -------- | ------ | -------------------------- | --------------------------- |
| 1   | <title>  | <what> | user / looked up / default | story Decisions / ADR / ... |
```

Then ask for an explicit go. Do not start the work the grilling was about until the user confirms
the shared understanding.

## Adapted

Adapted from `mattpocock/skills` at commit `4ae2317ddb22` (MIT, upstream `LICENSE` kept in this
folder). The three upstream skills `cu:grilling`, `grill-me` and `grill-with-docs` are merged into this
one skill plus the `/grill-me` command. Every change from upstream:

1. **One skill instead of three.** `grill-me` (a user-invoked wrapper that loads `cu:grilling`) became
   the `/grill-me` command. `grill-with-docs` (a user-invoked wrapper that loads `cu:grilling` and
   upstream's `domain-modeling`, which writes the ADRs and the glossary) became the "Applying and
   recording" section, using the core `cu:architecture-documentation` skill for ADRs; `domain-modeling`
   itself is not adapted.
2. **Sequential asking.** Upstream asks the whole frontier in one numbered round; this skill asks
   one question per round and one question per structured-question call, never a multi-question box.
   The frontier still decides which question is eligible; of those, the one that unblocks the most
   is asked first (upstream sets no order within a round).
3. **Structured options.** Upstream gives a free-form question with a recommended answer and words
   it so "yes" accepts the recommendation; this skill uses the host's structured-question tool (or
   plain numbered options), 2 to 4 options, the recommended one first and labelled `(Recommended)`,
   each with a one-line consequence, the free-text "Other" always available.
4. **Self-contained questions.** New: each question names its context (client, project or story, a
   one-line summary of the finding, clickable links to the source), because the user may see only
   the dialog.
5. **Free-text answers read as written.** New: never forced into the nearest option; a follow-up is
   allowed when the answer opens a fork.
6. **Grey areas only.** New: anything settled by the request, the code, a recorded decision or a
   sensible default is stated and recorded, not asked.
7. **Revisited decisions.** New: a fact found mid-session that changes a settled decision is
   re-asked, never applied silently; its answer updates any record already written.
8. **Batch application and write-back.** New: answers are applied in one batch (or at checkpoints),
   then each decision is logged to the story's Decisions section, an ADR draft, the glossary or the
   host's memory.
9. **Summary table and explicit go.** Upstream ends when the frontier is empty and the user confirms
   shared understanding; this skill adds the closing summary table before that confirmation.
10. **Facts by reading or sub-agent.** Upstream always dispatches a sub-agent for a fact; this skill
    also allows reading it directly when that is cheaper.
11. **Format and house style.** The upstream emoji round template is dropped; framework frontmatter
    and the `upstream:` record are added; Australian spelling; no em or en dashes.
12. **Tone.** Upstream's "relentlessly" (description and opening line) is dropped: the grey-areas
    rule sets the pressure instead. New: question wording kept short and plain. New: when nothing is
    open, no question is asked and none is invented.
13. **Glossary location.** New: a defined term goes to the project's existing glossary; when none is
    found, the user is asked where to create one.
14. **Safety and privacy.** New: look-ups only read and fetch nothing from outside the project
    without consent (a sub-agent is briefed so); applying means recording only, and every file
    written is named in the summary table before the go (upstream's `grill-with-docs` creates ADRs
    and a glossary "as we go"); no client names or personal identifiers beyond what a target file
    holds, and never a client's identity in the host's memory.
