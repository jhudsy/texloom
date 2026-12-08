import { textStore } from './accounts'
// The name shown to collaborators. It follows the project list to this person's other browsers
// (listsync.ts), so it carries when it was set: the latest one wins.
export const NAME_CHANGED = 'texloom-name-changed'

const kept = textStore('texloom.name')
export const myName = {
  get: kept.get,
  /** When it was set here (0: before this was recorded). */
  at: kept.at,
  set(v: string, at = Date.now(), quietly = false) {
    const was = kept.get()
    kept.set(v, at)
    if (was.trim() && !same(was, v)) pastNames.add(was)
    if (!quietly) window.dispatchEvent(new Event(NAME_CHANGED))
  },
}

const same = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase()
const MAX_PAST = 20

/** The names you went by before (newest first): a mention of one is still of you (issue 60). They
 *  follow the list as your name does; each browser adds the name it had when it changes, so one that
 *  missed a rename still knows the name before it. */
const keptPast = textStore('texloom.pastNames')
export const pastNames = {
  get(): string[] {
    try { const v = JSON.parse(keptPast.get() || '[]'); return Array.isArray(v) ? v.filter((n): n is string => typeof n === 'string' && !!n.trim()) : [] } catch { return [] }
  },
  at: keptPast.at,
  /** As the list carries it (JSON). */
  text: () => keptPast.get(),
  setText(v: string, at: number) { keptPast.set(v, at) },
  add(name: string) {
    const now = myName.get()
    const list = [name.trim(), ...pastNames.get()].filter((n, i, all) => !same(n, now) && all.findIndex((m) => same(m, n)) === i).slice(0, MAX_PAST)
    keptPast.set(JSON.stringify(list))
  },
}

/** Every name a mention of you may use: your name, then the ones before it. */
export const myNames = (): string[] => [myName.get(), ...pastNames.get()].filter((n) => n.trim())
