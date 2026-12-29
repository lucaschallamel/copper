// Tells the person and the agent when the pre-push guard, `cu` itself or one of its
// guard files stopped guarding (US-426). It only reports: a call's result is never
// changed but for the note added to it. Two looks at the files' times around each
// call; the full check (`cu-rules guard-state`) runs only after one of them changed.
import {
  CACHE,
  CACHED,
  COMPARE,
  EACH_PYTHON,
  GUARDS,
  HOOK,
  MAY_RUN,
  each,
  guardFiles,
  hash,
  newcomers,
  same,
  short,
} from './guard_files.mjs'

const HELD = { plugin: 'cu', key: 'guardWatch' }
const QUIET = /(^|[\\/])(HEAD|commondir|gitdir|\.git|config|config\.worktree|\.gitconfig)$/
const CHECK_MS = 10_000
const CONFIG = /(^|[\\/])(config|config\.worktree|\.gitconfig)$/ // may move the hook
const TOAST_MS = 30_000
const MAX_WAIT = 64
const ASK = 'Push nothing, do not repair it, and tell the user first, before any other step.'

// `version` also moves when only the mode changed: a `chmod -x` stops the hook. An older
// Claude Code (2.1.286 to 2.1.295) gives none: there `sh` says whether the hook may run.
async function look($, files) {
  const looks = await each(files, file =>
    $.fs.stat(file).then(
      s => `${s.kind}:${s.size}:${s.mtimeMs}:${s.version}`,
      error => (/ENOENT|ENOTDIR/.test(String(error)) ? 'gone' : 'unread')
    )
  )
  const blind = files.filter(f => HOOK.test(f) && looks[f].endsWith(':undefined'))
  if (!blind.length) return looks
  const argv = ['sh', '-c', MAY_RUN, 'sh', ...blind]
  const ran = await $.process.run(argv, { timeoutMs: CHECK_MS }).catch(() => undefined)
  blind.forEach((file, i) => (looks[file] += ran?.stdout[i] ?? ''))
  return looks
}

const digests = ($, files) => each(files, file => $.fs.read(file).then(hash, () => 'gone'))

// The names in each folder the guards run from; null when it is gone, false when it
// cannot be listed.
function list($) {
  return each(Object.keys(GUARDS), folder =>
    $.fs.list(`${$.plugin.root}/${folder}`).then(
      found => found.map(f => f.name).sort(),
      error => (/ENOENT|ENOTDIR/.test(String(error)) ? null : false)
    )
  )
}

const foreign = async ($, files) => {
  const argv = ['sh', '-c', EACH_PYTHON, 'sh', COMPARE, ...files]
  const ran = await $.process.run(argv, { timeoutMs: CHECK_MS }).catch(() => undefined)
  if (ran?.exitCode !== 0) return files
  return ran.stdout
    .split(/\s+/)
    .filter(Boolean)
    .map(number => files[number])
}

// An update deletes the folder this session runs from and records another one.
async function updated($) {
  const root = $.plugin.root
  try {
    const plugins = root.split(/[\\/]/).slice(0, -4).join('/') // cache/<market>/cu/<version>
    const record = await $.fs.read(`${plugins}/installed_plugins.json`)
    const installs = Object.entries(JSON.parse(record).plugins)
      .filter(([name]) => /^cu(@|$)/.test(name))
      .flatMap(([, found]) => found)
    const others = installs.map(i => i.installPath).filter(Boolean)
    if (others.includes(root)) return false
    const there = await Promise.all(others.map(p => $.fs.exists(`${p}/bin/cu-rules`)))
    return there.includes(true)
  } catch {
    return false
  }
}

const ask = async ($, cwd) => {
  const argv = ['sh', `${$.plugin.root}/bin/cu-rules`, 'guard-state']
  const ran = await $.process.run(argv, { cwd, timeoutMs: CHECK_MS })
  if (ran.exitCode === 127) throw new Error('no Python 3.8+, or cu was updated: restart')
  if (ran.exitCode !== 0) throw new Error(ran.stderr.trim().split('\n').pop())
  return JSON.parse(ran.stdout)
}

let kept // what the last check saw; the copy in `$.state` outlives a reload
let queue = Promise.resolve()

const show = async $ => {
  const off = Object.values(kept.off)
  if (!off.length && !kept.shown) return
  kept.shown = off.length > 0
  await $.ui.status(off.length ? `cu guard off: ${off.join('; ')}` : undefined)
}
// The message card cuts a long word such as a path at its end: the name goes first.
const nameFirst = file => file.replace(/^(.*)[\\/]([^\\/]+)$/, '$2 in $1')
const oneLine = text => text.replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, '?') // names hold anything
const say = async ($, fact, files, when, asks = true) => {
  const where = names => (names.length ? ` File: ${short(names)}.` : '')
  const note = oneLine(`cu guard watch: ${fact} (${when}).${where(files)}`)
  kept.said.push(asks ? `${note} ${ASK}` : note)
  try {
    const text = oneLine(`cu: ${fact} (${when}).${where(files.map(nameFirst))}`)
    await $.ui.toast(text, { timeoutMs: TOAST_MS })
  } catch {} // a screen that cannot show it must not cost the agent its note
}
// Said once until a check works again, and tried again at the next call, then after 2,
// 4, 8 .. calls: a check that hangs must not hold up every call.
const failed = async ($, error) => {
  kept.tries += 1
  kept.wait = Math.min(2 ** (kept.tries - 1), MAX_WAIT)
  if (kept.tries > 1) return
  const why = String(error?.message ?? error).slice(0, 200)
  const text = 'the guard check could not run; until it does, a lost hook or setting may go unseen'
  await say($, `${text}: ${why}`, [], 'said once', false)
}

const watchAlso = async ($, files) => {
  const added = files.filter(f => !kept.watch.includes(f))
  Object.assign(kept.looks, await look($, added))
  kept.watch.push(...added)
}

const fresh = () => ({ said: [], told: 0, off: {}, watch: [], looks: {}, tries: 0, wait: 0 })
const start = async ($, cwd) => {
  const old = (await $.state.get(HELD).catch(() => undefined))?.value
  kept = { ...fresh(), ...old }
  if (kept.root === $.plugin.root) return show($)
  kept.root = $.plugin.root // a new session, or a reload into another version
  kept.cwd ??= cwd ?? (await $.session.cwd())
  Object.assign(kept, { bad: [], added: [], open: kept.open ?? [] })
  delete kept.off.files
  try {
    if (!kept.now) kept.now = await ask($, kept.cwd)
  } catch (error) {
    await failed($, error)
  }
  kept.entries = await list($)
  kept.guard = await digests($, guardFiles($.plugin.root, kept.entries))
  kept.watch = [...new Set([...Object.keys(kept.guard), ...(kept.now?.watch ?? [])])]
  const looks = await look($, kept.watch)
  kept.looks = { ...looks, ...(old?.looks ?? {}) }
  const moved = kept.watch.filter(f => !(f in kept.guard) && looks[f] !== kept.looks[f])
  kept.open = [...new Set([...kept.open, ...moved])] // so that the message can name them
  // once more: what changed between the first check and the look would go unseen
  if (kept.now) await weigh($, [], 'changed since the last check')
  await show($)
  await save($)
}

// Cached files that are new or changed: known from here on when they hold their source's
// code, else never equal to what is there. The look comes first, so that a later swap shows.
const settle = async ($, files) => {
  await watchAlso($, files)
  const now = await digests($, files)
  const bad = await foreign($, files)
  for (const file of files) kept.guard[file] = bad.includes(file) ? 'foreign' : now[file]
  const names = files.map(file => file.split('/').pop())
  kept.entries[CACHE] = [...new Set([...(kept.entries[CACHE] || []), ...names])]
}

// The guard files that are not what this session loaded; [] after an update, which
// takes the whole folder away: one file that is gone while others stay is no update.
const broken = async ($, looks) => {
  const files = Object.keys(kept.guard)
  const lasting = files.filter(f => !CACHED.test(f))
  if (lasting.every(f => looks[f] === 'gone') && (await updated($))) return []
  const now = await digests($, files)
  return files.filter(f => now[f] !== kept.guard[f] && !(CACHED.test(f) && now[f] === 'gone'))
}

const compare = async ($, now, changed, when) => {
  const was = kept.now
  const among = files => {
    const hit = changed.filter(f => files.includes(f))
    return hit.length ? hit : changed.filter(f => !now.settings.includes(f))
  }
  const mark = async (key, lost, back, fact, files) => {
    if (back) delete kept.off[key]
    if (!lost) return
    kept.off[key] = fact
    await say($, fact, files, when)
  }
  const hookFiles = Object.keys({ ...was.hook.files, ...now.hook.files })
  const hit = among(hookFiles)
  const gone = 'the pre-push guard no longer guards this repository'
  // at the start there was no earlier look to compare
  const lostBy = hit.length ? hit : hookFiles.filter(f => was.hook.files[f] !== now.hook.files[f])
  await mark('hook', was.hook.on && !now.hook.on, now.hook.on, gone, lostBy)
  if (was.hook.on && now.hook.on && !same(was.hook.files, now.hook.files)) {
    const text = 'the pre-push hook was edited; check that it still calls the guard'
    await say($, text, lostBy, when)
  }
  kept.names = [...new Set([...(kept.names ?? was.cu), ...now.cu])] // cu, by marketplace
  const lost = was.cu.filter(name => !now.cu.includes(name))
  const back = kept.names.every(name => now.cu.includes(name))
  // a repository's settings can name any marketplace: only a plain name is repeated
  const plain = lost.map(name => (/^cu(@[\w.-]{1,64})?$/.test(name) ? name : 'cu@(odd name)'))
  const fact = `the settings no longer enable ${plain.join(', ')}`
  await mark('cu', lost.length > 0, back, fact, among(now.settings))
  const off = 'disableAllHooks switches off every hook, both cu guards among them'
  await mark('hooks', was.hooks && !now.hooks, now.hooks, off, among(now.settings))
  kept.now = now
}

// The full check, or what is left of it when that cannot run: then `kept.open` holds the
// changed files until one does.
const weigh = async ($, others, when) => {
  let now
  try {
    // a changed guard file must not answer for itself
    if (!kept.bad.length) now = await ask($, kept.cwd)
  } catch (error) {
    await failed($, error)
  }
  if (!now) {
    // git's config is quiet only while the next check will judge it soon
    const loud = others.filter(f => !QUIET.test(f) || (kept.bad.length && CONFIG.test(f)))
    const text = 'a file the guards depend on changed, and its effect is not known'
    if (loud.length) await say($, text, loud, when)
    return
  }
  kept.tries = 0
  if (kept.now) await compare($, now, kept.open, when)
  else kept.now = now // the first that works: from here on there is something to compare
  kept.open = []
  await watchAlso($, now.watch)
}

const save = $ => $.state.set(HELD, kept).catch(() => {})

const check = async ($, when, first) => {
  const [looks, entries] = await Promise.all([look($, kept.watch), list($)])
  const found = newcomers($.plugin.root, kept.entries, entries)
  const added = found.filter(f => !CACHED.test(f))
  const changed = kept.watch.filter(f => looks[f] !== kept.looks[f])
  const cached = [...changed, ...found].filter(f => CACHED.test(f) && looks[f] !== 'gone')
  const odd = !same(added, kept.added) || cached.length > 0
  if (first && kept.tries) kept.wait -= 1
  const due = first && kept.tries > 0 && kept.wait <= 0 && !kept.bad.length
  if (!changed.length && !odd && !due) return
  kept.looks = looks
  kept.added = added
  if (cached.length) await settle($, cached)
  let mended = false
  if (odd || changed.some(f => f in kept.guard)) {
    const bad = [...(await broken($, looks)), ...added]
    const more = bad.filter(f => !kept.bad.includes(f))
    if (more.length) {
      kept.off.files = 'a guard file of cu is gone, changed or new'
      await say($, kept.off.files, more, when)
    }
    mended = !bad.length && kept.bad.length > 0
    if (!bad.length) delete kept.off.files
    kept.bad = bad
  }
  const others = changed.filter(f => !(f in kept.guard))
  kept.open = [...new Set([...kept.open, ...others])]
  if (others.length || mended || due) await weigh($, others, when)
  await show($).catch(() => {})
  await save($)
}

// One at a time, so that two calls that run together report a change once.
const inTurn = ($, work) => {
  queue = queue.then(work).catch(error => failed($, error).catch(() => {}))
  return queue
}
const begin = ($, cwd) => inTurn($, () => kept ?? start($, cwd))

export const register = on => {
  on('session.start', async ($, e, next) => {
    const [result] = await Promise.all([next(e), begin($, e.cwd)])
    return result
  }).catch(($, e, next) => next(e))

  on('tool.call', async ($, e, next) => {
    await begin($)
    const from = kept.said.length
    await inTurn($, () => check($, 'changed since the last check', true))
    const ran = await next(e)
    await inTurn($, () => check($, 'changed while a call ran'))
    // a sub-agent hears what was found during its call; the main agent hears all
    const notes = kept.said.slice(e.agentId ? from : kept.told)
    if (!notes.length || ran.deny) return ran // a refused call carries no note
    if (!e.agentId) {
      kept.told = kept.said.length
      await save($)
    }
    return { ...ran, context: [...(ran.context ?? []), ...notes] }
  }).catch(($, e, next) => next(e)) // the call's own result, never a second run
}
