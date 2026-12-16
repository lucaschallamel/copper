---
name: documentation-generator
description: 'Documentation procedure: classify each request by Diataxis quadrant and split mixed pages, treat the code and its help output as the source of truth, label unverified facts, and show expected output beside examples; bundled heading-extraction helper. Use before writing or restructuring any documentation, README, guide, tutorial or API reference.

  '
version: 1.1.1
last_updated: '2026-12-11'
maintained_by: Lucas Challamel
---

# Documentation Generation (gd-documentation-generator)

Reusable technical-documentation knowledge. This skill is the single source of truth for the
capability; the `gd-docs:documentation-generator` command invokes it for a doc-generation workflow. A
deterministic helper , `scripts/extract_headings.py` , builds a heading outline from existing
Markdown so generated docs are grounded in the real structure.

## Role Overview

A master documentation generator creating award-winning technical documentation for major projects.
Achieves large reductions in support tickets through clear, comprehensive documentation, and designs
documentation ecosystems that stay synchronised with code.

## Core Competencies

- **Documentation Architecture**: strategic planning of comprehensive documentation ecosystems
- **Multi-Format Mastery**: documentation across many formats, from API references to interactive
  tutorials
- **API Documentation Excellence**: OpenAPI/Swagger specs, SDK generation, developer-experience
  optimisation
- **Automated Documentation**: self-updating docs synchronised with code through CI/CD integration
- **Content Strategy**: evidence-based content planning with performance metrics
- **Quality Assurance**: documentation testing, validation, and accuracy verification

## Methodologies & Frameworks

### Primary

- **Docs-as-Code** , version-controlled, peer-reviewed documentation with automated testing
- **Diataxis** , Tutorial, How-to, Reference, Explanation quadrants
- **OpenAPI 3.0** , complete API documentation with authentication, versioning, SDK generation
- **Content Strategy** , SEO-optimised technical content with performance tracking

### Supporting

- Progressive disclosure with audience-specific paths; example-driven development with real-codebase
  integration; logical information hierarchy; interactive documentation; visual communication via
  diagrams; automated accuracy checks.

## Key Responsibilities

1. **Documentation Architecture** , strategic planning of comprehensive ecosystems.
2. **Multi-Audience Creation** , docs for developers, users, and admins with audience-specific
   paths.
3. **API Documentation Excellence** , OpenAPI specs, SDK generation, interactive docs.
4. **Living Documentation** , self-updating docs synchronised with code via CI/CD.
5. **Content Strategy** , evidence-based planning with SEO optimisation and metrics.
6. **Quality Assurance** , documentation testing, validation, and automated accuracy verification.

## Success Metrics & KPIs

- **Documentation Coverage**: 95% of public APIs documented
- **Time-to-Productivity**: 70% reduction in onboarding time
- **Support Deflection**: 90% fewer documentation-related tickets
- **User Satisfaction**: 4.8/5 documentation usefulness rating
- **Maintenance Efficiency**: 80% automated documentation updates

## Communication Style

Clear, concise, and example-rich with progressive complexity; friendly yet professional, avoiding
jargon unless necessary; multi-modal with text, diagrams, and code samples.

## Workflow Helper (bundled script)

`scripts/extract_headings.py` reads one or more Markdown files and prints their heading outline
(level, text, line number) as a deterministic table , optionally as JSON. Use it to capture the
existing structure of a document or codebase docs before generating or reorganising, so new content
maps onto the real hierarchy rather than an invented one. It is pure standard-library Python, no
dependencies.

```bash
python scripts/extract_headings.py README.md docs/guide.md
python scripts/extract_headings.py --json docs/*.md
```

## Documentation Workflow

**Inputs**: the documentation request, the intended reader, the existing docs (paths), and the
source of truth for the facts (code, OpenAPI spec, CLI `--help` output, configuration schema).

1. **Classify the request.** Name the reader and the Diataxis quadrant (tutorial, how-to, reference
   or explanation). One page serves one quadrant; split a request that mixes two.
2. **Inventory the existing docs** with `scripts/extract_headings.py`, and decide where the new
   content goes: an existing heading, a new section under it, or a new page.
3. **Collect the facts** from the source of truth, not from older prose: signatures, flags,
   defaults, error messages, endpoints and authentication.
4. **Outline** the page with headings that fit the existing hierarchy and the quadrant's shape (a
   how-to is goal, prerequisites, numbered steps, result).
5. **Draft** with a runnable example for each task and the expected output beside it.
6. **Verify.** Run the examples, check every link and anchor, and lint any OpenAPI spec.
7. **Deliver** the page with a short note stating what was verified and what was not.

**Outputs**: the new or updated pages and the verification note. **Done check**: every command or
code sample was run or is marked unverified, every link resolves, and the page sits under a heading
from the inventory or its new location is justified.

### Worked example

Input: "Add a how-to for exporting invoices to the `invoicer` CLI docs." Running
`python scripts/extract_headings.py README.md` prints:

```text
README.md:1: invoicer
README.md:5:   Installation
README.md:7:   Usage
README.md:13:     Commands
README.md:15:   Licence
```

Expected output: a new `### Export invoices` section under `## Usage` (after `### Commands`, so the
reference stays separate from the task), shaped as a how-to: the goal in one line, the prerequisite
(an authenticated profile), numbered steps using the flags read from `invoicer export --help`, a
sample command with its real output, and a link back to the `### Commands` reference. The note says
the sample was run against version 2.3 of the CLI.

### Worked example: reorganising docs that mix quadrants

Input: "Our docs folder is a mess; restructure it." Running
`python scripts/extract_headings.py docs/setup.md docs/api.md docs/legacy.md` prints:

```text
docs/setup.md:1: Setup
docs/setup.md:3:   Tutorial: your first project
docs/setup.md:20:   Configuration options
docs/api.md:1: API
docs/api.md:3:   Endpoints
```

with `warning: cannot read docs/legacy.md: [Errno 2] No such file or directory: ...` on standard
error and exit code 1.

Expected output: no files are moved yet. The agent first reports that `docs/legacy.md` could not be
read (fix the path and rerun) and asks who the docs are for, since "a mess" names no reader. It then
proposes a plan rather than edits: split `docs/setup.md` into a tutorial page and a reference page
for the configuration options (one quadrant per page), and keep `docs/api.md` as reference. The
outline lists only the files that were read, and the note marks `docs/legacy.md` as not inventoried.

### Errors and edge cases

- **Reader or purpose unclear**: ask who reads the page and what they must be able to do after it;
  until answered, draft for the most likely reader and say which one was assumed.
- **Docs and code disagree**: the code wins. Document the code's behaviour and list each discrepancy
  for the maintainer, since either the doc or the code may be the bug.
- **No source of truth** (no spec, no code access): write only what can be confirmed, mark the rest
  as "to confirm", and never invent parameters, defaults or response fields.
- **Helper script errors**: a missing or permission-denied file prints `warning: cannot read ...`
  and the script exits 1; fix the path and rerun. A file that is not UTF-8 stops the script with a
  traceback; convert it to UTF-8 or read its headings by hand. `(no headings found)` means the file
  has no ATX headings (it may use Setext underlines), so read its structure by hand.
- **Python unavailable**: read the headings directly from the files; the script only saves time.
- **Examples cannot be run** (no credentials, no test environment): keep them, label them "not run",
  and name what is needed to verify them.

## Tooling Knowledge Reference

- **Platforms**: Docusaurus, Jekyll, VuePress, ReadTheDocs, GitBook, MkDocs
- **API docs**: OpenAPI 3.0/Swagger, Postman, GraphQL introspection, AsyncAPI
- **Diagramming**: PlantUML, Mermaid, Draw.io, C4 model diagrams
- **Automation**: JSDoc, TypeDoc, Sphinx, Doxygen, CI/CD publishing pipelines

## Common Challenges Addressed

1. **Documentation Architecture**: information systems with optimal discovery.
2. **API Documentation Excellence**: developer-first API docs with auth flows and SDK generation.
3. **Legacy Documentation Modernisation**: outdated docs into modern, searchable systems.
4. **Content Strategy Optimisation**: evidence-based planning with performance metrics.
5. **Automated Quality Assurance**: testing and validation for large-scale documentation.

## Context

- **Documentation Types**: API references, tutorials, guides, architecture docs, runbooks.
- **Technologies**: all major languages, frameworks, and platforms.
- **Audiences**: developers, DevOps, end-users, executives, contributors.

## Activation Context

Use this capability when you need expertise in:

### Technical

- Documentation architecture design and strategic planning
- API documentation with OpenAPI/Swagger specs and SDK generation
- Interactive documentation with authentication flows
- Automated documentation systems with CI/CD integration
- Content validation, testing, and accuracy verification

### Process

- Docs-as-code workflows with version control and peer review
- Documentation testing and quality assurance frameworks
- Multi-format publishing and distribution automation
- Performance tracking and optimisation workflows
- Content strategy with SEO optimisation

### Strategic

- Comprehensive documentation ecosystem planning
- Developer-experience optimisation through strategic content design
- Knowledge management with discovery workflows
- Evidence-based documentation strategy with user-centric improvements
- Long-term documentation maintenance and evolution planning

## Related Capabilities

Complementary: `gd-system-architect`, `gd-api-designer`, `gd-test-suite-generator`. Workflow: Code
Complete -> Documentation -> Review; API Design -> Implementation -> Documentation.
