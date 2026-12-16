# kit-management scripts

## `quiet-synced-plugins.py`

Switches off, for one project, the plugins Claude Code syncs from the user's claude.ai account
(SP-132 quiet project profile). It reads the plugin names from
`~/.claude/plugins/synced/*/manifest.json` and writes `"<name>@synced": false` for each into the
project's `.claude/settings.local.json`, the per-user settings file that should be git-ignored (it
lists the user's plugins). When the script creates the file and git does not ignore it, it warns.

`SKILL_DIR` is the kit-management skill folder: `${CLAUDE_PLUGIN_ROOT}/skills/kit-management` in an OpenCode
tree, or `skills/kit-management` inside the installed `cu` plugin on Claude Code.

```bash
python3 "$SKILL_DIR/scripts/quiet-synced-plugins.py"         # current folder is the project
python3 "$SKILL_DIR/scripts/quiet-synced-plugins.py" --check # report only; exit 1 if any not set
python3 "$SKILL_DIR/scripts/quiet-synced-plugins.py" --project ../other-project
```

- **Merge only**: other keys are kept, and a synced entry the user already set (`true` or `false`)
  is never changed. A second run changes nothing.
- **Fails closed**: an unreadable or malformed settings file stops the script with exit 2 and is
  left untouched. An unusable synced manifest is skipped with a warning on stderr.
- **Safe write**: the file is replaced in one step, keeping its permissions (a new file follows the
  umask). A symlinked settings file or `.claude` folder is followed only while it stays inside the
  project; one that leads outside is refused with exit 2 unless `--follow-symlink` is given
  (`--check`, which writes nothing, does not refuse it) (the success line names the file written). A
  dangling or looping symlink is refused with exit 2.
- **The project folder must exist**: a mistyped `--project` is exit 2, nothing is created.
- **Formatting**: the file is rewritten as 2-space JSON; key order and values are kept.
- **Refuses ambiguity**: a settings file with duplicate keys is refused with exit 2 (rewriting it
  would keep only the last value). A synced entry that is neither `true` nor `false` is kept, with a
  warning.
- **Any write error** (read-only folder, full disk) is exit 2, and the original file is unchanged.
- **New synced plugins**: claude.ai can add plugins later; run `--check` to see any not yet set,
  then run the script again.
- **Close Claude Code in that project first**: a running session can write the same file (for
  example an "always allow" grant). If the file changes while the script runs, it stops with exit 2
  and writes nothing; run it again.
- **Plugin names are checked**: a synced name outside letters, digits, `.`, `_` and `-` (up to 128
  characters, starting with a letter or digit) is skipped with a warning.
- The success line names the file actually written (a symlink's target).
- **Restart Claude Code** after a run: settings load at session start.
- **To undo**: remove the `*@synced` entries from `.claude/settings.local.json`.

Exit codes: 0 done or nothing to do, 1 `--check` found plugins not set, 2 error.
