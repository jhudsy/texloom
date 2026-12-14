// Comments and suggested changes, anchored to text with Yjs relative positions so they
// stay attached while people edit around them. A suggestion changes nothing until
// someone accepts it.
import { sharedPos, type SharedPos, type ViewPos } from './positions'
import * as Y from 'yjs'
import { StateEffect, StateField, type Extension } from '@codemirror/state'
import { Decoration, EditorView, ViewPlugin, WidgetType, type DecorationSet, type ViewUpdate } from '@codemirror/view'
import type { Replica } from './replica'
import { b64d, b64e, signer } from './crypto'
import { debounce, h } from './dom'
import { t, tn, locale } from './i18n'
import { keyedTitle, withKey } from './keybindings'
import { applyChange, placeOf, reanchor } from './suggestcore'
import { byReading, readingOrder } from './navigate'
import { isWordChar, refine, wordDiff, type DiffOp } from './worddiff'
import { collaborators, mentionPicker, mentionsMe } from './mention'
import { getString, setString } from './store'

export type Kind = 'comment' | 'suggestion'
export interface Item {
  id: string; kind: Kind; file: string; quote: string; text: string; by: string; at: number
  resolved: boolean; outcome?: 'accepted' | 'rejected'; replies: { by: string; at: number; text: string; signed: string | null }[]
  /** The name its signature vouches for (see signedName), or null. */
  signed: string | null
  conflict?: boolean // someone changed the text it replaces while it was being typed (suggest mode)
  merge?: string[] // a note to check a paragraph changed by `by` and these people while apart (merges.ts)
}

// ---- data ---------------------------------------------------------------------
/** What a note says (also shown in the card, in the reader's language). */
export function mergeText(me: string, others: string[]): string {
  return others.length
    ? t('{{me}} and {{others}} both changed this paragraph while working apart, and the changes were merged. Check that it reads as intended.', { me, others: others.join(', ') })
    : t('{{me}} and someone else both changed this paragraph while working apart, and the changes were merged. Check that it reads as intended.', { me })
}

/** Saves what's being typed in suggest mode (suggestmode.ts registers it), so that settling or
 *  listing suggestions sees the latest. */
let flushTyped = () => {}
export const onFlushTyped = (f: () => void) => { flushTyped = f }

// Who wrote an item or reply is signed: its id (or the item's id and the reply's time) with the
// name typed for it, so a signature can't be moved to another one. What it says isn't: changing
// that is an edit of the document like any other. As in texloom/mcp.py.
const enc = new TextEncoder()
const itemMsg = (id: string, by: string) => enc.encode(`${id}\n${by}`)
const replyMsg = (id: string, at: number, by: string) => enc.encode(`${id}\n${at}\n${by}`)
const signIt = (r: Replica, prefix: string, msg: Uint8Array) => (r.keys.writable ? b64e(r.keys.sign(prefix, msg)) : undefined)

/** The name a signature vouches for: a personal link's, as the owner granted it (its `members`
 *  entry; else the one the link carries). Null if unsigned, or signed with the owner's key, which
 *  the shared edit link holds too, so it names no one. */
const checked = new Map<string, ReturnType<typeof signer>>() // signature and message -> who signed
function signedName(r: Replica, prefix: string, msg: Uint8Array, s: unknown): string | null {
  if (typeof s !== 'string') return null
  // (items are read on every keystroke, for the editor's marks: each signature is checked once)
  const key = `${prefix}${s}\n${new TextDecoder().decode(msg)}`
  let who = checked.get(key)
  if (who === undefined) {
    try { who = signer(r.keys.project, new Uint8Array([...enc.encode(prefix), ...msg]), b64d(s)) } catch { who = null }
    if (checked.size > 5000) checked.clear()
    checked.set(key, who)
  }
  if (!who || !('pub' in who)) return null
  const m = r.members.get(who.pub)
  // compat(data 0.4.35): personal links that carry their name (the fallback when `members` has none); not converted: links are in people's hands
  const name = m && r.keys.grantValid(who.pub, String(m.name ?? ''), m.g) ? String(m.name) : who.name
  return name ? name.slice(0, 64) : null
}

/** An author's name: with ✓ when a personal link's signature vouches for it. */
function author(by: string, signed: string | null): HTMLElement {
  if (!signed) return h('span', { title: t('A name anyone with an edit link could type: not checked.') }, by)
  return h('span', { class: 'signed', title: signed === by ? t('Signed with {{name}}’s personal link.', { name: signed })
    : t('Written as “{{by}}”, with {{name}}’s personal link.', { by, name: signed }) }, `${by} ✓`)
}

/** `quote`: the text it's about, when that's no longer in the file (a comment saved after it was deleted). */
export function addItem(r: Replica, kind: Kind, file: string, from: number, to: number, text: string, by: string, quote?: string): string | null {
  const yt = r.files.get(file)
  if (!yt || to < from) return null
  const id = crypto.randomUUID()
  const m = new Y.Map<any>()
  r.doc.transact(() => {
    m.set('kind', kind); m.set('file', file); m.set('text', text.slice(0, 20000)); m.set('by', by); m.set('at', Date.now())
    m.set('quote', (quote ?? yt.toString().slice(from, to)).slice(0, 20000)); m.set('resolved', false)
    m.set('start', Y.encodeRelativePosition(Y.createRelativePositionFromTypeIndex(yt, from)))
    m.set('end', Y.encodeRelativePosition(Y.createRelativePositionFromTypeIndex(yt, to, -1)))
    m.set('replies', new Y.Array())
    const s = signIt(r, 'review:', itemMsg(id, by))
    if (s) m.set('s', s)
    r.review.set(id, m)
  })
  return id
}

export function itemOf(r: Replica, id: string): Item | null {
  const m = r.review.get(id)
  if (!(m instanceof Y.Map)) return null
  const replies = m.get('replies')
  const by = String(m.get('by') ?? '?').slice(0, 64)
  return {
    id, kind: m.get('kind') === 'suggestion' ? 'suggestion' : 'comment', file: String(m.get('file') ?? ''),
    quote: String(m.get('quote') ?? ''), text: String(m.get('text') ?? ''), by,
    signed: signedName(r, 'review:', itemMsg(id, String(m.get('by') ?? '')), m.get('s')),
    at: Number(m.get('at')) || 0, resolved: !!m.get('resolved'), outcome: m.get('outcome'), conflict: !!m.get('conflict'),
    merge: Array.isArray(m.get('merge')) ? (m.get('merge') as unknown[]).filter((x): x is string => typeof x === 'string').map((x) => x.slice(0, 64)).slice(0, 20) : undefined,
    replies: replies instanceof Y.Array ? replies.toArray().filter((x: any) => x && typeof x.text === 'string')
      .map((x: any) => ({ by: String(x.by ?? '?'), at: Number(x.at) || 0, text: x.text, signed: signedName(r, 'reply:', replyMsg(id, Number(x.at) || 0, String(x.by ?? '')), x.s) })) : [],
  }
}

export function removeItem(r: Replica, id: string) {
  flushTyped()
  r.review.delete(id)
}

/** An item as stored, to put back after someone deleted it: every field as it was (its signature
 *  still holds: it signs the id and the name), replies as a list. */
type Stored = Map<string, unknown>
function storedOf(r: Replica, id: string): Stored | null {
  const m = r.review.get(id)
  return m instanceof Y.Map ? new Map([...m.entries()].map(([k, v]) => [k, v instanceof Y.Array ? v.toArray() : v])) : null
}
function restoreItem(r: Replica, id: string, stored: Stored) {
  if (r.review.has(id)) return
  r.doc.transact(() => {
    const m = new Y.Map<any>()
    for (const [k, v] of stored) m.set(k, k === 'replies' ? Y.Array.from(Array.isArray(v) ? v : []) : v)
    m.set('resolved', false); m.delete('outcome')
    r.review.set(id, m)
  })
}

/** Every comment and suggestion, including what's just been typed in suggest mode. */
export function listItems(r: Replica): Item[] {
  flushTyped()
  return allItems(r)
}

export function allItems(r: Replica): Item[] {
  return [...r.review.keys()].map((id) => itemOf(r, id)).filter((x): x is Item => !!x)
}

/** Current [from, to) of an item in its file, or null if its text is gone. */
export function rangeOf(r: Replica, id: string): { from: SharedPos; to: SharedPos } | null {
  const m = r.review.get(id)
  const yt = m instanceof Y.Map ? r.files.get(m.get('file')) : undefined
  const at = yt && placeOf(r.doc, yt, m!)
  return at ? { from: sharedPos(at.a), to: sharedPos(at.b) } : null
}

export function reply(r: Replica, id: string, text: string, by: string) {
  const m = r.review.get(id)
  const arr = m?.get('replies')
  if (!(arr instanceof Y.Array) || !text.trim()) return
  const at = Date.now(), s = signIt(r, 'reply:', replyMsg(id, at, by))
  arr.push([{ by, at, text: text.trim().slice(0, 20000), ...(s ? { s } : {}) }])
}

export function setResolved(r: Replica, id: string, resolved: boolean, outcome?: 'accepted' | 'rejected') {
  flushTyped()
  const m = r.review.get(id)
  if (!m) return
  r.doc.transact(() => { m.set('resolved', resolved); if (outcome) m.set('outcome', outcome); else m.delete('outcome') })
}

/** Acting on several items at once (issues #34, #35): one change for everyone, undone in one step. */
export const BULK = Symbol('review-bulk')

/** Resolve the open comments and reject the open suggestions among `ids` (resolve: comments only). */
export function resolveMany(r: Replica, ids: string[], what: 'resolve' | 'reject'): number {
  flushTyped()
  let n = 0
  r.doc.transact(() => {
    for (const id of ids) {
      const m = r.review.get(id)
      if (!(m instanceof Y.Map) || m.get('resolved')) continue
      const suggestion = m.get('kind') === 'suggestion'
      if (what === 'resolve' ? suggestion : !suggestion) continue
      m.set('resolved', true)
      if (what === 'reject') m.set('outcome', 'rejected')
      n++
    }
  }, BULK)
  return n
}

/** Accept the open suggestions among `ids` whose text is still as suggested; the others are left
 *  for one at a time (Accept asks about each). Returns how many were applied and left. */
export function acceptMany(r: Replica, ids: string[]): { applied: number; left: number } {
  flushTyped()
  let applied = 0, left = 0
  r.doc.transact(() => {
    for (const id of ids) {
      const it = itemOf(r, id), rg = rangeOf(r, id)
      if (!it || it.kind !== 'suggestion' || it.resolved) continue
      const yt = r.files.get(it.file)
      if (!yt || !rg || it.conflict || yt.toString().slice(rg.from, rg.to) !== it.quote) { left++; continue }
      applyChange(yt, rg.from, it.quote, it.text)
      const m = r.review.get(id)!
      m.set('resolved', true); m.set('outcome', 'accepted')
      applied++
    }
  }, BULK)
  return { applied, left }
}

/** Apply a suggestion. Returns a message if it couldn't be applied cleanly. */
export function accept(r: Replica, id: string): string | null {
  flushTyped()
  const it = itemOf(r, id), rg = rangeOf(r, id)
  const yt = it && r.files.get(it.file)
  if (!it || !yt || !rg) return t('The text this suggestion refers to no longer exists.')
  const current = yt.toString().slice(rg.from, rg.to)
  if ((current !== it.quote || it.conflict) && !confirm(t('The text has changed since this was suggested.\n\nNow: “{{now}}”\nSuggested replacement: “{{suggested}}”\n\nApply anyway?', { now: current.slice(0, 200), suggested: it.text.slice(0, 200) }))) return null
  r.doc.transact(() => {
    if (current === it.quote) applyChange(yt, rg.from, it.quote, it.text) // only the words that differ
    else { yt.delete(rg.from, rg.to - rg.from); if (it.text) yt.insert(rg.from, it.text) }
    const m = r.review.get(id)!
    m.set('resolved', true); m.set('outcome', 'accepted')
  })
  return null
}

// ---- editor decorations ----------------------------------------------------------
/** How suggestions show in the editor (Settings): 'none', the default, leaves the text as it is
 *  and the changes in the Review tab; 'simple' underlines them, with the details on hover; 'all'
 *  shows removed text struck through and new text inline. Each browser's own choice. */
export type Markup = 'none' | 'simple' | 'all'
export const editorMarkup = (() => {
  const KEY = 'texloom.markup'
  let mode: Markup = 'none'
  const v = getString(KEY)
  if (v === 'simple' || v === 'all') mode = v
  const watchers = new Set<() => void>()
  return {
    mode: () => mode,
    set(v: Markup) {
      mode = v
      setString(KEY, v === 'none' ? null : v)
      watchers.forEach((f) => f())
    },
    watch(f: () => void) { watchers.add(f); return () => { watchers.delete(f) } },
  }
})()

/** A suggestion's change in a sentence, for hovering: “old” → “new”. `by` is null for your own. */
export function changeTitle(by: string | null, quote: string, text: string): string {
  const o = { name: by ?? '', text: (quote || text).slice(0, 300), old: quote.slice(0, 300), new: text.slice(0, 300) }
  if (by === null) return !quote ? t('You suggest adding “{{text}}”', o) : !text ? t('You suggest removing “{{text}}”', o) : t('You suggest “{{old}}” → “{{new}}”', o)
  return !quote ? t('{{name}} suggests adding “{{text}}”', o) : !text ? t('{{name}} suggests removing “{{text}}”', o) : t('{{name}} suggests “{{old}}” → “{{new}}”', o)
}

/** In the simple view: a thin mark where text would be added or removed. */
export class ChangeMark extends WidgetType {
  constructor(readonly kind: 'add' | 'remove', readonly title: string, readonly id: string | null) { super() }
  eq(o: ChangeMark) { return o.kind === this.kind && o.title === this.title && o.id === this.id }
  toDOM() { return h('span', { class: `cm-change-mark ${this.kind}`, title: this.title, ...(this.id ? { 'data-review': this.id } : {}) }) }
  ignoreEvent() { return false }
}

class InsertWidget extends WidgetType {
  constructor(readonly text: string, readonly id: string, readonly by: string) { super() }
  eq(o: InsertWidget) { return o.text === this.text && o.id === this.id && o.by === this.by }
  toDOM() { return h('span', { class: 'cm-suggest-ins', 'data-review': this.id, title: t('{{name}} suggests adding this', { name: this.by }) }, this.text || '⌫') }
}

const setDecos = StateEffect.define<DecorationSet>()
const decoField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update: (v, tr) => { for (const e of tr.effects) if (e.is(setDecos)) return e.value; return v.map(tr.changes) },
  provide: (f) => EditorView.decorations.from(f),
})

/** The text comments are being written about (several can be half-written at once). */
type Pending = { file: string; start: Y.RelativePosition; end: Y.RelativePosition }
const pending = new WeakMap<Replica, Set<Pending>>()
const pendingWatchers = new Set<() => void>()
/** Where the text a comment is being written about is now, or null if its file has gone. */
function placeOfPending(r: Replica, p: Pending): { a: number; b: number } | null {
  const yt = r.files.get(p.file)
  const a = Y.createAbsolutePositionFromRelativePosition(p.start, r.doc), b = Y.createAbsolutePositionFromRelativePosition(p.end, r.doc)
  return yt && a && b && a.type === yt && b.type === yt ? { a: a.index, b: b.index } : null
}
function setPending(r: Replica, p: Pending, on: boolean) {
  const all = pending.get(r) ?? new Set<Pending>()
  if (on) all.add(p); else all.delete(p)
  pending.set(r, all)
  pendingWatchers.forEach((f) => f())
}

/** While suggesting, the editor shows its own view of the file: where shared positions are in
 *  it, and which suggestions it draws itself. */
export interface ReviewMap { toView(x: SharedPos): ViewPos; skip(id: string): boolean }

/** Highlights for open comments and suggestions in `file`; clicking one calls onPick(id). */
export function reviewExtension(r: Replica, file: string, onPick: (id: string) => void, map?: ReviewMap): Extension {
  const compute = (view: EditorView) => {
    const len = view.state.doc.length
    const at = (x: SharedPos) => Math.min(map ? map.toView(x) : x, len) // where the editor shows it
    let shared: string | undefined // read only if needed
    const markup = editorMarkup.mode()
    const ranges = []
    for (const i of allItems(r)) {
      if (i.file !== file || i.resolved || map?.skip(i.id)) continue
      if (i.kind === 'suggestion' && markup === 'none') continue // only in the Review tab
      const rg = rangeOf(r, i.id)
      if (!rg) continue
      const from = at(rg.from), to = at(rg.to)
      if (i.kind === 'comment') {
        const title = i.merge ? mergeText(i.by, i.merge) : `${i.by}: ${i.text.slice(0, 200)}`
        if (to > from) ranges.push(Decoration.mark({ class: i.merge ? 'cm-merge' : 'cm-comment', attributes: { 'data-review': i.id, title } }).range(from, to))
        continue
      }
      if (markup === 'simple') { // the text as it is, underlined where a change is suggested
        const title = changeTitle(i.by, i.quote, i.text)
        if (to > from) ranges.push(Decoration.mark({ class: 'cm-suggest-simple', attributes: { 'data-review': i.id, title } }).range(from, to))
        else ranges.push(Decoration.widget({ widget: new ChangeMark('add', title, i.id), side: 1 }).range(to))
        continue
      }
      const del = (a: number, b: number) => { if (b > a) ranges.push(Decoration.mark({ class: 'cm-suggest-del', attributes: { 'data-review': i.id, title: t('{{name}} suggests removing this', { name: i.by }) } }).range(a, b)) }
      const ins = (x: number, text: string) => ranges.push(Decoration.widget({ widget: new InsertWidget(text, i.id, i.by), side: 1 }).range(x))
      shared ??= r.files.get(file)?.toString() ?? ''
      if (shared.slice(rg.from, rg.to) === i.quote) { // as a diff: only the words (or letters) that change
        let p: number = rg.from // in the shared text
        for (const op of refine(wordDiff(i.quote, i.text))) {
          if (op.op === 'eq') p += op.text.length
          else if (op.op === 'del') { del(at(sharedPos(p)), at(sharedPos(p + op.text.length))); p += op.text.length }
          else ins(at(sharedPos(p)), op.text)
        }
        if (i.quote === i.text) ins(to, '') // nothing would change: still something to click
      } else { // the text has changed since: the whole of it, and the whole replacement
        del(from, to)
        ins(to, i.text)
      }
    }
    for (const p of pending.get(r) ?? []) {
      if (p.file !== file) continue
      const w = placeOfPending(r, p), pa = w && at(sharedPos(w.a)), pb = w && at(sharedPos(w.b)) // Yjs positions, shown in the view
      if (pa != null && pb != null && pb > pa) ranges.push(Decoration.mark({ class: 'cm-review-pending' }).range(pa, pb))
    }
    view.dispatch({ effects: setDecos.of(Decoration.set(ranges, true)) })
  }
  const plugin = ViewPlugin.define((view) => {
    const schedule = debounce(() => compute(view), 120)
    r.review.observeDeep(schedule)
    pendingWatchers.add(schedule)
    const unwatch = editorMarkup.watch(schedule)
    schedule()
    return {
      update(u: ViewUpdate) { if (u.docChanged) schedule() },
      destroy() { schedule.cancel(); r.review.unobserveDeep(schedule); pendingWatchers.delete(schedule); unwatch() },
    }
  })
  return [
    decoField, plugin,
    EditorView.domEventHandlers({
      click: (e) => {
        const id = (e.target as HTMLElement).closest('[data-review]')?.getAttribute('data-review')
        if (id) onPick(id)
        return false
      },
    }),
  ]
}

// ---- panel ------------------------------------------------------------------------
/** What a comment made with nothing selected is about: the word (or LaTeX command) at `pos`;
 *  else the text of its line; else, on a blank line, the nearest word. */
export function nearestText(text: string, pos: number): { from: number; to: number } | null {
  const inWord = (c: string | undefined) => isWordChar(c) || c === '\\'
  const wordAt = (x: number) => {
    let a = x, b = x
    while (a > 0 && inWord(text[a - 1])) a--
    while (b < text.length && inWord(text[b])) b++
    return b > a ? { from: a, to: b } : null
  }
  const here = wordAt(pos)
  if (here) return here
  const start = text.lastIndexOf('\n', pos - 1) + 1, nl = text.indexOf('\n', pos), end = nl < 0 ? text.length : nl
  const line = text.slice(start, end)
  if (line.trim()) return { from: start + (line.length - line.trimStart().length), to: end - (line.length - line.trimEnd().length) }
  // a blank line: the closest non-blank character, as part of its word if it has one
  const after = text.slice(pos).search(/\S/), before = text.slice(0, pos).search(/\S\s*$/)
  const c = after >= 0 && (before < 0 || after <= pos - before) ? pos + after : before
  if (c < 0) return null
  return wordAt(c) ?? wordAt(c + 1) ?? { from: c, to: c + 1 }
}

const CONTEXT = 60 // characters of unchanged text kept on each side of a change, in a card

/** A suggestion as a word diff: removed words struck through, new ones underlined, with long
 *  unchanged stretches shortened. */
/** One piece of a word diff, as shown in a card or the assistant: removed text as <del>, new as <ins>. */
export const diffPiece = (op: DiffOp): Node | string =>
  op.op === 'eq' ? op.text : h(op.op, { title: op.op === 'del' ? t('Removed') : t('Added') }, op.text)

function suggestionDiff(quote: string, text: string): HTMLElement {
  const ops: DiffOp[] = wordDiff(quote, text)
  const out = h('div', { class: 'rsuggest' })
  if (!ops.some((o) => o.op !== 'eq')) { out.append(h('span', { class: 'muted' }, t('(no change)'))); return out }
  ops.forEach((o, i) => {
    if (o.op !== 'eq') out.append(diffPiece(o.text.length > 2000 ? { ...o, text: `${o.text.slice(0, 2000)}…` } : o))
    else {
      const first = i === 0, last = i === ops.length - 1
      const keep = (first || last ? 1 : 2) * CONTEXT
      if (o.text.length <= keep + 1) out.append(o.text)
      else if (first) out.append('…', o.text.slice(-CONTEXT))
      else if (last) out.append(o.text.slice(0, CONTEXT), '…')
      else out.append(o.text.slice(0, CONTEXT), ' … ', o.text.slice(-CONTEXT))
    }
  })
  return out
}

export interface ReviewHost {
  replica: Replica
  writable: boolean
  /** Suggest mode: typing in the editor makes suggestions. */
  suggesting: { on(): boolean; set(on: boolean): void; watch(f: () => void): void }
  userName: () => string
  /** The names a mention of you may use (namesOfMe): yours, and those before it. */
  mentionNames?: () => string[]
  /** The names typing @ offers (collaborators, with those seen in the project before). */
  mentionChoices?: () => string[]
  selection: () => { file: string; from: number; to: number; text: string } | null
  reveal: (file: string, from: SharedPos, to: SharedPos) => void
}

export interface ReviewPanel { el: HTMLElement; addComment(): void; focus(id: string): void; showMentions(): void }

export function createReviewPanel(host: ReviewHost): ReviewPanel {
  const r = host.replica
  let showResolved = false
  let focused: string | null = null
  const list = h('div', { class: 'review-list' })
  type Draft = { box: HTMLElement; area: HTMLTextAreaElement; close: () => void; range: Pending }
  const drafts = new Set<Draft>() // comments being written: each in the list where it will be, kept as the list is redrawn
  /** Each card's reply box, made once and kept as the list is redrawn (so what's typed in it, its undo
   *  and a word being composed in it carry on), with what it replies to as last seen while a reply is
   *  half-written: if someone deletes that meanwhile, it stays in the list, saying so, and sending the
   *  reply puts the whole thread back. Resolving or deleting it here drops the reply (the observer below). */
  const replies = new Map<string, { area: HTMLTextAreaElement; was?: { item: Item; stored: Stored; from: number | null } }>()
  const writing = (id: string) => !!replies.get(id)?.area.value.trim()
  const see = (id: string) => {
    const item = itemOf(r, id), stored = storedOf(r, id), rp = replies.get(id)
    if (item && stored && rp) rp.was = { item, stored, from: rangeOf(r, id)?.from ?? null }
  }
  const drop = (id: string) => { const rp = replies.get(id); if (rp) { rp.area.value = ''; rp.was = undefined } }
  const grow = (area: HTMLTextAreaElement) => { area.style.height = 'auto'; area.style.height = `${area.scrollHeight + 2}px` }
  function replyBox(id: string): HTMLTextAreaElement {
    const had = replies.get(id)
    if (had) return had.area
    const area = h('textarea', { class: 'rreply-in', rows: 1, placeholder: t('Reply…'), 'aria-label': t('Reply'), title: t('Enter to send, Shift+Enter for a new line'), 'data-reply': id,
      oninput: () => { if (!replies.get(id)?.was) see(id); grow(area) } }) as HTMLTextAreaElement
    mentionPicker(area, names) // (its keys come before the reply's own Enter-to-send)
    area.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return
      e.preventDefault()
      send(id)
    })
    replies.set(id, { area })
    return area
  }
  /** The reply sent: one deleted meanwhile is put back first, as it was (open), with its replies, and one
   *  resolved meanwhile reopened (a suggestion accepted or rejected meanwhile just gets the reply). A
   *  suggestion is deleted only when its author takes it back: that one isn't put back. */
  function send(id: string) {
    const rp = replies.get(id), gone = deleted(id), it = gone ? rp?.was?.item : itemOf(r, id)
    const text = rp?.area.value ?? '', was = rp?.was
    if (!it || !text.trim() || (gone && it.kind !== 'comment')) return
    drop(id)
    if (gone && was) restoreItem(r, id, was.stored)
    reply(r, id, text, host.userName())
    if (gone) focus(id)
    else if (it.resolved && it.kind === 'comment') setResolved(r, id, false)
  }
  /** Resolved by someone else while a reply to it was half-written: it stays, with the reply, until
   *  that's sent or discarded. */
  const interrupted = (it: Item) => it.resolved && writing(it.id)
  const deleted = (id: string) => !r.review.has(id) && !!replies.get(id)?.was && writing(id)
  const resolvedChk = h('input', { type: 'checkbox', 'aria-label': t('Show resolved'), onchange: (e: any) => { showResolved = e.target.checked; render() } })
  // @name mentions (issue #3): the collaborators to pick from, and a filter for the ones naming you
  let onlyMine = false
  const names = () => host.mentionChoices?.() ?? collaborators(r, allItems(r), host.mentionNames?.() ?? host.userName())
  const mineChk = h('input', { type: 'checkbox', 'aria-label': t('Mentions me'), onchange: (e: any) => { onlyMine = e.target.checked; render() } }) as HTMLInputElement
  // Several items at once: selected with ⌘/Ctrl-click or ⇧-click on a card, ⌘/Ctrl+A, or from the text
  // selected in the editor; each action one change, undone in one step (issues #34, #35)
  const selected = new Set<string>()
  let anchor: string | null = null
  let shown: Item[] = []
  const bulkUndo = new Y.UndoManager([r.files, r.review], { trackedOrigins: new Set([BULK]), captureTimeout: 0 })
  bulkUndo.on('stack-item-popped', () => { for (const [f, yt] of r.files) if (yt instanceof Y.Text) reanchor(r.doc, r.review, yt, f) }) // (text put back keeps its comments)
  const bulkBar = h('div', { class: 'ai-bar rbulk', hidden: true })
  const doneBar = h('div', { class: 'ai-bar rbulk', hidden: true })
  const resolveAllBtn = h('button', { title: t('Resolve every open comment'), onclick: () => resolveAll() }, t('Resolve all…')) as HTMLButtonElement
  const pickBtn = h('button', { title: t('Select the comments and suggestions on the text selected in the editor'), onclick: () => selectFromEditor() }, t('Select in text'))
  const modeBtn = keyedTitle(h('button', { class: 'suggest-mode',
    onclick: () => host.suggesting.set(!host.suggesting.on()) }), () => withKey(t('Suggest mode: what you type in the editor becomes suggestions for others to accept or reject'), 'suggestMode'))
  const showMode = () => {
    const on = host.suggesting.on()
    modeBtn.textContent = on ? t('✎ Suggest mode: on') : t('✎ Suggest mode')
    modeBtn.classList.toggle('on', on)
    modeBtn.setAttribute('aria-pressed', String(on))
  }
  host.suggesting.watch(showMode)
  showMode()
  const el = h('div', { class: 'review' },
    h('div', { class: 'ai-bar' },
      host.writable ? keyedTitle(h('button', { onclick: () => addComment() }, t('💬 Comment')), () => withKey(t('Comment on the selected text'), 'comment')) : null,
      host.writable ? modeBtn : null,
      h('span', { class: 'spacer' }),
      host.writable ? pickBtn : null,
      host.writable ? resolveAllBtn : null,
      h('label', { class: 'check small', title: t('Only the comments and suggestions that mention you (@ and your name)') }, mineChk, t('Mentions me')),
      h('label', { class: 'check small' }, resolvedChk, t('Show resolved'))),
    bulkBar,
    doneBar,
    list)
  list.tabIndex = -1 // ⌘/Ctrl+A and Escape while the list has focus
  list.addEventListener('keydown', (e) => {
    if (!host.writable || e.target instanceof HTMLTextAreaElement) return
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'a') { e.preventDefault(); shown.filter((i) => !i.resolved).forEach((i) => selected.add(i.id)); render() }
    else if (e.key === 'Escape' && selected.size) { selected.clear(); render() }
  })

  /** After an action on several: what it did, and Undo for the whole of it. */
  function did(text: string) {
    doneBar.replaceChildren(h('span', { class: 'small' }, text), h('span', { class: 'spacer' }),
      h('button', { onclick: () => { bulkUndo.undo(); doneBar.hidden = true } }, t('Undo')),
      h('button', { class: 'icon', 'aria-label': t('Close'), onclick: () => { doneBar.hidden = true } }, '✕'))
    doneBar.hidden = false
  }

  function resolveAll() {
    const open = allItems(r).filter((i) => i.kind === 'comment' && !i.resolved)
    if (!open.length) return alert(t('No open comments.'))
    if (!confirm(tn(open.length, 'Resolve {{n}} open comment?', 'Resolve all {{n}} open comments?'))) return
    bulkUndo.stopCapturing()
    const n = resolveMany(r, open.map((i) => i.id), 'resolve')
    selected.clear()
    did(tn(n, '{{n}} comment resolved.', '{{n}} comments resolved.'))
  }

  function selectFromEditor() {
    const sel = host.selection()
    if (!sel || sel.from === sel.to) return alert(t('Select some text in the editor first: the comments and suggestions on it are selected here.'))
    selected.clear()
    for (const it of allItems(r)) {
      if (it.resolved || it.file !== sel.file) continue
      const rg = rangeOf(r, it.id)
      if (rg && rg.from < sel.to && rg.to > sel.from) selected.add(it.id)
      else if (rg && rg.from === rg.to && rg.from >= sel.from && rg.from <= sel.to) selected.add(it.id) // an insertion inside it
    }
    if (!selected.size) alert(t('No open comments or suggestions on the selected text.'))
    render()
  }

  function act(what: 'resolve' | 'accept' | 'reject', ids: string[]) {
    bulkUndo.stopCapturing()
    if (what === 'accept') {
      const n = ids.filter((id) => itemOf(r, id)?.kind === 'suggestion').length
      if (!confirm(tn(n, 'Accept {{n}} suggestion? This changes the text.', 'Accept {{n}} suggestions? This changes the text.'))) return
      const { applied, left } = acceptMany(r, ids)
      did(tn(applied, '{{n}} suggestion accepted.', '{{n}} suggestions accepted.') + (left ? ' ' + tn(left, '{{n}} wasn’t: its text has changed since, so accept it on its own.', '{{n}} weren’t: their text has changed since, so accept them one at a time.') : ''))
    } else {
      const n = resolveMany(r, ids, what)
      did(what === 'resolve' ? tn(n, '{{n}} comment resolved.', '{{n}} comments resolved.') : tn(n, '{{n}} suggestion rejected.', '{{n}} suggestions rejected.'))
    }
    for (const id of ids) selected.delete(id)
    render()
  }

  function renderBulk() {
    const open = [...selected].map((id) => itemOf(r, id)).filter((i): i is Item => !!i && !i.resolved)
    selected.clear(); open.forEach((i) => selected.add(i.id))
    bulkBar.hidden = !open.length
    if (!open.length) return
    const comments = open.filter((i) => i.kind === 'comment').map((i) => i.id), suggestions = open.filter((i) => i.kind === 'suggestion').map((i) => i.id)
    bulkBar.replaceChildren(...[h('b', { class: 'small' }, tn(open.length, '{{n}} selected', '{{n}} selected')), h('span', { class: 'spacer' }),
      comments.length ? h('button', { onclick: () => act('resolve', comments) }, tn(comments.length, 'Resolve {{n}} comment', 'Resolve {{n}} comments')) : null,
      suggestions.length ? h('button', { class: 'primary', onclick: () => act('accept', suggestions) }, tn(suggestions.length, 'Accept {{n}}', 'Accept {{n}}')) : null,
      suggestions.length ? h('button', { onclick: () => act('reject', suggestions) }, tn(suggestions.length, 'Reject {{n}}', 'Reject {{n}}')) : null,
      h('button', { onclick: () => { selected.clear(); render() } }, t('Clear'))].filter((x): x is HTMLElement => !!x))
  }

  /** ⌘/Ctrl-click adds or removes a card, ⇧-click selects from the last one clicked; a plain click
   *  starts again from this one. Clicks on buttons, links and the reply box do what they do. */
  function pick(e: MouseEvent, id: string): boolean {
    if (!host.writable || (e.target as HTMLElement).closest('button, textarea, a, input')) return false
    if (e.shiftKey && anchor) {
      const ids = shown.map((i) => i.id), a = ids.indexOf(anchor), b = ids.indexOf(id)
      if (a >= 0 && b >= 0) for (const x of ids.slice(Math.min(a, b), Math.max(a, b) + 1)) selected.add(x)
    } else if (e.metaKey || e.ctrlKey) {
      if (!selected.delete(id)) selected.add(id)
      anchor = id
    } else {
      if (!selected.size) return false // a plain click: as before (the header shows the text)
      selected.clear()
      anchor = id
    }
    e.preventDefault()
    window.getSelection()?.removeAllRanges() // ⇧-click would otherwise select the page's text
    render()
    return true
  }

  function addComment() {
    let sel = host.selection()
    if (!sel) return alert(t('Open a text file and select some text first.'))
    if (sel.from === sel.to) { // nothing selected: the word at the cursor, or the nearest text
      const text = r.files.get(sel.file)?.toString() ?? ''
      const at = nearestText(text, sel.from)
      if (!at) return alert(t('Select the text you want to comment on.'))
      sel = { ...sel, ...at, text: text.slice(at.from, at.to) }
    }
    write(sel)
  }

  /** A comment is written here rather than in a dialog, so that the editor stays visible and usable,
   *  and in the list where it will be once saved, among the comments on the text around it (at the top,
   *  it was far from them in a long list, and then moved). The text it's about stays highlighted, and
   *  can move or go as people keep editing. (Changes are suggested by typing, in suggest mode.)
   *  Starting another comment keeps any half-written one, each in its own place. An empty one gives way. */
  function write(sel: { file: string; from: number; to: number; text: string }) {
    const yt = r.files.get(sel.file)
    if (!yt) return
    for (const d of [...drafts]) if (!d.area.value.trim()) d.close()
    const range: Pending = { file: sel.file, start: Y.createRelativePositionFromTypeIndex(yt, sel.from), end: Y.createRelativePositionFromTypeIndex(yt, sel.to, -1) }
    const area = h('textarea', { class: 'review-write', rows: 4, placeholder: t('Write your comment… (@ to mention someone)'), 'aria-label': t('Add a comment') }) as HTMLTextAreaElement
    mentionPicker(area, names)
    const box = h('div', { class: 'rdraft' })
    const close = () => {
      drafts.delete(entry)
      box.remove()
      yt.unobserve(check)
      setPending(r, range, false)
    }
    const entry: Draft = { box, area, close, range }
    const where = () => placeOfPending(r, range)
    // the text it's about deleted meanwhile (by anyone): it says so, and is saved where that text was,
    // as a saved comment stays when its text is deleted
    const goneNote = h('div', { class: 'small rnote', hidden: true }, t('The text this comment is about has been deleted: it will go where that text was.'))
    const check = () => {
      const w = where(), gone = !!w && w.b <= w.a
      goneNote.hidden = !gone
      box.classList.toggle('gone', gone)
    }
    yt.observe(check)
    const save = () => {
      const text = area.value
      if (!text.trim()) { area.focus(); return }
      const w = where()
      close()
      if (!w) { alert(t('The text you selected has since been removed.')); return } // (its file, even)
      const id = addItem(r, 'comment', sel.file, w.a, Math.max(w.a, w.b), text, host.userName(), w.b > w.a ? undefined : sel.text) // (its text gone: the quote as it was)
      if (id) focus(id)
    }
    area.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save() }
      else if (e.key === 'Escape' && !area.value.trim()) close()
    })
    const show = () => { const w = where(); if (w) host.reveal(sel.file, sharedPos(w.a), sharedPos(w.b)) } // Yjs positions
    const quote = sel.text.length > 400 ? `${sel.text.slice(0, 400)}…` : sel.text
    box.append(
      h('b', {}, t('Add a comment')),
      h('blockquote', { class: 'review-quote', title: t('Show in the editor'), onclick: show }, quote),
      goneNote,
      area,
      h('div', { class: 'row end' },
        h('span', { class: 'muted small spacer' }, t('⌘Enter or Ctrl+Enter to save')),
        h('button', { onclick: close }, t('Cancel')),
        h('button', { class: 'primary', onclick: () => save() }, t('Add comment'))))
    drafts.add(entry)
    setPending(r, range, true)
    render()
    area.focus({ preventScroll: true })
    box.scrollIntoView({ block: 'nearest' })
  }

  function focus(id: string) {
    focused = id
    render()
    list.querySelector(`[data-id="${CSS.escape(id)}"]`)?.scrollIntoView({ block: 'nearest' })
  }

  const when = (at: number) => new Date(at).toLocaleString(locale, { dateStyle: 'short', timeStyle: 'short' })

  function card(it: Item, found: boolean, replyIn: HTMLElement): HTMLElement {
    const el = cardOf(it, found, replyIn)
    el.addEventListener('click', (e) => { if (pick(e, it.id)) e.stopPropagation() }, true) // before the header's "show in the editor"
    return el
  }

  /** A comment or suggestion; `found`: its text's place is known (its file is there); `replyIn`: where its
   *  reply box goes (the box, or a stand-in for it while it's typed in: see render). */
  function cardOf(it: Item, found: boolean, replyIn: HTMLElement): HTMLElement {
    const go = () => { const now = rangeOf(r, it.id); if (now) host.reveal(it.file, now.from, now.to) } // where it is now: the list isn't redrawn as the text changes
    const gone = deleted(it.id), cut = !gone && interrupted(it)
    const discard = () => { drop(it.id); render() }
    const note = gone ? (it.kind === 'comment' ? t('Deleted while you were replying. Sending your reply puts it back, with its replies.') : t('Withdrawn while you were replying.'))
      : !cut ? null
      : it.kind === 'comment' ? t('Resolved while you were replying: sending your reply reopens it.')
      : it.outcome === 'accepted' ? t('Accepted while you were replying: your reply can still be sent.')
      : it.outcome === 'rejected' ? t('Rejected while you were replying: your reply can still be sent.') : t('Withdrawn while you were replying: your reply can still be sent.')
    const open = !it.resolved && !gone
    return h('div', { class: `rcard ${it.kind}${it.merge ? ' merge' : ''} ${gone ? 'gone' : cut ? 'interrupted' : it.resolved ? 'resolved' : ''} ${it.id === focused ? 'focused' : ''}${selected.has(it.id) ? ' selected' : ''}${mentionsMe(it, host.mentionNames?.() ?? host.userName()) ? ' mentions-me' : ''}`, 'data-id': it.id,
      'aria-selected': host.writable && !it.resolved ? String(selected.has(it.id)) : null },
      h('div', { class: 'rhead', onclick: () => { anchor = it.id; go() }, title: found ? t('Show in the editor') : t('The text it referred to was deleted') },
        h('span', { class: 'rkind' }, it.merge ? t('⚠ Check merge') : it.kind === 'comment' ? t('💬 Comment') : t('✎ Suggestion')),
        h('span', { class: 'rloc' }, it.file), h('span', { class: 'muted small' }, ' · ', author(it.by, it.signed), ` · ${when(it.at)}`)),
      it.kind === 'comment'
        ? h('div', {}, h('div', { class: 'rquote' }, it.quote.slice(0, 300)), h('div', { class: 'rtext' }, it.merge ? mergeText(it.by, it.merge) : it.text))
        : suggestionDiff(it.quote, it.text),
      note ? h('div', { class: 'small rnote' }, note)
        : it.resolved ? h('div', { class: 'muted small' }, it.outcome === 'accepted' ? t('Suggestion accepted') : it.outcome === 'rejected' ? t('Suggestion rejected') : t('Resolved')) : null,
      ...it.replies.map((rp) => h('div', { class: 'rreply' }, h('b', {}, author(String(rp.by).slice(0, 64), rp.signed)), ` ${rp.text}`, h('span', { class: 'muted small' }, ` · ${when(rp.at)}`))),
      host.writable ? h('div', { class: 'ractions' },
        it.resolved && !note ? h('button', { onclick: () => setResolved(r, it.id, false) }, t('Reopen')) : replyIn,
        gone && it.kind === 'comment' ? h('button', { class: 'primary', onclick: () => send(it.id) }, t('Put it back')) : null,
        note ? h('button', { onclick: discard }, t('Discard reply')) : null,
        open && it.kind === 'suggestion' ? h('button', { class: 'primary', onclick: () => { const m = accept(r, it.id); if (m) alert(m) } }, t('Accept')) : null,
        open && it.kind === 'suggestion' ? h('button', { onclick: () => setResolved(r, it.id, true, 'rejected') }, t('Reject')) : null,
        open && it.kind === 'comment' ? h('button', { onclick: () => setResolved(r, it.id, true) }, t('Resolve')) : null,
        gone ? null : h('button', { class: 'icon', title: t('Delete'), 'aria-label': t('Delete'), onclick: () => { if (confirm(t('Delete this for everyone?'))) removeItem(r, it.id) } }, '✕')) : null)
  }

  function render() {
    for (const [id, rp] of replies) {
      if (!rp.area.value.trim()) rp.was = undefined
      else if (r.review.has(id)) see(id) // (as last seen, for putting it back)
    }
    const gone = [...replies.keys()].filter(deleted).map((id) => replies.get(id)!.was!.item)
    const items = [...allItems(r).filter((i) => (showResolved || !i.resolved || interrupted(i)) && (!onlyMine || mentionsMe(i, host.mentionNames?.() ?? host.userName()))), ...gone]
    // in the order the document reads (following \\input), not by file name, with the comments being written
    // among them, where each will be once saved (after any on the same spot); one whose text has gone, at the
    // end of its file
    const place = readingOrder(r)
    const key = (file: string, from: number | null | undefined) => place(file, from ?? Number.MAX_SAFE_INTEGER)
    // What's being typed in (a reply or a comment) is never taken out of the page, so it keeps the focus,
    // the cursor, its undo and a word being composed: its card is brought up to date around it, the other
    // rows are placed around that, and it stays where it is on screen as cards come and go above it.
    const typing = document.activeElement instanceof HTMLTextAreaElement && list.contains(document.activeElement) ? document.activeElement : null
    const typingIn = typing?.getAttribute('data-reply')
    const rows = [
      ...items.map((i) => {
        const gone = deleted(i.id), rg = gone ? null : rangeOf(r, i.id)
        const el = () => {
          if (i.id !== typingIn || !typing) return card(i, !!rg, replyBox(i.id))
          const stand = h('span'), fresh = card(i, !!rg, stand)
          return fresh.contains(stand) ? keepIn(typing, stand, fresh) : fresh // (no reply box now: resolved by you, say)
        }
        return { item: i, key: key(i.file, gone ? replies.get(i.id)!.was!.from : rg?.from), el }
      }),
      ...[...drafts].map((d) => ({ item: null, key: key(d.range.file, placeOfPending(r, d.range)?.a), el: () => d.box })),
    ].sort((a, b) => byReading(a.key, b.key)) // (stable: a draft after the comments on its spot)
    shown = rows.flatMap((x) => x.item ? [x.item] : [])
    for (const id of [...replies.keys()]) if (!writing(id) && !shown.some((i) => i.id === id)) replies.delete(id) // (boxes no longer shown)
    renderBulk()
    resolveAllBtn.disabled = !allItems(r).some((i) => i.kind === 'comment' && !i.resolved)
    const top = list.scrollTop
    const pinEl = (typing?.closest('.rdraft, .rcard') as HTMLElement | null) ?? [...drafts].find((d) => d.box.isConnected)?.box ?? null
    const pin = pinEl && list.contains(pinEl) ? { el: pinEl, y: pinEl.getBoundingClientRect().top } : null
    arrange(list, rows.length ? rows.map((x) => x.el())
      : [h('p', { class: 'muted small', style: 'padding: 8px 10px' }, host.writable
        ? t('No open comments or suggestions. Select text in the editor and choose 💬 Comment, or turn on ✎ Suggest mode and type.')
        : t('No open comments or suggestions.'))], typing?.closest('.rdraft, .rcard') ?? null)
    list.scrollTop = top
    if (pin?.el.isConnected) list.scrollTop += pin.el.getBoundingClientRect().top - pin.y
    for (const { area } of replies.values()) if (area.value && area.isConnected) grow(area)
  }

  let frame = 0 // many changes at once (a collaborator's save, a reply) draw the list once
  r.review.observeDeep((events, tx) => {
    // resolved or deleted here (in this tab, the PDF's notes, …): a reply half-written to it goes too, as it
    // stays when someone else does it. Not by suggest mode's own saves: a suggestion taken back by typing
    // keeps a reply to it, saying so
    if (r.isLocal(tx.origin) && !(tx.origin as { suggestMode?: boolean } | null)?.suggestMode) {
      for (const e of events) {
        if (!(e instanceof Y.YMapEvent)) continue // (a reply added)
        if (e.target === r.review) { for (const id of e.keysChanged) if (!r.review.has(id)) drop(id) }
        else if (e.path.length === 1 && e.keysChanged.has('resolved') && (e.target as Y.Map<unknown>).get('resolved')) drop(String(e.path[0]))
      }
    }
    frame ||= requestAnimationFrame(() => { frame = 0; render() })
  })
  render()
  return { el, addComment, focus, showMentions: () => { onlyMine = mineChk.checked = true; render() } }
}

/** Make `fresh` (a card just drawn, with `stand` where `keep` goes) out of the card `keep` is in, without
 *  taking `keep` out of the page: its ancestors are kept, given `fresh`'s attributes and, around it, its
 *  children. Returns that card. */
function keepIn(keep: Element, stand: Element, fresh: Element): Element {
  let k = keep, s = stand
  while (s !== fresh && k.parentElement && s.parentElement) {
    const kp: Element = k.parentElement, sp: Element = s.parentElement
    for (const a of [...kp.attributes]) if (!sp.hasAttribute(a.name)) kp.removeAttribute(a.name)
    for (const a of [...sp.attributes]) kp.setAttribute(a.name, a.value)
    for (const c of [...kp.childNodes]) if (c !== k) c.remove()
    const kids = [...sp.childNodes], at = kids.indexOf(s)
    kp.prepend(...kids.slice(0, at))
    kp.append(...kids.slice(at + 1))
    k = kp; s = sp
  }
  return k
}

/** Put `rows` in `list`, in order, without taking `fixed` (one of them) out of the page: the others go
 *  around it. */
function arrange(list: Element, rows: Element[], fixed: Element | null) {
  const at = fixed ? rows.indexOf(fixed) : -1
  if (at < 0) { list.replaceChildren(...rows); return }
  const keep = new Set(rows)
  for (const c of [...list.childNodes]) if (!keep.has(c as Element)) c.remove()
  for (const c of rows.slice(0, at)) list.insertBefore(c, fixed)
  for (const c of rows.slice(at + 1)) list.append(c)
}
