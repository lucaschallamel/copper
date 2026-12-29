// What `hooks/guard_watch.mjs` keeps for the session (US-426). `claude plugin validate`
// refuses a module that saves a value its plugin does not declare here.
export type GuardAnswer = {
  cwd: string
  hook: { on: boolean; files: Record<string, string | null> }
  cu: string[]
  hooks: boolean
  settings: string[]
  watch: string[]
}
export type GuardWatch = {
  root: string // the plugin folder the session runs
  cwd: string // where the session started
  entries: Record<string, string[] | null | false> // the names its guard folders may hold
  guard: Record<string, string> // its guard files, with a hash of each
  bad: string[] // those that are gone or changed, and new ones
  added: string[] // the new ones
  open: string[] // changed files no full check has judged yet
  watch: string[]
  looks: Record<string, string>
  now?: GuardAnswer
  names?: string[] // every name `cu` was enabled under
  said: string[] // notes for the agent
  told: number // how many the main agent has had
  off: Record<string, string> // what no longer guards
  shown?: boolean
  tries: number // full checks that failed since the last one that worked
  wait: number // calls until the next try
}

declare module 'claude-code' {
  interface PluginState {
    cu: { guardWatch: GuardWatch }
  }
}
