// New @mentions of you on the start page (issue 60). The server can't read projects, but it knows when
// each last changed (/api/changed, as late as a minute). The projects that changed since this browser
// last looked are opened in the background, two at a time, without showing you as there; their open
// comments are read, and those that mention you (any name you went by: namesOfMe) are kept with when
// they last did. The start page shows how many did so since you last opened the project, so opening
// it clears that. Nothing on a metered connection, nothing big that this browser has no copy of.
import { Keys } from './crypto'
import { Replica } from './replica'
import { allItems, type Item } from './review'
import { mentions, namesOfMe } from './mention'
import { myName, pastNames } from './myname'
import { projects, type Recent } from './projects'
import { serverOr } from './servers'
import { metered } from './dom'
import { readJson, writeJson } from './store'
import { quiet } from './quiet'

const KEY = 'texloom.mentionsSeen'
/** `looked`: the server's time (s) when it was last looked in; `at`: when each open comment that
 *  mentions you last did (ms, the writer's clock). */
interface Looked { looked: number; at: number[] }
const read = () => readJson<Record<string, Looked>>(KEY, {})

const AT_ONCE = 2
const BIG = 20 * 1024 * 1024 // bytes: not downloaded in the background unless this browser has a copy
const CAUGHT_UP = 60_000

/** How many open comments mention you anew since you last opened this project. `seen`: mentionsSeen(), read once
 *  for a whole list. */
export const mentionsSeen = read
export function newMentions(r: Recent, seen = read()): number {
  return (seen[r.project]?.at ?? []).filter((at) => at > r.at).length
}

/** When an item last mentioned one of `names`: the newest of its text and replies that do (0: none). */
export function mentionedAt(it: Item, names: string[]): number {
  const by = (text: string) => names.some((n) => mentions(text, n))
  return Math.max(0, ...(by(it.text) ? [it.at] : []), ...it.replies.filter((rp) => by(rp.text)).map((rp) => rp.at))
}

let running = false
/** Look in the projects that changed; `found` is called when a project's count or "changed" time did. */
export async function scanMentions(found: () => void): Promise<void> {
  if (running || metered() || !navigator.onLine) return
  running = true
  try {
    const list = projects.list().filter((r) => !r.deleted && r.storage !== 'relay')
    const byServer = new Map<string, Recent[]>()
    for (const r of list) {
      const s = serverOr(r.server)
      byServer.set(s, byServer.get(s) ?? [])
      byServer.get(s)!.push(r)
    }
    const local = new Set(await indexedDB.databases?.().then((d) => d.map((x) => x.name ?? ''), () => []) ?? [])
    const todo: { r: Recent; now: number }[] = []
    for (const [server, rs] of byServer) {
      let got: { now: number; every: number; changed: Record<string, [number, number]> }
      try {
        const res = await fetch(`${server}/api/changed`, { method: 'POST', body: JSON.stringify({ projects: rs.slice(0, 1000).map((r) => r.project) }) })
        if (!res.ok) continue // a server from before this asks nothing
        got = await res.json()
      } catch (e) { quiet('a server that can’t be reached is asked next time', e); continue }
      const seen = read()
      const moved: [string, Partial<Recent>][] = []
      for (const r of rs) {
        const c = got.changed[r.project]
        if (!c) continue
        const [at, bytes] = c, was = seen[r.project]
        if (at * 1000 > (r.modified ?? 0)) moved.push([r.project, { modified: Math.round(at * 1000) }]) // a collaborator's change too
        // changes in the minute after `at` aren't recorded: looked at before that minute was over, look again
        const due = was ? at + got.every > was.looked : at * 1000 > r.at
        if (due && (bytes <= BIG || local.has(`texloom-doc-${r.project}`))) todo.push({ r, now: got.now })
      }
      if (moved.length) { projects.updateAll(moved); found() }
    }
    const next = async (): Promise<void> => {
      const job = todo.shift()
      if (!job) return
      if (await lookIn(job.r, job.now)) found()
      return next()
    }
    await Promise.all(Array.from({ length: AT_ONCE }, next))
  } finally { running = false }
}

/** Open one project in the background and note its comments that mention you. True if the count changed. */
async function lookIn(r: Recent, now: number): Promise<boolean> {
  let keys: Keys | null = null
  try { keys = Keys.fromFragment('#' + r.fragment) } catch { return false }
  if (!keys) return false
  const rep = new Replica(keys, serverOr(r.server), 'live')
  rep.awareness.setLocalState(null) // not shown as there
  try {
    await rep.open()
    if (!await rep.caughtUp(CAUGHT_UP)) return false
    const names = namesOfMe(rep, myName.get(), pastNames.get())
    const at = allItems(rep).filter((it) => !it.resolved).map((it) => mentionedAt(it, names)).filter((x) => x > 0)
    const seen = read(), before = newMentions(r)
    seen[r.project] = { looked: now, at }
    writeJson(KEY, seen)
    return newMentions(r) !== before
  } catch (e) {
    quiet('a project that can’t be opened now is looked in next time', e)
    return false
  } finally { await rep.close() }
}
