// The PDF's pages drawn to fit a box, whole or one half of them (a slide, or its notes beside it), with
// the next ones drawn ahead so that changing slides shows them at once; and what comes with each page
// in a presentation (its transition, time on show and movies: pdfobjects.ts, and its links).
import { destination, openPdf, pdfjs, SAFE_LINK } from '../pdfview'
import { quiet } from '../quiet'
import type { Side } from './deck'
import { PdfObjects, type Movie, type MovieLink, type Trans } from './pdfobjects'

/** What of a page: all of it, the slide half, or the notes half (when it has its notes beside it). */
export type Part = 'whole' | 'slide' | 'notes'

const KEEP = 16 // pages drawn and kept, at their sizes

/** A box as fractions of the part of a page shown: left, top, width, height. */
export type Box = [number, number, number, number]

/** Where a link goes: a page of the PDF (\hyperlink, \hyperref, Beamer's navigation symbols), a web
 *  or mail address (\href, \url), or a named action (\Acrobatmenu, Beamer's back, forward and “go to page” symbols). */
export type Jump = { page: number } | { url: string } | { named: Named }
type Named = 'NextPage' | 'PrevPage' | 'FirstPage' | 'LastPage' | 'GoBack' | 'GoForward' | 'GoToPage'
const NAMED = new Set(['NextPage', 'PrevPage', 'FirstPage', 'LastPage', 'GoBack', 'GoForward', 'GoToPage'])

/** What comes with a page: how it comes on, after how long the next comes by itself (ms, its transition
 *  included; null: it doesn't), its movies and the links that play them, and its other links, each with its box. */
export interface Extras {
  trans: Trans | null; advance: number | null; movies: (Movie & { box: Box })[]; links: (MovieLink & { box: Box })[]
  jumps: (Jump & { box: Box })[]
}

export class Slides {
  private drawn = new Map<string, Promise<HTMLCanvasElement>>()
  private objects: Promise<PdfObjects | null>

  private constructor(private task: pdfjs.PDFDocumentLoadingTask, private doc: pdfjs.PDFDocumentProxy, data: Uint8Array,
    readonly pages: number, readonly labels: string[] | null, readonly size: { w: number; h: number },
    /** Where the notes are on each page, if they're beside the slide. */
    readonly side: Side | null) {
    this.objects = PdfObjects.read(data).catch((e) => { quiet('the PDF\'s objects not read: no transitions or movies', e); return null })
  }

  /** `side`: where the notes are, if beside the slides, told from the page's size. */
  static async open(data: Uint8Array, side: (size: { w: number; h: number }) => Side | null = () => null): Promise<Slides> {
    const task = openPdf(data)
    try {
      const doc = await task.promise
      const vp = (await doc.getPage(1)).getViewport({ scale: 1 })
      const size = { w: vp.width, h: vp.height }
      return new Slides(task, doc, data, doc.numPages, await doc.getPageLabels(), size, side(size))
    } catch (e) { void task.destroy(); throw e }
  }

  /** What of each page the audience sees. */
  get part(): Part { return this.side ? 'slide' : 'whole' }

  /** Draw a part of a page into `canvas`, as large as fits in w × h CSS pixels (centred by the page's CSS).
   *  `keep`: keep it drawn, for showing it again at once (not for the overview's many small ones). */
  async draw(canvas: HTMLCanvasElement, page: number, part: Part, w: number, h: number, keep = true): Promise<void> {
    if (page < 1 || page > this.pages || w < 2 || h < 2) return
    const fit = this.fit(part, w, h)
    if (keep) {
      const src = await this.render(page, part, fit.w, fit.h)
      canvas.width = src.width
      canvas.height = src.height
      canvas.getContext('2d')!.drawImage(src, 0, 0)
    } else await this.paint(page, part, fit.w, fit.h, canvas)
    canvas.style.width = `${fit.w}px`
    canvas.style.height = `${fit.h}px`
  }

  /** Draw a page ahead of time, for showing it at once later. */
  warm(page: number, part: Part, w: number, h: number): void {
    if (page < 1 || page > this.pages || w < 2 || h < 2) return
    const fit = this.fit(part, w, h)
    this.render(page, part, fit.w, fit.h).catch(() => this.drawn.delete(this.key(page, part, fit.w, fit.h))) // (drawn again when it's shown)
  }

  /** What comes with a page, for the part of it shown (no transition, time or movies if the PDF can't be read for them). */
  async extras(page: number, part: Part): Promise<Extras> {
    const [objs, p] = await Promise.all([this.objects, this.doc.getPage(page)])
    const x = (objs && p.ref ? objs.page(p.ref.num) : null) ?? { trans: null, seconds: null, movies: [], links: [] }
    // the part's box, in the page's units (origin bottom left: the lower half is the second)
    let [x0, y0, x1, y1] = p.view
    const half = this.half(part)
    if (half?.across) { const mid = (x0 + x1) / 2; if (half.second) x0 = mid; else x1 = mid }
    else if (half) { const mid = (y0 + y1) / 2; if (half.second) y1 = mid; else y0 = mid }
    const w = x1 - x0, h = y1 - y0
    // (those on this part of the page only)
    const boxed = <T extends { rect: [number, number, number, number] }>(list: T[]) => list.flatMap((m) => {
      const [a, b, c, d] = m.rect, cx = (a + c) / 2, cy = (b + d) / 2
      return cx < x0 || cx > x1 || cy < y0 || cy > y1 ? [] : [{ ...m, box: [(a - x0) / w, (y1 - d) / h, (c - a) / w, (d - b) / h] as Box }]
    })
    const advance = x.seconds ? (x.seconds + (x.trans?.duration ?? 0)) * 1000 : null
    return { trans: x.trans, advance, movies: boxed(x.movies), links: boxed(x.links), jumps: boxed(await this.jumps(p)) }
  }

  /** A page's links but those to movies (pdfobjects.ts has those), where they go. */
  private async jumps(p: pdfjs.PDFPageProxy): Promise<(Jump & { rect: [number, number, number, number] })[]> {
    let annotations: { subtype?: string; rect: [number, number, number, number]; url?: string; dest?: string | unknown[]; action?: string }[]
    try { annotations = await p.getAnnotations({ intent: 'display' }) } catch (e) { quiet('a page\'s links not read', e); return [] }
    const out = await Promise.all(annotations.map(async (a): Promise<(Jump & { rect: [number, number, number, number] }) | null> => {
      if (a.subtype !== 'Link') return null
      if (a.url) return SAFE_LINK.test(a.url) ? { url: a.url, rect: a.rect } : null
      if (a.action && NAMED.has(a.action)) return { named: a.action as Named, rect: a.rect }
      const to = a.dest ? await destination(this.doc, a.dest).catch(() => null) : null
      return to && { page: to.page, rect: a.rect }
    }))
    return out.filter((j) => j !== null)
  }

  destroy() { this.drawn.clear(); void this.task.destroy() } // (each document keeps a worker until then)

  /** Which half of a page a part is: of the left and right halves or the top and bottom ones, and
   *  whether it's the second (right, or lower). Null: the whole page. */
  private half(part: Part): { across: boolean; second: boolean } | null {
    if (part === 'whole' || !this.side) return null
    return { across: this.side === 'left' || this.side === 'right', second: (part === 'notes') === (this.side === 'right' || this.side === 'bottom') }
  }

  /** The size of a part of a page, as large as fits in w × h. */
  private fit(part: Part, w: number, h: number) {
    const half = this.half(part)
    const r = (this.size.w / this.size.h) * (!half ? 1 : half.across ? 0.5 : 2)
    return w / h > r ? { w: Math.round(h * r), h: Math.round(h) } : { w: Math.round(w), h: Math.round(w / r) }
  }

  private key = (page: number, part: Part, w: number, h: number) => `${page}|${part}|${w}x${h}`

  private render(page: number, part: Part, w: number, h: number): Promise<HTMLCanvasElement> {
    const key = this.key(page, part, w, h)
    let got = this.drawn.get(key)
    if (got) { this.drawn.delete(key); this.drawn.set(key, got); return got } // (the newest at the end)
    got = this.paint(page, part, w, h)
    this.drawn.set(key, got)
    while (this.drawn.size > KEEP) this.drawn.delete(this.drawn.keys().next().value!)
    return got
  }

  /** Paint a part of a page at w × h CSS pixels, into `canvas` or a new one. */
  private async paint(page: number, part: Part, w: number, h: number, canvas = document.createElement('canvas')): Promise<HTMLCanvasElement> {
    const p = await this.doc.getPage(page)
    const dpr = Math.min(window.devicePixelRatio || 1, 3)
    const half = this.half(part)
    // the whole page at the scale that gives this part w × h, moved so that the part is at 0, 0
    const full = p.getViewport({ scale: 1 })
    const scale = (w * dpr) / (half?.across ? full.width / 2 : full.width)
    const vp = p.getViewport({ scale, offsetX: half?.second && half.across ? -full.width / 2 * scale : 0, offsetY: half?.second && !half.across ? -full.height / 2 * scale : 0 })
    canvas.width = Math.max(1, Math.round(w * dpr))
    canvas.height = Math.max(1, Math.round(h * dpr))
    await p.render({ canvas, viewport: vp }).promise
    return canvas
  }
}
