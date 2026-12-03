// A page on show in a presentation, with what comes with it: the transition it comes on with (going
// forward only: going back is usually to look again, quickly), and its movies, played over it where
// the PDF has them (until a movie plays, its poster, drawn in the page, shows through). For the
// audience window and full screen; the presenter's current slide has the movies only.
import { quiet } from '../quiet'
import type { Trans } from './pdfobjects'
import type { Extras } from './render'

/** Where movies' files come from: the project's file a movie names (relative to the PDF), or null. */
export type MovieFile = (file: string) => Promise<Blob | null>

/** Addresses to play movie files from, made once each; revoke() lets them go. */
export function movieUrls(get: MovieFile) {
  const made = new Map<string, Promise<string | null>>()
  return {
    src(file: string): Promise<string | null> {
      let u = made.get(file)
      if (!u) made.set(file, u = get(file).then((b) => b && URL.createObjectURL(b)))
      return u
    },
    revoke() {
      for (const u of made.values()) u.then((x) => x && URL.revokeObjectURL(x), () => undefined)
      made.clear()
    },
  }
}

const VIDEO: Record<string, string> = { mp4: 'video/mp4', m4v: 'video/mp4', mov: 'video/quicktime', webm: 'video/webm', ogv: 'video/ogg', ogg: 'video/ogg', mkv: 'video/x-matroska', avi: 'video/x-msvideo', mpg: 'video/mpeg', mpeg: 'video/mpeg' }

/** A movie's file from the project: `name` relative to the PDF's document (`doc`), as LaTeX finds it. */
export async function projectMovie(name: string, doc: string | null, bytes: (path: string) => Promise<Uint8Array | null>): Promise<Blob | null> {
  const dir = doc?.includes('/') ? doc.slice(0, doc.lastIndexOf('/') + 1) : ''
  const parts: string[] = []
  for (const p of (dir + name.replace(/^file:/, '')).split('/')) { if (p === '..') parts.pop(); else if (p && p !== '.') parts.push(p) }
  const path = parts.join('/')
  const data = (await bytes(path)) ?? (dir ? await bytes(name) : null)
  return data && new Blob([data as BlobPart], { type: VIDEO[path.split('.').pop()!.toLowerCase()] ?? '' })
}

export interface StageOptions {
  /** A movie's file (as the PDF names it) as an address to play it from, or null if the project hasn't it. */
  src(file: string): Promise<string | null>
  /** Whether movies play with their sound. */
  sound(): boolean
  /** A movie clicked (n: which of the page's); without this, it plays or pauses. */
  onClick?(n: number): void
  /** A movie started, paused or moved to another time (for the audience window to do the same). */
  onChange?(n: number, video: HTMLVideoElement): void
}

export class Stage {
  /** The page on show (as last given to shown()). */
  page = 0
  private videos: HTMLVideoElement[] = []
  private boxes: [number, number, number, number][] = []
  private running: Animation[] = []
  private before: HTMLCanvasElement | null = null
  private gen = 0

  /** `canvas`: where the page is drawn, inside `box` (positioned: the movies go over the canvas, in it). */
  constructor(private box: HTMLElement, private canvas: HTMLCanvasElement, private o: StageOptions) {}

  /** Before drawing another page: what's on show kept, to go from in its transition. */
  keep(forward: boolean): void {
    this.finish()
    const c = this.canvas
    if (!forward || !c.width || !c.height) return
    const copy = document.createElement('canvas')
    copy.width = c.width
    copy.height = c.height
    copy.getContext('2d')!.drawImage(c, 0, 0)
    copy.className = 'present-before'
    Object.assign(copy.style, { left: `${c.offsetLeft}px`, top: `${c.offsetTop}px`, width: c.style.width, height: c.style.height })
    this.before = copy
  }

  /** `page` drawn: it comes on with its transition (if what was on show was kept), and its movies go
   *  over it once it has. The same page again (drawn at another size): its movies move with it. */
  shown(page: number, x: Extras): void {
    if (page === this.page) { this.before = null; this.layout(); return }
    this.page = page
    const my = ++this.gen
    this.clear()
    const old = this.before
    this.before = null
    if (old && x.trans) {
      this.box.append(old)
      this.running = transition(this.canvas, old, x.trans)
      Promise.all(this.running.map((a) => a.finished)).catch((e) => quiet('a transition cut short', e)).then(() => {
        old.remove()
        if (my === this.gen) this.place(x.movies)
      }, (e) => quiet('the movies not placed after a transition', e))
    } else this.place(x.movies)
  }

  /** A movie played or paused, and at this time if it's far from it (as the presenter view says). */
  follow(n: number, playing: boolean, time: number): void {
    const v = this.videos[n]
    if (!v) return
    if (Math.abs(v.currentTime - time) > 0.5) v.currentTime = time
    if (playing && v.paused) play(v)
    else if (!playing && !v.paused) v.pause()
  }

  /** Play or pause a movie. */
  toggle(n: number): void {
    const v = this.videos[n]
    if (v) { if (v.paused) play(v); else v.pause() }
  }

  /** Each movie's sound on or off. */
  sound(on: boolean): void { for (const v of this.videos) v.muted = !on }

  /** The movies, for the presenter view to send the audience window how they are. */
  get movies(): readonly HTMLVideoElement[] { return this.videos }

  /** The transition ended now, and the movies gone. */
  clear(): void {
    this.finish()
    for (const v of this.videos) { v.pause(); v.removeAttribute('src'); v.load(); v.remove() }
    this.videos = []
    this.boxes = []
  }

  private finish() {
    for (const a of this.running) a.finish()
    this.running = []
    for (const c of this.box.querySelectorAll(':scope > .present-before')) c.remove()
  }

  private place(movies: Extras['movies']) {
    this.boxes = movies.map((m) => m.box)
    this.videos = movies.map((m, n) => {
      const v = document.createElement('video')
      v.className = 'present-movie'
      v.loop = m.loop || m.palindrome // (a palindrome, played back and forth, is played round instead)
      v.controls = m.controls
      v.playsInline = true
      v.preload = 'auto'
      v.muted = !this.o.sound()
      // shown once it plays: until then the page's poster shows (the video, unseen, takes the click)
      v.addEventListener('playing', () => v.classList.add('on'))
      v.addEventListener('click', (e) => { e.stopPropagation(); if (this.o.onClick) this.o.onClick(n); else this.toggle(n) })
      for (const ev of ['play', 'pause', 'seeked']) v.addEventListener(ev, () => this.o.onChange?.(n, v))
      this.box.append(v)
      this.o.src(m.file).then((url) => {
        if (!url || !v.isConnected) return
        v.src = url
        if (m.autostart) play(v)
      }, (e) => quiet(`the movie ${m.file} not loaded`, e))
      return v
    })
    this.layout()
  }

  private layout() {
    const c = this.canvas, w = parseFloat(c.style.width) || 0, h = parseFloat(c.style.height) || 0
    this.videos.forEach((v, n) => {
      const [l, t, bw, bh] = this.boxes[n]
      Object.assign(v.style, { left: `${c.offsetLeft + l * w}px`, top: `${c.offsetTop + t * h}px`, width: `${bw * w}px`, height: `${bh * h}px` })
    })
  }
}

/** Play, without its sound if the browser won't have it (no click or key in this window yet). */
function play(v: HTMLVideoElement) {
  v.play().catch((e) => {
    if (v.muted || !v.isConnected) return quiet('a movie not played', e)
    v.muted = true
    v.play().catch((e2) => quiet('a movie not played, even without its sound', e2))
  })
}

/** Animate `canvas` (the new page) coming on over `old` (a copy of what was on show, over it), as `tr` says. */
export function transition(canvas: HTMLCanvasElement, old: HTMLCanvasElement, tr: Trans): Animation[] {
  const o: KeyframeAnimationOptions = { duration: tr.duration * 1000, easing: 'ease-in-out' }
  const linear = { ...o, easing: 'linear' }
  const dir = ((Math.round(tr.direction / 90) % 4) + 4) % 4 // 0 left to right, 1 bottom to top, 2 right to left, 3 top to bottom
  const [dx, dy] = [[1, 0], [0, -1], [-1, 0], [0, 1]][dir]
  const at = (x: number, y: number) => `translate(${x * 100}%, ${y * 100}%)`
  const under = () => { old.style.zIndex = '-1' } // (the new page over the old)
  switch (tr.style) {
    case 'Dissolve': case 'Fade': case 'Glitter':
      return [old.animate({ opacity: [1, 0] }, linear)]
    case 'Wipe':
      return [old.animate({ clipPath: ['inset(0 0 0 0)', `inset(${['0 0 0 100%', '0 0 100% 0', '0 100% 0 0', '100% 0 0 0'][dir]})`] }, linear)]
    case 'Split': {
      const band = tr.dimension === 'H' ? 'inset(50% 0 50% 0)' : 'inset(0 50% 0 50%)'
      if (tr.motion === 'O') { under(); return [canvas.animate({ clipPath: [band, 'inset(0 0 0 0)'] }, linear)] }
      return [old.animate({ clipPath: ['inset(0 0 0 0)', band] }, linear)]
    }
    case 'Box':
      if (tr.motion === 'O') { under(); return [canvas.animate({ clipPath: ['inset(50% 50% 50% 50%)', 'inset(0 0 0 0)'] }, linear)] }
      return [old.animate({ clipPath: ['inset(0 0 0 0)', 'inset(50% 50% 50% 50%)'] }, linear)]
    case 'Blinds':
      return [old.animate({ clipPath: [blinds(tr.dimension, 0), blinds(tr.dimension, 1)] }, linear)]
    case 'Push':
      return [old.animate({ transform: [at(0, 0), at(dx, dy)] }, o), canvas.animate({ transform: [at(-dx, -dy), at(0, 0)] }, o)]
    case 'Cover': case 'Fly':
      under()
      return [canvas.animate({ transform: [at(-dx, -dy), at(0, 0)] }, o)]
    case 'Uncover':
      return [old.animate({ transform: [at(0, 0), at(dx, dy)] }, o)]
  }
}

/** The old page's part of six blinds (strips across, H, or up and down, V), each closing as p goes from 0 to 1. */
function blinds(dim: 'H' | 'V', p: number): string {
  const n = 6, pts: string[] = []
  for (let k = 0; k < n; k++) {
    const a = ((k + p) * 100) / n, b = ((k + 1) * 100) / n
    pts.push(...(dim === 'H' ? [`0% ${a}%`, `100% ${a}%`, `100% ${b}%`, `0% ${b}%`] : [`${a}% 0%`, `${a}% 100%`, `${b}% 100%`, `${b}% 0%`]))
  }
  return `polygon(${pts.join(', ')})`
}
