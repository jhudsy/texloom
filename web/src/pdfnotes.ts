// The project's open comments and suggestions, shaded in the PDF over the text they're on, for
// whoever reads the PDF rather than the source. Clicking the shading opens the comment beside it,
// with its replies, a box to reply and Resolve: reading and answering without leaving the PDF.
// One button in the PDF's toolbar shows or hides them (it says how many there are; with none,
// there's no button). The editor works out what each comment says and, from SyncTeX, roughly where
// it is; this finds its words on those pages (pdfanchor.ts), so the pop-out window, which has no
// keys, does the same with what the editor sends it.
import { Util, type PDFDocumentProxy } from 'pdfjs-dist'
import { t, tn, tNodes, locale } from './i18n'
import { h } from './dom'
import { getString, setString } from './store'
import { anchorInPdf, sourceWords, type Macros, type PdfBox, type TextRun } from './pdfanchor'
import { quiet } from './quiet'
import { mentionPicker } from './mention'

/** A comment or suggestion as the PDF shows it. */
export interface PdfNote {
  id: string
  kind: 'comment' | 'suggestion'
  by: string
  signed: string | null // the name a personal link's signature vouches for
  at: number
  text: string // the comment, or the suggested text
  quote: string // what a suggestion replaces
  source: string // the source text it's on, as it is now
  around?: [string, string] // the source just before and after it: which copy, when its words are in the PDF more than once
  replies: { by: string; signed: string | null; at: number; text: string }[]
  near: PdfBox | null // SyncTeX's box for its first line
  whole: boolean // on the preamble (before \begin{document}): about the whole document, say
  macros?: Macros // the project's simple macros, read as they print (pdfanchor.ts)
}

/** What the card's buttons do. Without `reply` and `resolve` (a read-only link), they aren't there. */
export interface NoteActions {
  reply?(id: string, text: string): void
  resolve?(id: string): void
  source(id: string): void
}

/** A comment placed in the PDF: a box per line of its text. `exact` false: its words weren't found,
 *  so the line SyncTeX gives is shaded instead. `pin`: one on the preamble whose words aren't in the
 *  PDF (\usepackage, say), shown as a marker in the first page's top-left margin; its one box is the marker. */
export interface Placed { note: PdfNote; boxes: PdfBox[]; exact: boolean; pin: boolean }

interface Host {
  el: HTMLElement
  pages(): { wrap: HTMLElement; points: number; ratio: number }[]
  doc(): PDFDocumentProxy | null
  pointAt(e: MouseEvent): { page: number; x: number; y: number } | null
  /** The names typing @ in a reply offers. */
  names?(): string[]
}

const KEY = 'texloom.pdfNotes' // shown (the default) or hidden, remembered in this browser
const PAD = 1 // PDF points around the words
// the preamble's markers: in the first page's top-left margin, side by side (PDF points)
const PIN = 16, PIN_GAP = 4, PIN_AT = 10
const TOP: PdfBox = { page: 1, x: 0, y: 0, w: 0, h: 0 }

/** Put `box` (position: fixed) beside the `rects` it is about: below them, else above them, else
 *  wherever it fits in `view`; never covering them if it can help it. */
export function placeBeside(box: HTMLElement, rects: DOMRect[], view: DOMRect) {
  let top = Infinity, bottom = -Infinity, left = Infinity
  for (const r of rects) { top = Math.min(top, r.top); bottom = Math.max(bottom, r.bottom); left = Math.min(left, r.left) }
  const bw = box.offsetWidth, bh = box.offsetHeight
  if (!isFinite(top)) { top = bottom = view.top + view.height / 2; left = view.left + 20 }
  let y = bottom + 8 <= view.bottom - bh ? bottom + 8 : top - 8 - bh >= view.top ? top - 8 - bh : view.bottom - bh - 8
  y = Math.max(view.top + 4, Math.min(y, innerHeight - bh - 4))
  const x = Math.max(4, Math.min(left, view.right - bw - 8, innerWidth - bw - 4))
  Object.assign(box.style, { left: `${x}px`, top: `${y}px` })
}

/** The children given, without the nulls (what isn't there this time). */
const some = (...xs: (Node | string | null | undefined)[]) => xs.filter((x): x is Node | string => x != null)
const when = (at: number) => new Date(at).toLocaleString(locale, { dateStyle: 'short', timeStyle: 'short' })
const author = (by: string, signed: string | null) => h('b', signed ? { class: 'signed', title: t('Signed with {{name}}’s personal link.', { name: signed }) } : {}, signed ? `${by} ✓` : by)

export class PdfNotes {
  readonly button: HTMLButtonElement
  actions: NoteActions | null = null
  private notes: PdfNote[] = []
  private on = getString(KEY) !== '0'
  private placed = new Map<string, Placed & { key: string }>()
  private texts = new Map<number, Promise<TextRun[]>>() // each page's text, read once per PDF
  private gen = 0
  private placing: Promise<void> = Promise.resolve()
  private card: { id: string; close(): void; place(): void; fill(): void } | null = null
  private clickTimer: ReturnType<typeof setTimeout> | undefined
  private hot: string | null = null

  constructor(private host: Host) {
    this.button = h('button', { class: 'pdfnotes-btn', hidden: true, onclick: () => this.toggle() }) as HTMLButtonElement
    const el = host.el
    el.addEventListener('click', (e) => {
      const id = this.hit(e)
      if (!id || (window.getSelection()?.toString() ?? '')) return
      // (a double-click goes to the source instead: wait to see whether this is one)
      clearTimeout(this.clickTimer)
      this.clickTimer = setTimeout(() => this.open(id), 250)
    })
    el.addEventListener('dblclick', () => clearTimeout(this.clickTimer))
    let frame = 0, last: MouseEvent | null = null
    el.addEventListener('pointermove', (e) => {
      last = e
      frame ||= requestAnimationFrame(() => { frame = 0; if (last) this.hover(this.hit(last)) })
    })
    el.addEventListener('pointerleave', () => this.hover(null))
  }

  /** The comments to show, in place of those before. */
  set(notes: PdfNote[]) {
    this.notes = notes
    const ids = new Set(notes.map((n) => n.id))
    for (const id of this.placed.keys()) if (!ids.has(id)) this.placed.delete(id)
    this.schedule()
  }

  /** A new PDF: its pages' text is read again, and every comment placed again. */
  newDocument() {
    this.gen++
    this.texts.clear()
    this.placed.clear()
    this.schedule()
  }

  /** Where each comment is in this PDF (once they've all been looked for); those not found are left out. */
  async placements(): Promise<Placed[]> {
    await this.placing
    return this.notes.map((n) => this.placed.get(n.id)).filter((p): p is Placed & { key: string } => !!p?.boxes.length)
      .map(({ note, boxes, exact, pin }) => ({ note, boxes, exact, pin }))
  }

  /** The view scrolled or resized: the open card follows its text. */
  reposition() { this.card?.place() }

  private schedule() {
    this.placing = this.placing.then(() => this.place()).catch((e) => quiet('a comment not placed in the PDF (a newer PDF, say): the next placing does it', e))
  }

  private toggle() {
    this.on = !this.on
    setString(KEY, this.on ? '1' : '0')
    if (!this.on) this.card?.close()
    this.draw()
  }

  /** A page's runs of text, in PDF points from its top-left (read once per PDF; also what a click in it is matched by). */
  pageText(n: number): Promise<TextRun[]> {
    let got = this.texts.get(n)
    if (!got) {
      const doc = this.host.doc()
      got = (async () => {
        if (!doc) return []
        const page = await doc.getPage(n)
        const vp = page.getViewport({ scale: 1 })
        const content = await page.getTextContent()
        return content.items.flatMap((it) => {
          if (!('str' in it)) return []
          const m = Util.transform(vp.transform, it.transform)
          const size = Math.hypot(m[2], m[3]) || it.height
          return [{ str: it.str, x: m[4], y: m[5] - size * 0.8, w: it.width, h: size * 1.05, eol: it.hasEOL }]
        })
      })()
      this.texts.set(n, got)
    }
    return got
  }

  /** Where a comment on `source` is shaded in this PDF: boxes over its words; else SyncTeX's line
   *  (exact false); else, on the preamble, no boxes (pin: a marker in the margin). Also how a comment
   *  made in the PDF is checked to be shown where it was made (output.ts). */
  async locate(note: Pick<PdfNote, 'source' | 'around' | 'near' | 'whole' | 'macros'>): Promise<{ boxes: PdfBox[]; exact: boolean; pin: boolean }> {
    const pages = this.host.doc()?.numPages ?? 0
    if (note.whole) {
      // the preamble: its words on the first page if they're there (\title, \author), else a marker; a word
      // on its own only with its surroundings beside it (\usepackage{url} isn't on "url" in the text)
      const n = sourceWords(note.source, 0, note.source.length, note.macros).length
      const words = n ? anchorInPdf(note.source, [{ page: 1, runs: await this.pageText(1) }], TOP, note.around, n >= 2, note.macros) : null
      return { boxes: words ?? [], exact: true, pin: !words }
    }
    // the pages around SyncTeX's line (the source may have moved a little since the compile);
    // without SyncTeX, every page of a document that isn't too long
    const around = note.near ? [note.near.page - 1, note.near.page, note.near.page + 1] : pages <= 60 ? Array.from({ length: pages }, (_, i) => i + 1) : []
    const text = await Promise.all(around.filter((p) => p >= 1 && p <= pages).map(async (page) => ({ page, runs: await this.pageText(page) })))
    const boxes = anchorInPdf(note.source, text, note.near, note.around, true, note.macros)
    return { boxes: boxes ?? (note.near ? [note.near] : []), exact: !!boxes, pin: false }
  }

  private async place() {
    const gen = this.gen
    if (!this.host.doc()?.numPages) { this.draw(); return }
    for (const note of this.notes) {
      const key = `${note.source}\n${note.near ? `${note.near.page}:${Math.round(note.near.y)}` : ''}\n${note.around?.join('\n') ?? ''}`
      const was = this.placed.get(note.id)
      if (was?.key === key) { was.note = note; continue }
      const got = await this.locate(note)
      if (gen !== this.gen) return
      this.placed.set(note.id, { note, key, ...got })
    }
    let i = 0
    for (const note of this.notes) {
      const p = this.placed.get(note.id)
      if (p?.pin) p.boxes = [{ page: 1, x: PIN_AT + i++ * (PIN + PIN_GAP), y: PIN_AT, w: PIN, h: PIN }]
    }
    this.draw()
  }

  /** The shading on each page, and the button. */
  private draw() {
    const shown = this.notes.filter((n) => this.placed.get(n.id)?.boxes.length)
    const missing = this.notes.length - shown.length
    this.button.hidden = !this.notes.length
    this.button.replaceChildren(h('span', { 'aria-hidden': 'true' }, '💬'), ` ${shown.length}`)
    this.button.classList.toggle('on', this.on)
    this.button.setAttribute('aria-pressed', String(this.on))
    this.button.title = (this.on ? t('Comments are shaded in the PDF: click one to read and answer it. Click here to hide them.') : t('Show the comments in the PDF'))
      + (missing ? ` ${tn(missing, '({{n}} more isn’t in this PDF: its text is new since the last compile, or not in this document.)', '({{n}} more aren’t in this PDF: their text is new since the last compile, or not in this document.)')}` : '')
    this.host.pages().forEach((p, i) => {
      let layer = p.wrap.querySelector<HTMLElement>(':scope > .pdf-notes')
      if (!layer) { layer = h('div', { class: 'pdf-notes' }); p.wrap.firstElementChild?.after(layer) } // over the drawn page, under its text
      const height = p.points * p.ratio
      layer.replaceChildren(...(this.on ? shown : []).flatMap((n) => {
        const { boxes, exact, pin } = this.placed.get(n.id)!
        return boxes.filter((b) => b.page === i + 1).map((b) => {
          // (on the page: SyncTeX's box for a displayed equation's line can run past its edge)
          const x0 = Math.max(0, b.x - PAD), x1 = Math.min(p.points, b.x + b.w + PAD), y0 = Math.max(0, b.y - PAD), y1 = Math.min(height, b.y + b.h + PAD)
          return h('div', {
            class: `pdf-note ${n.kind}${exact ? '' : ' line'}${pin ? ' pin' : ''}${n.id === this.hot || n.id === this.card?.id ? ' hot' : ''}`, 'data-id': n.id,
            style: `left:${(x0 / p.points) * 100}%;top:${(y0 / height) * 100}%;width:${((x1 - x0) / p.points) * 100}%;height:${((y1 - y0) / height) * 100}%`,
          })
        })
      }))
    })
    if (this.card) {
      if (!this.on || !this.placed.get(this.card.id)?.boxes.length) this.card.close()
      else { this.card.fill(); this.card.place() }
    }
  }

  /** The comment under the mouse, if the comments are shown: the smallest, where they overlap. */
  private hit(e: MouseEvent): string | null {
    if (!this.on || !this.notes.length || (e.target as HTMLElement).closest?.('a, .pdf-comment')) return null
    const at = this.host.pointAt(e)
    if (!at) return null
    let best: string | null = null, area = Infinity
    for (const { note, boxes } of this.placed.values()) {
      const mine = boxes.filter((b) => b.page === at.page)
      if (!mine.some((b) => at.x >= b.x - PAD && at.x <= b.x + b.w + PAD && at.y >= b.y - PAD && at.y <= b.y + b.h + PAD)) continue
      const a = boxes.reduce((s, b) => s + b.w * b.h, 0)
      if (a < area) { area = a; best = note.id }
    }
    return best
  }

  private hover(id: string | null) {
    if (id === this.hot) return
    this.hot = id
    this.host.el.classList.toggle('on-note', !!id)
    for (const d of this.host.el.querySelectorAll<HTMLElement>('.pdf-note')) d.classList.toggle('hot', d.dataset.id === id || d.dataset.id === this.card?.id)
  }

  /** The comments in reading order: page, then down the page. */
  private ordered(): Placed[] {
    return [...this.placed.values()].filter((p) => p.boxes.length && this.notes.includes(p.note))
      .sort((a, b) => a.boxes[0].page - b.boxes[0].page || a.boxes[0].y - b.boxes[0].y || a.boxes[0].x - b.boxes[0].x)
  }

  /** Open a comment's card beside its text (scrolled into view first, if it isn't). */
  private open(id: string, scroll = false) {
    this.card?.close()
    const note = () => this.placed.get(id)?.note
    if (!note()) return
    const marks = () => [...this.host.el.querySelectorAll<HTMLElement>(`.pdf-note[data-id="${CSS.escape(id)}"]`)]
    if (scroll) marks()[0]?.scrollIntoView({ block: 'center' })
    const body = h('div', { class: 'pdf-note-body' })
    const head = h('div', { class: 'row pdf-note-head' })
    const reply = h('textarea', { class: 'rreply-in', rows: 1, placeholder: t('Reply…'), 'aria-label': t('Reply'), title: t('Enter to send, Shift+Enter for a new line') }) as HTMLTextAreaElement
    const buttons = h('div', { class: 'row end' })
    mentionPicker(reply, () => this.host.names?.() ?? []) // (its keys come before the reply's own Enter-to-send)
    // (the reply box stays put as the card is filled again, when someone else replies, say: it keeps what's typed and the focus)
    const box = h('div', { class: 'pdf-comment pdf-note-card', role: 'dialog', 'aria-label': t('Comment') }, head, body, this.actions?.reply ? reply : null, buttons) as HTMLDivElement
    const close = () => {
      box.remove()
      removeEventListener('resize', place)
      removeEventListener('keydown', esc, true)
      if (this.card?.id === id) this.card = null
      for (const d of marks()) d.classList.toggle('hot', d.dataset.id === this.hot)
    }
    const place = () => placeBeside(box, marks().map((d) => d.getBoundingClientRect()), this.host.el.getBoundingClientRect())
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape' && !reply.value.trim()) { e.stopPropagation(); close(); this.host.el.focus({ focusVisible: false } as FocusOptions) } }
    reply.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return
      e.preventDefault()
      if (!reply.value.trim()) return
      this.actions?.reply?.(id, reply.value)
      reply.value = ''
    })
    reply.addEventListener('input', () => { reply.style.height = 'auto'; reply.style.height = `${reply.scrollHeight + 2}px` })
    const fill = () => {
      const n = note()
      if (!n) return
      const list = this.ordered(), i = list.findIndex((p) => p.note.id === id)
      const step = (d: number) => { const next = list[(i + d + list.length) % list.length]; if (next) this.open(next.note.id, true) }
      head.replaceChildren(...some(
        h('span', { class: `rkind ${n.kind}` }, n.kind === 'comment' ? t('💬 Comment') : t('✎ Suggestion')),
        h('span', { class: 'muted small spacer' }, ' ', author(n.by, n.signed), ` · ${when(n.at)}`),
        list.length > 1 ? h('span', { class: 'pdf-note-nav' },
          h('button', { class: 'icon', title: t('Previous comment'), 'aria-label': t('Previous comment'), onclick: () => step(-1) }, '‹'),
          h('span', { class: 'muted small' }, `${i + 1}/${list.length}`),
          h('button', { class: 'icon', title: t('Next comment'), 'aria-label': t('Next comment'), onclick: () => step(1) }, '›')) : null,
        h('button', { class: 'icon', title: t('Close'), 'aria-label': t('Close'), onclick: close }, '✕')))
      const exact = this.placed.get(id)?.exact
      body.replaceChildren(...some(
        n.kind === 'comment' ? h('div', { class: 'rtext' }, n.text)
          : h('div', { class: 'rtext' }, ...tNodes('Replace {{old}} with {{new}}', { old: h('del', {}, n.quote.slice(0, 300)), new: h('ins', {}, n.text.slice(0, 300) || '∅') })),
        exact ? null : h('p', { class: 'muted small' }, t('Its exact words aren’t in this PDF (maths or a table, say), so the line it’s on is shaded.')),
        n.whole ? h('p', { class: 'muted small' }, t('On the preamble:'), ' ', h('code', {}, n.quote.length > 120 ? `${n.quote.slice(0, 120)}…` : n.quote)) : null,
        ...n.replies.map((rp) => h('div', { class: 'rreply' }, author(String(rp.by).slice(0, 64), rp.signed), ` ${rp.text}`, h('span', { class: 'muted small' }, ` · ${when(rp.at)}`)))))
      buttons.replaceChildren(...some(
        h('button', { onclick: () => this.actions?.source(id), title: n.kind === 'suggestion' ? t('Accept or reject it in the editor') : t('Show it in the editor') }, t('Show in source')),
        n.kind === 'comment' && this.actions?.resolve ? h('button', { onclick: () => { this.actions?.resolve?.(id); close() } }, t('Resolve')) : null))
    }
    this.card = { id, close, place, fill }
    fill()
    document.body.append(box)
    for (const d of marks()) d.classList.add('hot')
    addEventListener('resize', place)
    addEventListener('keydown', esc, true)
    place() // (the focus stays on the PDF: the arrow keys still turn its pages)
  }
}
