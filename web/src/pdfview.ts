// Renders a PDF into a scrollable stack of pages with PDF.js. Every page has its place and size,
// but only those on or near the screen are drawn (a 200-page thesis at full sharpness wouldn't fit
// in memory), and the document stays open between redraws. Keeps the scroll position across
// recompiles, so they don't jump you back to page 1. Over each drawn page lie PDF.js's text layer
// (invisible text in place, to select and copy) and its link layer (hyperref's citations,
// references and URLs), with a link service of our own that scrolls this view.
import * as pdfjs from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { t } from './i18n'
import { h } from './dom'
import { icon } from './icons'
import { openContextMenu, type MenuItem } from './contextmenu'
import { quiet } from './quiet'
import { mentionPicker } from './mention'
import { getString, setString } from './store'
import { PdfNotes, placeBeside } from './pdfnotes'

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl
export { pdfjs }
export const openPdf = (data: Uint8Array) => pdfjs.getDocument({ data: data.slice(), cMapUrl: new URL('/cmaps/', location.href).href, cMapPacked: true })

// 1 fits the page's width to the pane; well below that, for a whole page (or several) on a big screen
const ZOOM_STEPS = [0.1, 0.15, 0.2, 0.25, 0.33, 0.5, 0.67, 0.75, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3]
const MIN_ZOOM = ZOOM_STEPS[0], MAX_ZOOM = ZOOM_STEPS[ZOOM_STEPS.length - 1]
const ZOOM_KEY = 'texloom.pdfZoom'
/** The zoom last chosen: a number, or 'page' (a whole page in view, whatever the pane's size). */
const savedZoom = (): number | 'page' => {
  const v = getString(ZOOM_KEY)
  if (v === 'page') return v
  const z = Number(v)
  return z >= MIN_ZOOM && z <= MAX_ZOOM ? z : 1
}
const MAX_PAGE_PIXELS = 6e6 // one page's canvas, however far zoomed in
const NEAR = 1, FAR = 3 // screens above and below: pages this near are drawn; this far, their canvases are freed
const GAP = 12 // px between pages, and around them (the .pdf padding and gap)
// Printing draws its own copy of each page. The site's security rules allow no frames, which
// handing the PDF to the browser's own viewer for printing would need. 200 dpi prints text well
// and keeps a long document's pages within memory.
const PRINT_DPI = 200, MAX_PRINT_PIXELS = 8e6

/** A canvas with no pixels (a new one has 300 × 150), standing in for a page not drawn. */
const emptyCanvas = () => { const c = document.createElement('canvas'); c.width = c.height = 0; return c }

/** A point on a page, in PDF points from its top-left. */
export interface PdfPoint { page: number; x: number; y: number }
/** Text selected in the PDF: what it says, where it starts and ends, and the boxes it covers. */
export interface PdfSelection { text: string; start: PdfPoint; end: PdfPoint; boxes: (PdfPoint & { w: number; h: number })[] }
/** Where a comment on a selection would go in the source, and how to add it there. */
export interface CommentTarget {
  where: string // file:line
  quote: string // the source text it's on
  exact: boolean // false: the selected words weren't found, so it's on the line(s) they came from
  save(text: string): Promise<string | null> // null, or why it couldn't be added
}

interface Page { wrap: HTMLDivElement; canvas: HTMLCanvasElement; layers: HTMLElement[]; points: number; ratio: number; drawn: number }

/** Web and mail links a PDF may open; anything else (javascript:, file:, …) isn't followed. */
export const SAFE_LINK = /^(https?:|mailto:)/i

/** Where an internal link goes: its page, and the explicit destination it names (null if it goes nowhere in `doc`). */
export async function destination(doc: pdfjs.PDFDocumentProxy, dest: string | unknown[] | Promise<unknown[]>): Promise<{ page: number; explicit: unknown[] } | null> {
  const explicit = typeof dest === 'string' ? await doc.getDestination(dest) : await dest
  if (!Array.isArray(explicit)) return null
  const ref = explicit[0]
  let page: number
  try {
    page = Number.isInteger(ref) ? (ref as number) + 1 : (await doc.getPageIndex(ref as never)) + 1
  } catch { return null }
  return page >= 1 && page <= doc.numPages ? { page, explicit } : null
}

/** What PDF.js's link layer asks of the viewer it sits in (its own PDFLinkService drives its own
 *  viewer): where an internal link goes, and how an external one opens. */
class PdfLinks {
  readonly eventBus = null // no forms or scripting here, so nothing listens
  doc: pdfjs.PDFDocumentProxy | null = null
  constructor(private go: (page: number, top: number | null) => void, private pages: () => number) {}

  addLinkAttributes(link: HTMLAnchorElement, url: string) {
    if (SAFE_LINK.test(url)) {
      link.href = url
      link.title = url
      link.target = '_blank' // never in place of the app
      link.rel = 'noopener noreferrer nofollow'
    } else {
      link.removeAttribute('href')
      link.title = t('Link not followed: {{url}}', { url })
    }
  }
  // An internal link's address would be this page's with a #fragment, which here holds the
  // project's key: they get none (the click is handled, and a copied address leaks nothing).
  getDestinationHash() { return '#' }
  getAnchorUrl() { return '#' }

  async goToDestination(dest: string | unknown[] | Promise<unknown[]>) {
    const doc = this.doc
    if (!doc) return
    const to = await destination(doc, dest)
    if (!to || to.page > this.pages()) return
    const { page, explicit } = to
    const kind = explicit[1] as { name?: string } | undefined
    // the destination's top edge, in PDF points from the page's bottom (none: the top of the page)
    const name = kind?.name
    const top = name === 'XYZ' ? explicit[3] : name === 'FitH' || name === 'FitBH' ? explicit[2] : name === 'FitR' ? explicit[5] : null
    this.go(page, typeof top === 'number' ? top : null)
  }

  executeNamedAction(action: string) {
    const n = this.pages()
    const now = this.current()
    const to = action === 'NextPage' ? now + 1 : action === 'PrevPage' ? now - 1 : action === 'FirstPage' ? 1 : action === 'LastPage' ? n : 0
    if (to >= 1 && to <= n) this.go(to, null)
  }
  current: () => number = () => 1
  executeSetOCGState() {}
  async getAttachmentContent() { return null }
}

export class PdfView {
  readonly el: HTMLDivElement
  /** Double-click or “Go to source” on a page: page number (1-based) and position in PDF points from the top-left. */
  onPick: ((page: number, x: number, y: number) => void) | null = null
  /** Comments on selected text: where in the source one would go (or why it can't). Unset: no commenting. */
  onComment: ((sel: PdfSelection) => Promise<CommentTarget | string>) | null = null
  /** The names typing @ in a comment or reply offers (the project's collaborators). */
  mentionNames: () => string[] = () => []
  /** Comment boxes open over this view. */
  private boxes = new Set<{ place: () => void; close: () => void; area: HTMLTextAreaElement }>()
  /** More right-click items, after “Go to source here”. */
  menuExtras: (() => MenuItem[]) | null = null
  /** Where the PDF was last clicked (what “go to source” uses), in PDF points. */
  private lastClick: { page: number; x: number; y: number } | null = null
  private menu: (() => void) | null = null
  /** Which page, zoom out, the current zoom (which goes back to normal size), zoom in, print. Shown once there is a PDF. */
  readonly controls: HTMLElement
  private pageBox: HTMLInputElement
  private pageTotal: HTMLElement
  private printBtn: HTMLButtonElement
  private pageFrame = 0
  private zoomOut: HTMLButtonElement
  private zoomReset: HTMLButtonElement
  private zoomIn: HTMLButtonElement
  private zoom = 1
  /** Fit a whole page in view: the zoom follows the pane's size (and the page's shape). */
  private fitPage = false
  private zoomTimer: ReturnType<typeof setTimeout> | undefined
  private pages: Page[] = []
  private gen = 0
  private last: Uint8Array | null = null
  private doc: pdfjs.PDFDocumentProxy | null = null
  private task: pdfjs.PDFDocumentLoadingTask | null = null
  private width = 0 // the pages' width now, in CSS pixels
  private drawing = false
  private renderedWidth = 0
  private links = new PdfLinks((page, top) => this.jumpTo(page, top), () => this.pages.length)
  /** The project's comments, shaded in the PDF (pdfnotes.ts): the host gives them and says what their buttons do. */
  readonly notes: PdfNotes
  /** Where the view was before following a link inside the PDF (Back returns there). */
  private before: number | null = null
  private backBtn: HTMLButtonElement
  constructor() {
    this.el = document.createElement('div')
    this.el.className = 'pdf'
    this.el.tabIndex = 0 // so that, once clicked, the arrow keys turn its pages
    this.notes = new PdfNotes({ el: this.el, pages: () => this.pages, doc: () => this.doc, pointAt: (e) => this.pointAt(e), names: () => this.mentionNames() })
    const saved = savedZoom()
    if (saved === 'page') this.fitPage = true; else this.zoom = saved
    // Re-render at the new width after the pane is resized (canvases scale via CSS meanwhile).
    let timer: ReturnType<typeof setTimeout> | undefined
    new ResizeObserver(() => {
      const w = this.el.clientWidth
      if (!this.pages.length || !w) return
      if (this.fitPage) { // a taller or shorter pane changes the zoom that fits a page
        const z = this.pageFitZoom()
        if (Math.abs(z - this.zoom) > 0.0005) { this.zoom = z; this.showZoom(); this.layout(); clearTimeout(timer); timer = setTimeout(() => this.update(), 250) }
      }
      if (Math.abs(w - this.renderedWidth) < 24) return
      this.renderedWidth = w
      this.layout()
      clearTimeout(timer)
      timer = setTimeout(() => this.update(), 250)
    }).observe(this.el)
    this.el.addEventListener('pointerdown', (e) => {
      if (e.button === 0) this.lastClick = this.pointAt(e) ?? this.lastClick
      // while text is being selected, the layer's end marker covers the page (as in PDF.js's own
      // viewer), so dragging past the last line doesn't select the whole page
      const layer = (e.target as HTMLElement).closest?.('.textLayer')
      if (layer) {
        layer.classList.add('selecting')
        window.addEventListener('pointerup', () => layer.classList.remove('selecting'), { once: true })
      }
    })
    // a link inside the PDF is followed by the link layer; its address (#) must never become the
    // page's, whose #fragment holds the project's key
    this.el.addEventListener('click', (e) => {
      const a = (e.target as HTMLElement).closest?.('a')
      if (a && this.el.contains(a) && !a.href.match(SAFE_LINK)) e.preventDefault()
    }, true)
    this.el.addEventListener('dblclick', (e) => {
      const at = this.pointAt(e)
      if (at) this.onPick?.(at.page, at.x, at.y)
    })
    // right-click: a small menu (the canvas has nothing useful in the browser's own)
    this.el.addEventListener('contextmenu', (e) => {
      const at = this.pointAt(e)
      if (!at || !this.onPick) return
      e.preventDefault()
      this.lastClick = at
      const sel = this.selectedText()
      const where = sel && this.onComment ? this.selection() : null
      const copy: MenuItem[] = sel ? [[t('Copy'), () => { void navigator.clipboard.writeText(sel).catch((e) => quiet('the clipboard refused (no permission)', e)) }]] : []
      const comment: MenuItem[] = where ? [[t('Add a comment…'), () => this.commentOn(where)]] : []
      this.openMenu(e.clientX, e.clientY, [...comment, ...copy, [t('Go to source here'), () => this.onPick?.(at.page, at.x, at.y)], ...(this.menuExtras?.() ?? [])])
    })
    this.el.addEventListener('keydown', (e) => {
      // C comments on the selection (nothing is typed in the PDF, so a plain key is free; the editor's
      // ⌘⌥M also works here, except in a popped-out window on a Mac, where it minimises the windows)
      const plainC = e.key.toLowerCase() === 'c' && !e.metaKey && !e.ctrlKey && !e.altKey
      if ((plainC || (e.code === 'KeyM' && e.altKey && (e.metaKey || e.ctrlKey))) && this.onComment) {
        const sel = this.selectedText() && this.selection()
        if (sel) { e.preventDefault(); this.commentOn(sel) }
        return
      }
      if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || !this.pages.length) return
      const page = this.fitPage ? { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -1, ArrowDown: 1 } : { ArrowLeft: -1, ArrowRight: 1 }
      const d = (page as Record<string, number>)[e.key]
      if (d) { e.preventDefault(); this.turn(d) }
      else if (e.key === 'Home' || e.key === 'End') { e.preventDefault(); this.goToPage(e.key === 'Home' ? 1 : this.pages.length) }
    })
    this.el.addEventListener('scroll', () => {
      this.closeMenu()
      this.boxes.forEach((b) => b.place())
      this.notes.reposition()
      this.pageFrame ||= requestAnimationFrame(() => { this.pageFrame = 0; this.showPage(); this.update() })
    }, { passive: true })
    // Ctrl or ⌘ + scroll; a trackpad pinch arrives as Ctrl + scroll
    this.el.addEventListener('wheel', (e) => {
      if (!e.ctrlKey && !e.metaKey) return
      e.preventDefault()
      const box = this.el.getBoundingClientRect()
      this.setZoom(this.zoom * Math.exp(-e.deltaY * 0.01), e.clientX - box.left, e.clientY - box.top)
    }, { passive: false })
    this.zoomOut = h('button', { title: t('Zoom out'), 'aria-label': t('Zoom out'), onclick: () => this.step(-1) }, '−')
    this.zoomReset = h('button', { class: 'pct', title: t('Fit the width or a whole page, or choose a size'), 'aria-haspopup': 'menu', onclick: () => {
      const r = this.zoomReset.getBoundingClientRect()
      this.openMenu(r.left, r.bottom + 2, [
        [t('Fit width'), () => this.setZoom(1)],
        [t('Fit page'), () => this.setFitPage()],
        ...[0.25, 0.5, 0.75, 1.5, 2].map((z): MenuItem => [`${Math.round(z * 100)}%`, () => this.setZoom(z)]),
      ])
    } })
    this.zoomIn = h('button', { title: t('Zoom in'), 'aria-label': t('Zoom in'), onclick: () => this.step(1) }, '+')
    this.pageBox = h('input', {
      class: 'pagebox', inputmode: 'numeric', autocomplete: 'off', title: t('Go to page'), 'aria-label': t('Go to page'),
      onfocus: () => this.pageBox.select(),
      onblur: () => this.showPage(),
      onkeydown: (e: KeyboardEvent) => {
        if (e.key === 'Enter') { e.preventDefault(); this.goToPage(Number(this.pageBox.value)); this.pageBox.blur() }
        else if (e.key === 'Escape') this.pageBox.blur()
      },
    })
    this.pageTotal = h('span', { class: 'muted' })
    this.backBtn = h('button', { class: 'pdfback', hidden: true, title: t('Back to where you were before following a link'), onclick: () => this.back() }, t('↩ Back'))
    this.links.current = () => this.currentPage()
    this.printBtn = h('button', { class: 'iconbtn', title: t('Print the PDF'), 'aria-label': t('Print'), onclick: () => { this.print().catch((e) => { this.printDone(); alert(t('Couldn’t prepare the PDF for printing: {{error}}', { error: e })) }) } }, icon('print'))
    this.controls = h('span', { class: 'pdfcontrols', hidden: true },
      this.backBtn,
      h('span', { class: 'pdfpage' }, this.pageBox, this.pageTotal),
      h('span', { class: 'pdfzoom', role: 'group', 'aria-label': t('PDF zoom') }, this.zoomOut, this.zoomReset, this.zoomIn),
      this.notes.button,
      this.printBtn)
    this.showZoom()
  }

  /** Follow a link inside the PDF: to `top` (PDF points from the page's bottom) on `page`, or its top. */
  private jumpTo(page: number, top: number | null) {
    const p = this.pages[page - 1]
    if (!p) return
    this.before = this.el.scrollTop
    this.backBtn.hidden = false
    const y = top == null ? 0 : Math.max(0, p.points * p.ratio - top) * this.scaleOf(p)
    this.el.scrollTop += p.wrap.getBoundingClientRect().top - this.el.getBoundingClientRect().top + y - GAP
  }

  private back() {
    if (this.before != null) this.el.scrollTop = this.before
    this.before = null
    this.backBtn.hidden = true
  }

  /** The selection in this PDF, with where it is on its pages. */
  private selection(): PdfSelection | null {
    const sel = window.getSelection()
    if (!sel || sel.isCollapsed || !sel.rangeCount || !sel.anchorNode || !this.el.contains(sel.anchorNode)) return null
    const boxes: PdfSelection['boxes'] = []
    for (const r of sel.getRangeAt(0).getClientRects()) {
      if (r.width < 1 || r.height < 1) continue
      const i = this.pages.findIndex((p) => { const b = p.wrap.getBoundingClientRect(); return r.left + r.width / 2 >= b.left && r.left + r.width / 2 <= b.right && r.top + r.height / 2 >= b.top && r.top + r.height / 2 <= b.bottom })
      if (i < 0) continue
      const b = this.pages[i].wrap.getBoundingClientRect(), s = this.scaleOf(this.pages[i])
      boxes.push({ page: i + 1, x: (r.left - b.left) / s, y: (r.top - b.top) / s, w: r.width / s, h: r.height / s })
    }
    if (!boxes.length) return null
    const first = boxes[0], last = boxes[boxes.length - 1]
    return {
      text: sel.toString(), boxes,
      start: { page: first.page, x: first.x + 0.5, y: first.y + first.h / 2 },
      end: { page: last.page, x: last.x + last.w - 0.5, y: last.y + last.h / 2 },
    }
  }

  /** A comment box beside the selected text (placed as pdfnotes.ts places a comment's card), which
   *  stays marked meanwhile: the PDF stays in view. */
  private commentOn(sel: PdfSelection) {
    if (!this.onComment) return
    for (const b of [...this.boxes]) if (!b.area.value.trim()) b.close() // an empty one gives way
    window.getSelection()?.removeAllRanges()
    const marks = sel.boxes.map((b) => ({ b, el: h('div', { class: 'pdf-pending' }) as HTMLDivElement }))
    const quote = h('blockquote', { class: 'review-quote' }, t('Finding the text in the source…'))
    const note = h('p', { class: 'muted small', hidden: true })
    const area = h('textarea', { class: 'review-write', rows: 3, placeholder: t('Write your comment…'), 'aria-label': t('Add a comment') }) as HTMLTextAreaElement
    const add = h('button', { class: 'primary', disabled: true }, t('Add comment')) as HTMLButtonElement
    mentionPicker(area, () => this.mentionNames())
    const box = h('div', { class: 'pdf-comment', role: 'dialog', 'aria-label': t('Add a comment') },
      h('b', {}, t('Add a comment')), quote, note, area,
      h('div', { class: 'row end' }, h('span', { class: 'muted small spacer' }, t('⌘Enter or Ctrl+Enter to save')),
        h('button', { onclick: () => close() }, t('Cancel')), add)) as HTMLDivElement
    // beside the text: below it, else above it, else wherever it fits; never covering it if it can help it
    const place = () => {
      const rects: DOMRect[] = []
      for (const { b, el } of marks) {
        const p = this.pages[b.page - 1]
        if (!p) continue
        if (el.parentElement !== p.wrap) p.wrap.append(el) // (a recompile makes new pages)
        const s = this.scaleOf(p)
        Object.assign(el.style, { left: `${b.x * s}px`, top: `${b.y * s}px`, width: `${b.w * s}px`, height: `${b.h * s}px` })
        rects.push(el.getBoundingClientRect())
      }
      placeBeside(box, rects, this.el.getBoundingClientRect())
    }
    const close = () => {
      marks.forEach(({ el }) => el.remove())
      box.remove()
      removeEventListener('resize', place)
      this.boxes.delete(entry)
    }
    const entry = { place, close, area }
    this.boxes.add(entry)
    document.body.append(box)
    addEventListener('resize', place)
    place()
    area.focus()
    let target: CommentTarget | null = null
    const save = async () => {
      if (!target || !area.value.trim() || add.disabled) { area.focus(); return }
      add.disabled = true
      const why = await target.save(area.value).catch((e) => String(e))
      if (why) { note.hidden = false; note.textContent = why; add.disabled = false; return }
      close()
    }
    add.onclick = save
    area.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void save() }
      else if (e.key === 'Escape' && !area.value.trim()) { e.preventDefault(); close(); this.el.focus({ focusVisible: false } as FocusOptions) }
    })
    this.onComment(sel).then((found) => {
      if (!this.boxes.has(entry)) return
      if (typeof found === 'string') { quote.textContent = found; quote.classList.add('error'); return }
      target = found
      quote.textContent = found.quote.length > 300 ? `${found.quote.slice(0, 300)}…` : found.quote
      quote.title = found.where
      if (!found.exact) {
        note.hidden = false
        note.textContent = t('These exact words aren’t in the source (generated text, maths or a table, say), so the comment goes on the line they come from ({{where}}).', { where: found.where })
      }
      add.disabled = false
      place()
    }).catch((e) => { quote.textContent = String(e) })
  }

  /** Text selected in this PDF, if any. */
  private selectedText(): string {
    const sel = window.getSelection()
    if (!sel || sel.isCollapsed || !sel.anchorNode || !this.el.contains(sel.anchorNode)) return ''
    return sel.toString()
  }

  /** The previous or next page; back first to the top of this one if that's out of view. */
  private turn(d: number) {
    const i = this.currentPage() - 1
    const above = this.pages[i].wrap.getBoundingClientRect().top < this.el.getBoundingClientRect().top - 4
    this.goToPage((d < 0 && above ? i : i + d) + 1)
  }

  /** The zoom at which the page in view (else the first) fits the pane whole. Never past the width. */
  private pageFitZoom(): number {
    const p = this.pages[Math.max(0, this.currentPage() - 1)] ?? this.pages[0]
    const across = Math.max(160, this.el.clientWidth - 24)
    const z = (this.el.clientHeight - 2 * GAP) / (across * (p?.ratio ?? 1.414))
    return Math.min(1, Math.max(MIN_ZOOM, z))
  }

  private setFitPage() {
    const page = this.currentPage()
    this.setZoom(this.pageFitZoom())
    this.fitPage = true
    setString(ZOOM_KEY, 'page')
    this.showZoom()
    this.goToPage(page)
    this.showPage()
  }

  /** The page one is on: the first page in view if the whole of it is (zoomed out, with several in view,
   *  it's the one at the top, not whichever is at the middle); otherwise the one at the middle of the view. */
  /** The page at the top of the view (1-based). */
  currentPage(): number {
    const view = this.el.getBoundingClientRect(), bottom = view.top + this.el.clientHeight
    const first = this.pages.findIndex((p) => p.wrap.getBoundingClientRect().bottom > view.top)
    const r = first >= 0 ? this.pages[first].wrap.getBoundingClientRect() : null
    if (r && r.top >= view.top - 1 && r.bottom <= bottom + 1) return first + 1
    const mid = view.top + this.el.clientHeight / 2
    const i = this.pages.findIndex((p) => p.wrap.getBoundingClientRect().bottom >= mid)
    return i < 0 ? this.pages.length : i + 1
  }

  private showPage() {
    if (this.pages.length && document.activeElement !== this.pageBox) this.pageBox.value = String(this.currentPage())
  }

  private goToPage(n: number) {
    if (!Number.isInteger(n) || !this.pages.length) return
    const p = this.pages[Math.min(this.pages.length, Math.max(1, n)) - 1]
    this.el.scrollTop += p.wrap.getBoundingClientRect().top - this.el.getBoundingClientRect().top - 12
  }

  /** Draw every page for the printer and open the browser's print dialog. */
  private async print() {
    if (!this.last || this.printBtn.disabled) return
    this.printBtn.disabled = true
    const label = [...this.printBtn.childNodes]
    this.printDone = () => { this.printBtn.disabled = false; this.printBtn.replaceChildren(...label) }
    const task = openPdf(this.last) // its own copy: the view's pages stay as they are
    const sheets = h('div', { class: 'print-sheets' })
    const urls: string[] = []
    let size = ''
    try {
      const doc = await task.promise
      for (let i = 1; i <= doc.numPages; i++) {
        this.printBtn.replaceChildren(icon('print'), ' ', t('Preparing… ({{done}} of {{total}})', { done: i, total: doc.numPages }))
        const page = await doc.getPage(i)
        const base = page.getViewport({ scale: 1 })
        if (i === 1) size = `${base.width}pt ${base.height}pt`
        const vp = page.getViewport({ scale: Math.min(PRINT_DPI / 72, Math.sqrt(MAX_PRINT_PIXELS / (base.width * base.height))) })
        const canvas = document.createElement('canvas')
        canvas.width = Math.floor(vp.width)
        canvas.height = Math.floor(vp.height)
        await page.render({ canvas, viewport: vp, intent: 'print' }).promise
        const blob = await new Promise<Blob | null>((res) => canvas.toBlob(res, 'image/png'))
        canvas.width = canvas.height = 0 // a long document won't fit in memory as canvases
        if (!blob) throw new Error('canvas')
        const url = URL.createObjectURL(blob)
        urls.push(url)
        sheets.append(h('img', { src: url, alt: '' }))
      }
    } finally { void task.destroy() }
    const style = h('style', {}, `@media print { @page { size: ${size}; margin: 0; } }`)
    document.head.append(style)
    document.body.append(sheets)
    // loaded, not all decoded at once: the browser decodes them as it prints
    await Promise.all([...sheets.querySelectorAll('img')].map((img) => img.complete ? null : new Promise((res) => { img.onload = img.onerror = res })))
    document.body.classList.add('printing')
    window.addEventListener('afterprint', () => {
      document.body.classList.remove('printing')
      sheets.remove()
      style.remove()
      urls.forEach((url) => URL.revokeObjectURL(url))
      this.printDone()
    }, { once: true })
    window.print()
  }
  private printDone: () => void = () => {}

  private showZoom() {
    this.zoomReset.replaceChildren(`${Math.round(this.zoom * 100)}%`, icon('chevron')) // ▾: it opens a menu (Fit width, Fit page)
    this.zoomReset.classList.toggle('fit-page', this.fitPage)
    this.zoomOut.disabled = this.zoom <= MIN_ZOOM
    this.zoomIn.disabled = this.zoom >= MAX_ZOOM
    this.el.classList.toggle('zoomed', this.zoom > 1) // wider than the pane: scrolls sideways
  }

  private step(direction: 1 | -1) {
    const next = direction > 0 ? ZOOM_STEPS.find((z) => z > this.zoom + 0.001) : [...ZOOM_STEPS].reverse().find((z) => z < this.zoom - 0.001)
    if (next) this.setZoom(next)
  }

  /** Width of a page at this zoom, in CSS pixels. A very narrow pane scrolls sideways instead of failing. */
  private pageWidth() { return Math.max(160, this.el.clientWidth - 24) * this.zoom }

  /** Resize what's on show at once, keeping (x, y) in the pane where it is, and draw it sharply a moment later. */
  private setZoom(zoom: number, x = this.el.clientWidth / 2, y = this.el.clientHeight / 2) {
    this.zoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom))
    this.fitPage = false
    setString(ZOOM_KEY, String(this.zoom))
    const across = (this.el.scrollLeft + x) / Math.max(1, this.el.scrollWidth)
    const down = (this.el.scrollTop + y) / Math.max(1, this.el.scrollHeight)
    this.showZoom()
    if (!this.pages.length) return
    this.layout()
    this.el.scrollLeft = across * this.el.scrollWidth - x
    this.el.scrollTop = down * this.el.scrollHeight - y
    this.showPage() // (when the zoom doesn't scroll, no scroll event says so)
    clearTimeout(this.zoomTimer)
    this.zoomTimer = setTimeout(() => this.update(), 300) // sharp again, once the zooming stops
  }

  /** Size every page for the current width (drawn ones stretch until they're drawn again). */
  private layout() {
    this.width = this.pageWidth()
    for (const p of this.pages) {
      p.wrap.style.width = `${Math.floor(this.width)}px`
      p.wrap.style.height = `${Math.floor(this.width * p.ratio)}px`
      p.canvas.style.width = `${Math.floor(this.width)}px`
      p.wrap.style.setProperty('--total-scale-factor', String(this.width / p.points)) // the text and link layers follow
    }
  }

  private scaleOf(p: Page) { return this.width / p.points }

  /** Draw the pages near the screen at the current size, nearest first, and free those far away. */
  private update() {
    if (!this.doc || !this.pages.length || this.drawing) return
    const view = this.el.getBoundingClientRect(), h = Math.max(1, view.height)
    let next: Page | null = null, best = Infinity
    for (const p of this.pages) {
      const r = p.wrap.getBoundingClientRect()
      const away = r.bottom < view.top ? view.top - r.bottom : r.top > view.bottom ? r.top - view.bottom : 0
      if (away > FAR * h) { if (p.drawn) this.free(p) }
      else if (away <= NEAR * h && p.drawn !== this.width && away < best) { best = away; next = p }
    }
    if (!next) return
    this.drawing = true
    const gen = this.gen
    this.draw(next).catch((e) => quiet('a page not drawn (cancelled by a newer draw, say): the next draw does it', e)).finally(() => {
      this.drawing = false
      if (gen === this.gen) this.update() // the next one
    })
  }

  private free(p: Page) {
    const blank = emptyCanvas()
    blank.style.width = p.canvas.style.width
    p.canvas.replaceWith(blank)
    p.canvas.width = p.canvas.height = 0
    p.canvas = blank
    p.layers.forEach((l) => l.remove())
    p.layers = []
    p.drawn = 0
    p.wrap.classList.add('blank')
  }

  /** Draw one page at the current width, off screen, then put it in place. */
  private async draw(p: Page, doc = this.doc) {
    if (!doc) return
    const width = this.width
    const page = await doc.getPage(this.pages.indexOf(p) + 1 || 1)
    const vp = page.getViewport({ scale: width / p.points })
    const dpr = Math.min(window.devicePixelRatio || 1, Math.sqrt(MAX_PAGE_PIXELS / (vp.width * vp.height)))
    const canvas = document.createElement('canvas')
    canvas.width = Math.floor(vp.width * dpr)
    canvas.height = Math.floor(vp.height * dpr)
    canvas.style.width = `${Math.floor(width)}px`
    await page.render({ canvas, viewport: vp, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined }).promise
    const layers = await this.layersFor(page, vp).catch(() => [])
    if (!this.pages.includes(p)) { canvas.width = canvas.height = 0; return } // a newer document came meanwhile
    p.canvas.replaceWith(canvas)
    p.canvas.width = p.canvas.height = 0
    p.canvas = canvas
    p.layers.forEach((l) => l.remove())
    p.layers = layers
    p.wrap.style.setProperty('--total-scale-factor', String(this.width / p.points))
    p.wrap.append(...layers)
    p.drawn = width
    p.wrap.classList.remove('blank')
  }

  /** The page's text, to select, and its links, to follow, laid over the drawn page. */
  private async layersFor(page: pdfjs.PDFPageProxy, vp: pdfjs.PageViewport): Promise<HTMLElement[]> {
    const text = h('div', { class: 'textLayer' }) as HTMLDivElement
    await new pdfjs.TextLayer({ textContentSource: page.streamTextContent({ includeMarkedContent: true, disableNormalization: true }), container: text, viewport: vp }).render()
    text.append(h('div', { class: 'endOfContent' }))
    const annotations = await page.getAnnotations({ intent: 'display' })
    if (!annotations.length) return [text]
    const links = h('div', { class: 'annotationLayer' }) as HTMLDivElement
    const layer = new pdfjs.AnnotationLayer({ div: links, page, viewport: vp.clone({ dontFlip: true }), linkService: this.links,
      accessibilityManager: null, annotationCanvasMap: null, annotationEditorUIManager: null, structTreeLayer: null, commentManager: null } as never)
    // no form fields or scripts: a LaTeX PDF's are its links (anything else stays as drawn)
    await layer.render({ annotations, renderForms: false, enableScripting: false, hasJSActions: false, imageResourcesPath: '', linkService: this.links } as never)
    return [text, links]
  }

  /** The page and PDF-point position under a mouse event, if it's on a page. */
  private pointAt(e: MouseEvent): { page: number; x: number; y: number } | null {
    const wrap = (e.target as HTMLElement).closest?.('.page') as HTMLDivElement | null
    const i = this.pages.findIndex((p) => p.wrap === wrap)
    if (i < 0) return null
    const rect = wrap!.getBoundingClientRect()
    const s = this.scaleOf(this.pages[i])
    return { page: i + 1, x: (e.clientX - rect.left) / s, y: (e.clientY - rect.top) / s }
  }

  /** The point “go to source” should use: the last click if it's still in view, else the middle of the view. */
  focusPoint(): { page: number; x: number; y: number } | null {
    if (!this.pages.length) return null
    const view = this.el.getBoundingClientRect()
    const visible = (page: number, y: number) => {
      const p = this.pages[page - 1]
      if (!p) return false
      const top = p.wrap.getBoundingClientRect().top + y * this.scaleOf(p)
      return top >= view.top && top <= view.bottom
    }
    if (this.lastClick && visible(this.lastClick.page, this.lastClick.y)) return this.lastClick
    const mid = view.top + view.height / 2
    let best = 0, dist = Infinity
    this.pages.forEach((p, i) => {
      const r = p.wrap.getBoundingClientRect()
      const d = mid < r.top ? r.top - mid : mid > r.bottom ? mid - r.bottom : 0
      if (d < dist) { dist = d; best = i }
    })
    const p = this.pages[best], r = p.wrap.getBoundingClientRect()
    const s = this.scaleOf(p)
    const y = Math.max(0, Math.min(r.height, mid - r.top)) / s
    return { page: best + 1, x: r.width / 2 / s, y }
  }

  private openMenu(x: number, y: number, items: MenuItem[]) {
    this.closeMenu()
    this.menu = openContextMenu(x, y, items, () => { this.menu = null })
  }
  private closeMenu() { this.menu?.() }

  /** Briefly highlight a box (PDF points from the page's top-left) and scroll it into view. */
  highlight(page: number, x: number, y: number, w: number, h: number) {
    const p = this.pages[page - 1]
    if (!p) return
    const mark = document.createElement('div')
    mark.className = 'pdf-mark'
    const s = this.scaleOf(p)
    Object.assign(mark.style, { left: `${(x - 2) * s}px`, top: `${(y - 2) * s}px`, width: `${(w + 4) * s}px`, height: `${(h + 4) * s}px` })
    p.wrap.append(mark)
    mark.scrollIntoView({ block: 'center', behavior: 'smooth' })
    setTimeout(() => mark.remove(), 2500)
  }

  async show(data: Uint8Array) {
    this.last = data
    const gen = ++this.gen
    const task = openPdf(data)
    let doc: pdfjs.PDFDocumentProxy
    try { doc = await task.promise } catch (e) { void task.destroy(); throw e }
    if (gen !== this.gen) { void task.destroy(); return }
    // every page's size, which is cheap; drawing is what costs
    const sizes: { points: number; ratio: number }[] = []
    for (let i = 1; i <= doc.numPages; i++) {
      const base = (await doc.getPage(i)).getViewport({ scale: 1 })
      sizes.push({ points: base.width, ratio: base.height / base.width })
    }
    if (gen !== this.gen) { void task.destroy(); return }
    const scrollFrac = this.el.scrollTop / Math.max(1, this.el.scrollHeight)
    const scrollAcross = this.el.scrollLeft / Math.max(1, this.el.scrollWidth)
    this.renderedWidth = this.el.clientWidth
    if (this.fitPage && sizes.length) {
      const z = (this.el.clientHeight - 2 * GAP) / (Math.max(160, this.el.clientWidth - 24) * sizes[Math.min(sizes.length - 1, Math.max(0, this.currentPage() - 1))].ratio)
      this.zoom = Math.min(1, Math.max(MIN_ZOOM, z))
      this.showZoom()
    }
    const width = this.pageWidth()
    const pages: Page[] = sizes.map(({ points, ratio }) => {
      const canvas = emptyCanvas()
      const wrap = h('div', { class: 'page blank' }, canvas) as HTMLDivElement
      return { wrap, canvas, layers: [], points, ratio, drawn: 0 }
    })
    // draw what will be on screen before showing the new document, so nothing flashes blank
    const old = { doc: this.doc, task: this.task, pages: this.pages }
    this.doc = doc; this.task = task; this.pages = pages; this.width = width
    this.links.doc = doc // (Back still returns to the same place: the scroll position is kept across recompiles)
    let y = GAP
    const tops = pages.map((p) => { const top = y; y += Math.floor(width * p.ratio) + GAP; return top })
    const top = scrollFrac * (y + GAP), height = this.el.clientHeight || 800
    this.drawing = true // scrolling meanwhile mustn't draw pages that aren't on screen yet
    try {
      for (const [i, p] of pages.entries()) {
        if (tops[i] + width * p.ratio >= top - height / 2 && tops[i] <= top + height * 1.5) await this.draw(p, doc).catch((e) => quiet('a page not drawn (cancelled by a newer draw, say): the next draw does it', e))
        if (gen !== this.gen) return
      }
    } finally { this.drawing = false }
    this.el.replaceChildren(...pages.map((p) => p.wrap))
    this.layout()
    this.el.scrollTop = scrollFrac * this.el.scrollHeight
    this.el.scrollLeft = scrollAcross * this.el.scrollWidth
    for (const p of old.pages) p.canvas.width = p.canvas.height = 0
    if (old.task) void old.task.destroy() // otherwise each document keeps a worker for the life of the tab
    this.controls.hidden = false
    this.pageTotal.textContent = `/ ${pages.length}`
    this.showPage()
    this.update()
    this.boxes.forEach((b) => b.place()) // their marks onto the new pages
    this.notes.newDocument()
  }
}
