// The PDF's pages drawn to fit a box, whole or one half of them (a slide, or its notes beside it), with
// the next ones drawn ahead so that changing slides shows them at once; and what comes with each page
// in a presentation (its transition, time on show and movies: pdfobjects.ts).
import { pdfjs } from '../pdfview'
import { quiet } from '../quiet'
import type { Side } from './deck'
import { PdfObjects, type Movie, type MovieLink, type Trans } from './pdfobjects'

/** What of a page: all of it, the slide half, or the notes half (when it has its notes beside it). */
export type Part = 'whole' | 'slide' | 'notes'

const KEEP = 16 // pages drawn and kept, at their sizes

/** A box as fractions of the part of a page shown: left, top, width, height. */
export type Box = [number, number, number, number]

/** What comes with a page: how it comes on, how many seconds it stays (then the next comes by itself),
 *  its movies and the links that play them, each with its box. */
export interface Extras { trans: Trans | null; seconds: number | null; movies: (Movie & { box: Box })[]; links: (MovieLink & { box: Box })[] }

export class Slides {
  /** Where the notes are on each page, if they're beside the slide. */
  side: Side | null = null
  private drawn = new Map<string, Promise<HTMLCanvasElement>>()
  private objects: Promise<PdfObjects | null> | null = null

  private constructor(private task: pdfjs.PDFDocumentLoadingTask, private doc: pdfjs.PDFDocumentProxy, private data: Uint8Array,
    readonly pages: number, readonly labels: string[] | null, readonly size: { w: number; h: number }) {}

  static async open(data: Uint8Array): Promise<Slides> {
    const task = pdfjs.getDocument({ data: data.slice(), cMapUrl: new URL('/cmaps/', location.href).href, cMapPacked: true })
    try {
      const doc = await task.promise
      const vp = (await doc.getPage(1)).getViewport({ scale: 1 })
      return new Slides(task, doc, data, doc.numPages, await doc.getPageLabels(), { w: vp.width, h: vp.height })
    } catch (e) { void task.destroy(); throw e }
  }

  /** The shape (width over height) of a part of a page. */
  ratio(part: Part): number {
    const { w, h } = this.size
    if (part === 'whole' || !this.side) return w / h
    return this.side === 'left' || this.side === 'right' ? w / 2 / h : w / (h / 2)
  }

  /** Draw a part of a page into `canvas`, as large as fits in w × h CSS pixels (centred by the page's CSS).
   *  `keep`: keep it drawn, for showing it again at once (not for the overview's many small ones). */
  async draw(canvas: HTMLCanvasElement, page: number, part: Part, w: number, h: number, keep = true): Promise<void> {
    if (page < 1 || page > this.pages || w < 2 || h < 2) return
    const fit = this.fit(part, w, h)
    const src = await (keep ? this.render(page, part, fit.w, fit.h) : this.paint(page, part, fit.w, fit.h))
    canvas.width = src.width
    canvas.height = src.height
    canvas.style.width = `${fit.w}px`
    canvas.style.height = `${fit.h}px`
    canvas.getContext('2d')!.drawImage(src, 0, 0)
  }

  /** Draw a page ahead of time, for showing it at once later. */
  warm(page: number, part: Part, w: number, h: number): void {
    if (page < 1 || page > this.pages || w < 2 || h < 2) return
    const fit = this.fit(part, w, h)
    this.render(page, part, fit.w, fit.h).catch(() => this.drawn.delete(this.key(page, part, fit.w, fit.h))) // (drawn again when it's shown)
  }

  /** What comes with a page, for the part of it shown. None if the PDF can't be read for it. */
  async extras(page: number, part: Part): Promise<Extras> {
    this.objects ??= PdfObjects.read(this.data).catch((e) => { quiet('the PDF\'s objects not read: no transitions or movies', e); return null })
    const objs = await this.objects
    const p = await this.doc.getPage(page)
    const x = objs && p.ref ? objs.page(p.ref.num) : null
    if (!x) return { trans: null, seconds: null, movies: [], links: [] }
    // the part's box, in the page's units (origin bottom left)
    let [x0, y0, x1, y1] = p.view
    if (part !== 'whole' && this.side) {
      const second = (part === 'notes') === (this.side === 'right' || this.side === 'bottom')
      if (this.side === 'left' || this.side === 'right') { const mid = (x0 + x1) / 2; if (second) x0 = mid; else x1 = mid }
      else { const mid = (y0 + y1) / 2; if (second) y1 = mid; else y0 = mid } // (the lower half is the second)
    }
    const w = x1 - x0, h = y1 - y0
    // (those on this part of the page only)
    const boxed = <T extends { rect: [number, number, number, number] }>(list: T[]) => list.flatMap((m) => {
      const [a, b, c, d] = m.rect, cx = (a + c) / 2, cy = (b + d) / 2
      return cx < x0 || cx > x1 || cy < y0 || cy > y1 ? [] : [{ ...m, box: [(a - x0) / w, (y1 - d) / h, (c - a) / w, (d - b) / h] as Box }]
    })
    return { trans: x.trans, seconds: x.seconds, movies: boxed(x.movies), links: boxed(x.links) }
  }

  destroy() { this.drawn.clear(); void this.task.destroy() } // (each document keeps a worker until then)

  private fit(part: Part, w: number, h: number) {
    const r = this.ratio(part)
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

  private async paint(page: number, part: Part, w: number, h: number): Promise<HTMLCanvasElement> {
    const p = await this.doc.getPage(page)
    const dpr = Math.min(window.devicePixelRatio || 1, 3)
    const half = part !== 'whole' && this.side
    const across = this.side === 'left' || this.side === 'right'
    // the whole page at the scale that gives this part w × h, moved so that the part is at 0, 0
    const full = p.getViewport({ scale: 1 })
    const scale = (w * dpr) / (half && across ? full.width / 2 : full.width)
    const second = half && ((part === 'notes') === (this.side === 'right' || this.side === 'bottom')) // the right (or lower) half
    const vp = p.getViewport({ scale, offsetX: second && across ? -full.width / 2 * scale : 0, offsetY: second && !across ? -full.height / 2 * scale : 0 })
    const canvas = document.createElement('canvas')
    canvas.width = Math.max(1, Math.round(w * dpr))
    canvas.height = Math.max(1, Math.round(h * dpr))
    await p.render({ canvas, viewport: vp }).promise
    return canvas
  }
}
