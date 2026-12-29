// The one module Claude Code loads for `cu` (it refuses a second entry). A part that
// fails to start does not stop the other; one that cannot be loaded stops both.
import { register as guardWatch } from './guard_watch.mjs'
import { register as runningVersion } from './running_version.mjs'

export const register = on => {
  let lost = ''
  try {
    guardWatch(on)
  } catch {
    // both guards still work, but nobody would hear of a lost one: say so beside the version
    lost = ' (guard watch did not start)'
  }
  runningVersion(on, lost)
}
