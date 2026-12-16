// History: automatic and named versions (Yjs snapshots), viewing a past version,
// comparing it with now or with another version, restoring files, and who wrote which line.
import * as Y from 'yjs'
import type { Replica } from './replica'
import { h, askText, saveFile } from './dom'
import { diffLines, diffStats, type Op } from './diff'
import { wordDiff } from './worddiff'
import { fileBase, projectZip, putText, safeName } from './projectfiles'
import { t, tn, locale } from './i18n'
import { AUTO_GAP, docAt, nameVersion, observeNames, saveVersion, versionLabel, type Version } from './versions'

const AUTO_IDLE = 2 * 60_000 // auto-save after this long without local edits

/** Save an automatic version after a pause in local editing, and when leaving the page, but at
 *  most one per AUTO_GAP for the project: with several people editing, each used to save their own
 *  on every pause and the list filled up. Only this person's changes to files and folders count
 *  (saving a version changes the document too); a version anyone saves after them covers them. */
export function autoSave(r: Replica, by: () => string) {
  if (!r.keys.writable) return
  let dirty = false, last = 0
  const changed = (tx: Y.Transaction) => { if (tx.local) { dirty = true; last = Date.now() } }
  r.files.observeDeep((_events, tx) => changed(tx))
  r.bin.observe((_event, tx) => changed(tx))
  r.dirs.observe((_event, tx) => changed(tx))
  const newest = () => Math.max(0, ...r.versions.toArray().map((v) => Number(v?.at) || 0))
  r.versions.observe(() => { if (newest() >= last) dirty = false }) // someone saved one since: it has these changes
  const flush = () => { if (dirty && Date.now() - newest() >= AUTO_GAP) { dirty = false; saveVersion(r, by(), undefined, true) } }
  setInterval(() => { if (dirty && Date.now() - last > AUTO_IDLE) flush() }, 30_000)
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flush() })
}

type Snap = { files: Map<string, string>; bin: Map<string, { h: string; size: number }> }
function contents(d: Y.Doc): Snap {
  const files = new Map<string, string>(), bin = new Map<string, { h: string; size: number }>()
  d.getMap<Y.Text>('files').forEach((t, p) => files.set(p, t.toString()))
  d.getMap<{ h: string; size: number }>('bin').forEach((b, p) => bin.set(p, b))
  return { files, bin }
}

// ---------------------------------------------------------------------------
// Who wrote this: the author of most characters on each line.
// ---------------------------------------------------------------------------
export function lineAuthors(yt: Y.Text): number[] {
  const owners: number[] = [] // per character
  let item = (yt as any)._start as Y.Item | null
  while (item) {
    if (!item.deleted && item.content instanceof Y.ContentString) {
      const n = item.length
      for (let i = 0; i < n; i++) owners.push(item.id.client)
    }
    item = item.right
  }
  const text = yt.toString()
  const out: number[] = []
  let start = 0
  for (const line of text.split('\n')) {
    const counts = new Map<number, number>()
    for (let i = start; i < start + line.length; i++) counts.set(owners[i], (counts.get(owners[i]) ?? 0) + 1)
    let best = -1, bestN = -1 // -1: empty line, nobody to credit
    for (const [c, n] of counts) if (n > bestN) { best = c; bestN = n }
    out.push(best)
    start += line.length + 1
  }
  return out
}

// ---------------------------------------------------------------------------
// Panel
// ---------------------------------------------------------------------------
export interface HistoryHost {
  replica: Replica
  writable: boolean
  userName: () => string
  showAuthors: (on: boolean) => void
  openFile: (path: string) => void
}

const when = (at: number) => new Date(at).toLocaleString(locale, { dateStyle: 'medium', timeStyle: 'short' })
const whenDay = (at: number) => new Date(at).toLocaleDateString(locale, { dateStyle: 'medium' })
const dayOf = (at: number) => new Date(at).toDateString()

// what happened to a file since a version (the key is also its CSS class)
const STATUS: Record<string, string> = {
  changed: t('changed'), deleted: t('deleted since'), added: t('added since'), 'changed-file': t('changed (file)'), 'changed-type': t('changed type'),
}

export function createHistoryPanel(host: HistoryHost): HTMLElement {
  const r = host.replica
  const list = h('ul', { class: 'versions' })
  const detail = h('div', { class: 'version-detail' })
  const authorsChk = h('input', { type: 'checkbox', 'aria-label': t('Show who wrote each line'), onchange: (e: any) => host.showAuthors(e.target.checked) })
  let selected: Version | null = null
  let against: Version | null = null // the version the selected one is compared with (null: now)
  let filter: 'all' | 'named' = 'all'
  const open = new Set<string>() // days whose automatic versions are shown one by one

  const filterSel = h('select', { 'aria-label': t('Which versions'), onchange: (e: any) => { filter = e.target.value; render() } },
    h('option', { value: 'all' }, t('All versions')), h('option', { value: 'named' }, t('Named only')))

  const panel = h('div', { class: 'history' },
    h('div', { class: 'ai-bar' },
      host.writable ? h('button', { class: 'primary', onclick: async () => {
        const label = (await askText(t('Name this version (e.g. “Submitted to journal”):'), '', 120))?.trim()
        if (label) saveVersion(r, host.userName(), label.slice(0, 120))
      } }, t('Save version…')) : null,
      filterSel,
      h('span', { class: 'spacer' }),
      h('label', { class: 'check small' }, authorsChk, t('Who wrote this'))),
    h('div', { class: 'history-body' }, list, detail))

  function render() {
    const all = r.versions.toArray().filter((v) => v?.link) as Version[]
    const shown = all.filter((v) => filter === 'all' || versionLabel(r, v)).sort((a, b) => b.at - a.at)
    if (!shown.length) {
      list.replaceChildren(h('li', { class: 'muted small' },
        all.length ? t('No named versions yet.') : t('No versions yet. Versions are saved automatically a couple of minutes after you stop editing; use “Save version…” to name one.')))
      return
    }
    const row = (v: Version, inGroup = false) => { const label = versionLabel(r, v); return h('li', {
      class: `${v === selected ? 'active' : ''} ${v === against ? 'compared' : ''} ${label ? 'named' : ''} ${inGroup ? 'grouped' : ''}`,
      onclick: () => { selected = v; against = null; render(); showVersion(v) },
    },
      h('div', { class: 'vlabel' }, label ? `★ ${label}` : t('Auto-saved')),
      h('div', { class: 'muted small' }, `${when(v.at)} · ${v.by}`)) }
    // named versions one by one; automatic ones between them folded by day
    const rows: HTMLElement[] = []
    for (let i = 0; i < shown.length;) {
      const v = shown[i]
      if (versionLabel(r, v)) { rows.push(row(v)); i++; continue }
      const day = dayOf(v.at), run: Version[] = []
      while (i < shown.length && !versionLabel(r, shown[i]) && dayOf(shown[i].at) === day) run.push(shown[i++])
      if (run.length === 1) { rows.push(row(run[0])); continue }
      const key = `${day}:${run[0].at}`, unfolded = open.has(key) || run.includes(selected!) || run.includes(against!)
      rows.push(h('li', { class: 'vgroup', 'aria-expanded': String(unfolded), onclick: () => { if (unfolded) open.delete(key); else open.add(key); render() } },
        h('div', { class: 'vlabel' }, `${unfolded ? '▾' : '▸'} ${tn(run.length, '{{n}} auto-saved version', '{{n}} auto-saved versions')}`),
        h('div', { class: 'muted small' }, `${whenDay(run[0].at)} · ${[...new Set(run.map((x) => x.by))].join(', ')}`)))
      if (unfolded) rows.push(...run.map((x) => row(x, true)))
    }
    list.replaceChildren(...rows)
  }

  /** The two sides compared: the older on the left (red), the newer on the right (green). */
  type Side = { snap: Snap; at: number | null } // at null: now
  function sides(v: Version, mine: Snap): [Side, Side] {
    if (!against) return [{ snap: mine, at: v.at }, { snap: contents(r.doc), at: null }]
    const other = { snap: contents(docAt(r, against)), at: against.at }, self = { snap: mine, at: v.at }
    return against.at < v.at ? [other, self] : [self, other]
  }

  function compareMenu(v: Version) {
    const others = (r.versions.toArray().filter((x) => x?.link && x !== v) as Version[]).sort((a, b) => b.at - a.at)
    const sel = h('select', { 'aria-label': t('Compare with'), onchange: (e: any) => {
      against = others[Number(e.target.value)] ?? null; render(); showVersion(v)
    } }, h('option', { value: '-1' }, t('Now')),
      ...others.map((x, i) => h('option', { value: String(i), selected: x === against }, `${versionLabel(r, x) ?? t('Auto-saved')} · ${when(x.at)} · ${x.by}`)))
    return h('label', { class: 'vcompare small' }, t('Compare with:'), sel)
  }

  function showVersion(v: Version) {
    let past: Snap, old: Side, neu: Side
    try { past = contents(docAt(r, v)); [old, neu] = sides(v, past) } catch (e) {
      detail.replaceChildren(h('p', { class: 'err' }, t('This version can’t be reconstructed ({{error}}).', { error: e })))
      return
    }
    const paths = [...new Set([...old.snap.files.keys(), ...old.snap.bin.keys(), ...neu.snap.files.keys(), ...neu.snap.bin.keys()])].sort()
    const rows: HTMLElement[] = []
    for (const p of paths) {
      const a = old.snap.files.get(p), b = neu.snap.files.get(p)
      const ab = old.snap.bin.get(p), bb = neu.snap.bin.get(p)
      let status = '', stats = ''
      if (a !== undefined && b !== undefined) {
        if (a === b) continue
        const d = diffStats(diffLines(a, b)); status = 'changed'; stats = `+${d.added} −${d.removed}`
      } else if ((a !== undefined || ab) && b === undefined && !bb) status = 'deleted'
      else if (a === undefined && !ab && (b !== undefined || bb)) status = 'added'
      else if (ab && bb) { if (ab.h === bb.h) continue; status = 'changed-file' }
      else status = 'changed-type'
      rows.push(h('li', { onclick: () => showFile(v, p, past, old, neu) },
        h('span', { class: 'path' }, p), h('span', { class: `vstat ${status.split('-')[0]}` }, `${STATUS[status]} ${stats}`)))
    }
    const between = { a: when(old.at!), b: neu.at === null ? '' : when(neu.at) }
    detail.replaceChildren(
      h('div', { class: 'vhead' },
        h('div', {}, h('b', {}, versionLabel(r, v) ?? t('Auto-saved')), h('div', { class: 'muted small' }, `${when(v.at)} · ${v.by}`)),
        host.writable ? h('button', { title: t('Give this version a name (named versions are kept for good)'), onclick: () => rename(v) }, versionLabel(r, v) ? t('Rename…') : t('Name…')) : null,
        h('button', { title: t('The project’s files as they were in this version, without changing the project'),
          onclick: (e: Event) => download(v, past, e.currentTarget as HTMLButtonElement) }, t('Download .zip')),
        host.writable ? h('button', { onclick: () => restoreAll(past) }, t('Restore all files…')) : null),
      compareMenu(v),
      h('p', { class: 'muted small' }, !against
        ? (rows.length ? t('Changed since this version (click a file to compare):') : t('Nothing has changed since this version.'))
        : (rows.length ? t('Changed from {{a}} to {{b}} (click a file to compare):', between) : t('The two versions are the same.'))),
      h('ul', { class: 'vfiles' }, ...rows))
  }

  async function download(v: Version, past: Snap, btn: HTMLButtonElement) {
    btn.disabled = true
    try {
      const { zip, missing } = await projectZip(r, past)
      const d = new Date(v.at), two = (n: number) => String(n).padStart(2, '0')
      const stamp = `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}-${two(d.getHours())}${two(d.getMinutes())}`
      saveFile(`${fileBase(r)}-${safeName(versionLabel(r, v) ?? '', stamp)}.zip`, zip, 'application/zip')
      if (missing.length) alert(t('These files weren’t included because their content isn’t available yet (offline, and no collaborator online has them):\n\n{{files}}', { files: missing.join('\n') }))
    } finally { btn.disabled = false }
  }

  async function rename(v: Version) {
    const was = versionLabel(r, v)
    const label = await askText(was ? t('Rename this version (leave empty to remove the name):') : t('Name this version (e.g. “Submitted to journal”):'), was ?? '', 120)
    if (label === null || label.trim() === (was ?? '')) return
    nameVersion(r, v, label)
    if (selected === v) showVersion(v)
  }

  function showFile(v: Version, path: string, past: Snap, old: Side, neu: Side) {
    const a = old.snap.files.get(path), b = neu.snap.files.get(path)
    const back = h('button', { onclick: () => showVersion(v) }, t('← Files'))
    const restore = host.writable && (past.files.has(path) || past.bin.has(path))
      ? h('button', { class: 'primary', onclick: () => restoreFile(path, past) }, t('Restore this file')) : null
    const body = a !== undefined || b !== undefined
      ? fullDiff(diffLines(a ?? '', b ?? ''))
      : h('p', { class: 'muted' }, t('Binary file: compare by opening it.'))
    detail.replaceChildren(
      h('div', { class: 'vhead' }, back, h('span', { class: 'path' }, path), restore),
      h('p', { class: 'muted small' }, neu.at === null
        ? t('Red: in the version from {{when}} · Green: now', { when: when(old.at!) })
        : t('Red: in the version from {{when}} · Green: in the version from {{then}}', { when: when(old.at!), then: when(neu.at) })),
      body)
  }

  function restoreFile(path: string, past: Snap) {
    if (!confirm(t('Restore {{path}} to this version? The current text is replaced (and stays in history).', { path }))) return
    r.doc.transact(() => {
      const old = past.files.get(path)
      if (old !== undefined) putText(r, path, old)
      else { r.files.delete(path); r.bin.set(path, past.bin.get(path)!) }
    })
    host.openFile(path)
  }

  function restoreAll(past: Snap) {
    if (!confirm(t('Restore every file to this version? Files added since are removed. Everything stays in history.'))) return
    r.doc.transact(() => {
      for (const p of [...r.files.keys()]) if (!past.files.has(p)) r.files.delete(p)
      for (const p of [...r.bin.keys()]) if (!past.bin.has(p)) r.bin.delete(p)
      past.files.forEach((text, p) => putText(r, p, text))
      past.bin.forEach((b, p) => { if (r.bin.get(p)?.h !== b.h) r.bin.set(p, b) })
    })
    saveVersion(r, host.userName(), t('Restored version from {{when}}', { when: when(selected?.at ?? Date.now()) }))
  }

  r.versions.observe(render)
  observeNames(r, () => { render(); if (selected && detail.querySelector('.vfiles')) showVersion(selected) })
  render()
  return panel
}

/** A changed line: the words that differ marked (as <del> in the old line, <ins> in the new). */
const marked = (text: string, parts: { op: string; text: string }[] | null, which: 'del' | 'ins'): (string | HTMLElement)[] =>
  !parts ? [text || ' '] : parts.filter((p) => p.op === 'eq' || p.op === which).map((p) => p.op === 'eq' ? p.text : h(which, {}, p.text))

/** Removed and added lines that are one line changed in place: paired in order, and only if
 *  they've enough in common for marking the words to help (else the whole lines say it). */
function pairWords(dels: Op[], adds: Op[]): Map<Op, { op: string; text: string }[]> {
  const out = new Map<Op, { op: string; text: string }[]>()
  for (let i = 0; i < Math.min(dels.length, adds.length); i++) {
    const a = dels[i].text, b = adds[i].text
    if (!a.trim() || !b.trim() || a.length + b.length > 40_000) continue
    const parts = wordDiff(a, b)
    const same = parts.reduce((n, p) => n + (p.op === 'eq' ? p.text.length : 0), 0)
    if (same < 0.3 * Math.max(a.length, b.length)) continue
    out.set(dels[i], parts); out.set(adds[i], parts)
  }
  return out
}

/** Diff with long unchanged runs collapsed, and the words changed within a line marked. */
function fullDiff(ops: Op[]): HTMLElement {
  const rows: HTMLElement[] = []
  const C = 3
  const line = (cls: string, n: number | string, ...text: (string | HTMLElement)[]) =>
    rows.push(h('div', { class: `dl ${cls}` }, h('span', { class: 'ln' }, String(n)), h('span', { class: 'lt' }, ...text)))
  for (let i = 0; i < ops.length; i++) {
    const o = ops[i]
    if (o.type !== 'eq') { // a run of changes: its removed lines, then its added ones
      let j = i
      while (j < ops.length && ops[j].type !== 'eq') j++
      const run = ops.slice(i, j), dels = run.filter((x) => x.type === 'del'), adds = run.filter((x) => x.type === 'add')
      const words = pairWords(dels, adds)
      for (const d of dels) line('del', d.a + 1, ...marked(d.text, words.get(d) ?? null, 'del'))
      for (const a of adds) line('add', a.b + 1, ...marked(a.text, words.get(a) ?? null, 'ins'))
      i = j - 1
      continue
    }
    let j = i
    while (j < ops.length && ops[j].type === 'eq') j++
    const run = j - i
    if (run > 2 * C + 1) {
      for (let k = i; k < i + (i === 0 ? 0 : C); k++) line('same', ops[k].b + 1, ops[k].text || ' ')
      rows.push(h('div', { class: 'dl skip' }, tn(run - (i === 0 ? C : 2 * C) + (j === ops.length ? C : 0), '… {{n}} unchanged line', '… {{n}} unchanged lines')))
      for (let k = j - (j === ops.length ? 0 : C); k < j; k++) line('same', ops[k].b + 1, ops[k].text || ' ')
    } else for (let k = i; k < j; k++) line('same', ops[k].b + 1, ops[k].text || ' ')
    i = j - 1
  }
  return h('div', { class: 'diff full' }, ...rows)
}
