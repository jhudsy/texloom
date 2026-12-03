// The PDF's pages drawn to fit a box, whole or one half of them (a slide, or its notes beside it), with
// the next ones drawn ahead so that changing slides shows them at once.
import { pdfjs } from '../pdfview'
import type { Side } from './deck'

/** What of a page: all of it, the slide half, or the notes half (when it has its notes beside it). */
export type Part = 'whole' | 'slide' | 'notes'

const KEEP = 16 // pages drawn and kept, at their sizes

export class Slides {
  /** Where the notes are on each page, if they're beside the slide. */
  side: Side | null = null
  private drawn = new Map<string, Promise<HTMLCanvasElement>>()

  private constructor(private task: pdfjs.PDFDocumentLoadingTask, private doc: pdfjs.PDFDocumentProxy, readonly pages: number,
    readonly labels: string[] | null, readonly size: { w: number; h: number }) {}

  static async open(data: Uint8Array): Promise<Slides> {
    const task = pdfjs.getDocument({ data: data.slice(), cMapUrl: new URL('/cmaps/', location.href).href, cMapPacked: true })
    try {
      const doc = await task.promise
      const vp = (await doc.getPage(1)).getViewport({ scale: 1 })
      return new Slides(task, doc, doc.numPages, await doc.getPageLabels(), { w: vp.width, h: vp.height })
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
