---
description: 'Install, remove or check the git guards: no direct push to main or master,
  no commit message signed by an AI tool'
---

# Git guards

Install, remove or check this repository's two git hooks. The in-session guards are early warnings,
these hooks are the control. Git runs `pre-push` whatever started the push. It runs `commit-msg` for
`git commit` and `git merge`, but not when `cherry-pick`, `am` or a rebase copies a commit as it is:
a credit already in that commit stays.

- `pre-push` (TD-206) refuses a push that would update `main`, `master` or the remote's default
  branch.
- `commit-msg` (US-433) refuses a commit message signed by an AI tool: a co-author trailer, a
  "Generated with" line, a session link or a sign-off (Rule 02, Commit Standards). It judges the
  message only and never changes it.

A repository that has only the first gets the second by running `install` again, which also updates
an older `commit-msg` guard. When one hook cannot be installed, the other still is, and the exit
code is 1.

Run this with the shell tool, from the repository root, and report its output verbatim. It finds the
installer in this deployment's tools folder (a project `${CLAUDE_PLUGIN_ROOT}/tools`, a `${CLAUDE_PLUGIN_ROOT}/tools`, or a
global OpenCode install), so do not hardcode one:

```bash
T=${CLAUDE_PLUGIN_ROOT}/tools/guard_install.py
[ -f "$T" ] || T=${CLAUDE_PLUGIN_ROOT}/tools/guard_install.py
[ -f "$T" ] || T="$HOME/.config/opencode/tools/guard_install.py"
python3 "$T" "$ARGUMENTS"
```

Pass the argument only if it is exactly `install`, `uninstall` or `status`; for anything else, or no
argument, run `status` and say so. If `python3` is not found, run the last line with `python`, then
`py -3`.

Never write, edit or delete a hook yourself, and never offer to merge it into another hook: the
script refuses when a hook or a hook manager (husky, lefthook) is already there and does not call
the guard yet, and prints what to add, so the user decides. Report a refusal as it is.

After an `uninstall`, `cu` on Claude Code reports that the `pre-push` guard is gone and asks you to
stop: it cannot know who asked for it. It does not report a lost `commit-msg` hook; `status` does.
If the user asked for this uninstall, tell them so and go on. Otherwise stop, as the note says.
