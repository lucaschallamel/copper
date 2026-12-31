// What `guard_watch.mjs` knows about files (US-426): which are watched for, which
// are new, and how to tell whether Python's cache holds the code of its source.
// No `$` here: Claude Code 2.1.286 to 2.1.295 refuse a module that passes it to another file.
export const CACHE = 'tools/__pycache__'
const GUARD_FILE = /^(push_guard|self_guard|message_guard|commit_guard|ai_signatures|guard_install|guard_state|shell_)\w*\.(.+\.)?pyc?$/
export const GUARDS = {
  '.claude-plugin': /^plugin\.json$/, // may name other hooks
  hooks: /\.(mjs|json)$/,
  bin: /-rules$/,
  scripts: /\.(py|md)$/, // the session start check and the rules it brings
  tools: GUARD_FILE,
  [CACHE]: GUARD_FILE,
}
export const HOOK = /[\\/]pre-push$/
export const MAY_RUN = 'for f do if [ -x "$f" ]; then printf x; else printf n; fi; done'
// Python makes these again: one that is gone is no loss. Beside the guards themselves a
// `.pyc` is no cache: Python loads it like a source file.
export const CACHED = /\/__pycache__\/[^/]+\.pyc$/

export const hash = async text => {
  const sum = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return Array.from(new Uint8Array(sum), byte => byte.toString(16).padStart(2, '0')).join('')
}
export const each = async (names, fn) =>
  Object.fromEntries(await Promise.all(names.map(async name => [name, await fn(name)])))
export const same = (a, b) => JSON.stringify(a) === JSON.stringify(b)

// Python writes its cache again after a mere `touch`, and not always with the same bytes.
// So each Python the launcher may choose compiles the source and compares the code; a file
// of another Python is not read by the guards. A Python that crashes on one clears none.
// `==` on code leaves out the stack size and the raw instructions, which can differ and act.
export const COMPARE = `
import marshal, sys
from pathlib import Path
RAW = ("co_code", "_co_code_adaptive", "co_stacksize")
def parts(code):
    yield [getattr(code, name, None) for name in RAW]
    for const in code.co_consts:
        if hasattr(const, "co_code"):
            yield from parts(const)
for number, file in enumerate(sys.argv[1:]):
    path = Path(file)
    name, _, tag = path.name.partition(".")
    source = path.parent.parent / (name + ".py")
    if tag != sys.implementation.cache_tag + ".pyc" or not source.is_file():
        continue
    try:
        code = compile(source.read_bytes(), str(source), "exec", dont_inherit=True)
        held = marshal.loads(path.read_bytes()[16:])
        good = held == code and list(parts(held)) == list(parts(code))
    except Exception:
        good = False
    if not good:
        print(number)
`
export const EACH_PYTHON = `
code=$1; shift
ok='import sys; sys.exit(sys.version_info < (3, 8))'
for py in /usr/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3 python3 python; do
  command -v "$py" >/dev/null 2>&1 && "$py" -I -c "$ok" 2>/dev/null || continue
  "$py" -I -c "$code" "$@" || exit 1
done
if command -v py >/dev/null 2>&1 && py -3 -I -c "$ok" 2>/dev/null; then
  py -3 -I -c "$code" "$@" || exit 1
fi
`

// The guard files among the names each folder holds.
export const guardFiles = (root, entries) =>
  Object.entries(GUARDS).flatMap(([folder, wanted]) =>
    (entries[folder] || [])
      .filter(name => wanted.test(name))
      .map(name => `${root}/${folder}/${name}`)
  )

// What was not there at the start. Python looks in `tools` before its own library, so a
// new file there can replace a part of the guards; in its cache only a guard's name counts.
// A folder that can no longer be listed (`false`) may hide one: then it is named itself.
export const newcomers = (root, old, now) => {
  const odd = {
    bin: () => true,
    scripts: name => name !== '__pycache__',
    tools: name => name !== '__pycache__',
    [CACHE]: name => GUARD_FILE.test(name),
  }
  const hidden = Object.keys(odd)
    .filter(folder => now[folder] === false)
    .map(folder => `${root}/${folder}`)
  const added = Object.keys(odd)
    .filter(folder => now[folder] && (old[folder] || folder === CACHE))
    .flatMap(folder =>
      now[folder]
        .filter(name => !(old[folder] || []).includes(name) && odd[folder](name))
        .map(name => `${root}/${folder}/${name}`)
    )
  return [...hidden, ...added]
}

// Up to three names, for a message.
export const short = names =>
  names.slice(0, 3).join(', ') + (names.length > 3 ? ` and ${names.length - 3} more` : '')
