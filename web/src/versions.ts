// Saved versions. A Yjs snapshot lists everything deleted so far, and the document never
// forgets anything stored in it, so keeping a whole snapshot per version made documents
// grow with the square of their history. So versions are a chain: each link holds only
// what changed since the link it builds on. No DOM here, so scripts/check-versions.mjs can
// test it.
import * as Y from 'yjs'
import type { Replica } from './replica'
import { quiet } from './quiet'

/** Every link stays: later versions are built on it. Removing a version only unlists it. */
export interface Link { id: string; base: string | null; snap: Uint8Array }
/** `sum`: the project's files then (filesSum), so an automatic version the same as the one
 *  before isn't saved; versions from before it was kept have none. */
export interface Version { at: number; by: string; label?: string; auto?: boolean; link: string; sum?: string }
type Saved = Pick<Replica, 'doc' | 'versions' | 'versionChain'>
type Deletions = ReturnType<typeof Y.createDeleteSet>

const MAX_AUTO = 300
const HOUR = 3600_000, DAY = 24 * HOUR
/** At most one automatic version per project in this long, whoever's editing. */
export const AUTO_GAP = 15 * 60_000

/** The automatic versions to unlist, thinned out with age: all from the last day, the newest in
 *  each hour for a week, the newest each day before that, and never more than MAX_AUTO. */
export function thinned(autos: Version[], now: number): Set<Version> {
  const drop = new Set<Version>(), seen = new Set<string>()
  for (const v of [...autos].sort((a, b) => b.at - a.at)) {
    const age = now - v.at
    if (age < DAY) continue
    const slot = age < 7 * DAY ? `h${Math.floor(v.at / HOUR)}` : `d${Math.floor(v.at / DAY)}`
    if (seen.has(slot)) drop.add(v); else seen.add(slot)
  }
  const kept = autos.filter((v) => !drop.has(v)).sort((a, b) => a.at - b.at)
  for (const v of kept.slice(0, Math.max(0, kept.length - MAX_AUTO))) drop.add(v)
  return drop
}
const FULL_EVERY = 64 // every so many links, one holds the whole snapshot, so rebuilding one stays bounded

/** The deletions in `now` that aren't in `had`. Both sorted and merged, as Yjs makes them. */
function newDeletions(now: Deletions, had: Deletions): Deletions {
  const out = Y.createDeleteSet()
  now.clients.forEach((items, client) => {
    const old = had.clients.get(client) ?? []
    const kept: { clock: number; len: number }[] = []
    let first = 0
    for (const { clock, len } of items) {
      const end = clock + len
      let at = clock
      while (first < old.length && old[first].clock + old[first].len <= at) first++
      for (let i = first; i < old.length && old[i].clock < end; i++) {
        if (old[i].clock > at) kept.push({ clock: at, len: old[i].clock - at })
        at = Math.max(at, old[i].clock + old[i].len)
      }
      if (at < end) kept.push({ clock: at, len: end - at })
    }
    if (kept.length) out.clients.set(client, kept as typeof items)
  })
  return out
}

function newClocks(now: Map<number, number>, had: Map<number, number>): Map<number, number> {
  return new Map([...now].filter(([client, clock]) => clock > (had.get(client) ?? 0)))
}

const indexOf = (chain: Y.Array<Link>) => new Map(chain.toArray().map((l) => [l?.id, l]))

function combine(parts: Y.Snapshot[]): Y.Snapshot {
  const clocks = new Map<number, number>()
  for (const p of parts) p.sv.forEach((clock, client) => clocks.set(client, Math.max(clock, clocks.get(client) ?? 0)))
  return Y.createSnapshot(Y.mergeDeleteSets(parts.map((p) => p.ds)), clocks)
}

/** The whole snapshot at a link (everything from there back to a link that needs no base), and how many bases back that went. */
function rebuildAt(links: Map<string, Link>, id: string): { snap: Y.Snapshot; depth: number } {
  const parts: Y.Snapshot[] = [], seen = new Set<string>()
  for (let at: string | null = id; at !== null;) {
    const link = links.get(at)
    if (!link || seen.has(at)) throw new Error('a link in its chain is missing')
    seen.add(at)
    parts.push(Y.decodeSnapshot(link.snap))
    at = link.base
  }
  return { snap: combine(parts), depth: parts.length - 1 }
}

/** The newest link's whole snapshot, kept from the last save, so the next save needn't rebuild
 *  the chain (which grows with every save). Only while that link is still the newest. */
const tipCache = new WeakMap<Y.Array<Link>, { id: string; snap: Y.Snapshot; depth: number }>()

/** A link for `now`. If the chain can't reproduce `now` exactly (damaged, or it knows of
 *  deletions this device hasn't seen yet), the link holds the whole snapshot instead. */
export function nextLink(chain: Y.Array<Link>, now: Y.Snapshot): Link {
  const id = crypto.randomUUID().slice(0, 13)
  try {
    const tip = chain.get(chain.length - 1)
    const cached = tipCache.get(chain)
    const { snap: had, depth } = cached?.id === tip.id ? cached : rebuildAt(indexOf(chain), tip.id)
    if (depth + 1 < FULL_EVERY) {
      const snap = Y.encodeSnapshot(Y.createSnapshot(newDeletions(now.ds, had.ds), newClocks(now.sv, had.sv)))
      if (Y.equalSnapshots(combine([had, Y.decodeSnapshot(snap)]), now)) {
        tipCache.set(chain, { id, snap: now, depth: depth + 1 })
        return { id, base: tip.id, snap }
      }
    }
  } catch (e) { quiet('an empty or damaged chain: start again from a whole snapshot', e) }
  tipCache.set(chain, { id, snap: now, depth: 0 })
  return { id, base: null, snap: Y.encodeSnapshot(now) }
}

/** Names given to versions after they were saved, by version (time and author). A map, so
 *  two people renaming the same version at once end with one name, not two copies of it.
 *  An empty name removes the name. */
const versionNames = (r: Pick<Replica, 'doc'>) => r.doc.getMap<string>('versionNames')
export const observeNames = (r: Pick<Replica, 'doc'>, fn: () => void) => versionNames(r).observe(fn)
const versionKey = (v: Pick<Version, 'at' | 'by'>) => `${v.at}:${v.by}`
export function versionLabel(r: Pick<Replica, 'doc'>, v: Version): string | undefined {
  const n = versionNames(r).get(versionKey(v))
  return typeof n === 'string' ? n || undefined : v.label
}
export function nameVersion(r: Pick<Replica, 'doc'>, v: Version, label: string) {
  versionNames(r).set(versionKey(v), label.trim().slice(0, 120))
}

/** A fingerprint of the project's files: every text and stored file, with its path (not empty
 *  folders, which History doesn't show). 64 bits: two 32-bit hashes of the same characters. */
export function filesSum(doc: Y.Doc): string {
  let h1 = 0x9e3779b9, h2 = 0x85ebca6b
  const feed = (s: string) => {
    for (let i = 0; i < s.length; i++) {
      const c = s.charCodeAt(i)
      h1 = Math.imul(h1 ^ c, 2654435761); h2 = Math.imul(h2 ^ c, 1597334677)
    }
    h1 = Math.imul(h1 ^ 0xffff, 2654435761); h2 = Math.imul(h2 ^ 0xffff, 1597334677) // ends each part: "ab"+"c" isn't "a"+"bc"
  }
  const files = doc.getMap<Y.Text>('files'), bin = doc.getMap<{ h: string }>('bin')
  for (const p of [...files.keys()].sort()) { feed(p); feed('t'); feed(files.get(p)!.toString()) }
  for (const p of [...bin.keys()].sort()) { feed(p); feed('b'); feed(String(bin.get(p)?.h)) }
  const mix = (a: number, b: number) => (Math.imul(a ^ (a >>> 16), 2246822507) ^ Math.imul(b ^ (b >>> 13), 3266489909)) >>> 0
  return mix(h1, h2).toString(16).padStart(8, '0') + mix(h2, h1).toString(16).padStart(8, '0')
}

/** The newest version listed (by time: versions saved while apart can be listed out of order; of two at the same time, the later listed). */
export const newestVersion = (r: Pick<Replica, 'versions'>): Version | undefined =>
  (r.versions.toArray() as Version[]).filter((v) => v?.link).reduce<Version | undefined>((a, v) => (!a || v.at >= a.at ? v : a), undefined)

/** Save a version of the project as it is. An automatic one isn't saved if the files are just
 *  as in the newest version (someone typed and deleted it again, or a second person's page
 *  saved what the first had: their clocks apart, it can't tell). Returns whether it saved. */
export function saveVersion(r: Saved, by: string, label?: string, auto = false): boolean {
  const sum = filesSum(r.doc)
  if (auto && !label && newestVersion(r)?.sum === sum) return false
  const link = nextLink(r.versionChain, Y.snapshot(r.doc))
  r.doc.transact(() => {
    r.versionChain.push([link])
    r.versions.push([{ at: Date.now(), by, ...(label ? { label } : {}), ...(auto ? { auto: true } : {}), link: link.id, sum }])
    // automatic versions thin out with age; named ones (also named later) are kept forever
    const drop = thinned(r.versions.toArray().filter((v: any) => v?.auto && !versionLabel(r, v)), Date.now())
    for (let i = r.versions.length - 1; i >= 0 && drop.size; i--) {
      if (drop.delete(r.versions.get(i))) r.versions.delete(i, 1)
    }
  })
  return true
}

/** The project as it was at a version (a read-only Y.Doc). */
export function docAt(r: Saved, v: Version): Y.Doc {
  return Y.createDocFromSnapshot(r.doc, rebuildAt(indexOf(r.versionChain), v.link).snap)
}
