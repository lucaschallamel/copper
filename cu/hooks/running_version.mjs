// Puts "COPPER <version>" on a row above the person's own terminal status line
// (US-424). The version is the loaded plugin's, so an open session keeps showing the
// one it runs after an update, until it is reloaded or restarted. `more` follows it.
export const register = (on, more = '') => {
  let label

  on('ui.render', { component: 'StatusLine' }, async ($, e, next) => {
    if (!label) {
      const manifest = await $.fs.read(`${$.plugin.root}/.claude-plugin/plugin.json`)
      const { version } = JSON.parse(manifest)
      if (!version) return next(e)
      label = `COPPER ${version}${more}`
    }
    const { text: own, maxRows } = e.props
    // Claude Code cuts a changed text at `maxRows` rows, an unchanged one never: with
    // no row to spare, the person's text goes on as it is, without the version.
    if (own && !(own.split('\n').length < maxRows)) return next(e)
    const text = own ? `${label}\n${own}` : label
    return next({ ...e, props: { ...e.props, text } })
  }).catch(($, e, next) => next(e)) // no version: the person's line as it was
}
