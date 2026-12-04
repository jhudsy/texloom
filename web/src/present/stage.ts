// A page on show in a presentation, with what comes with it: the transition it comes on with (going
// forward only: going back is usually to look again, quickly), its movies, played over it where the
// PDF has them (until a movie plays, its poster, drawn in the page, shows through), and the links that
// play, pause, resume or stop them (\hyperlinkmovie), made clickable where the page shows them, as are
// its other links (to another slide, or a web page). For the audience window and full screen; the
// presenter's current slide has the movies and links only.
import { quiet } from '../quiet'
import type { Trans } from './pdfobjects'
import type { Box, Extras, Jump, Slides } from './render'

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
  /** A movie clicked (n: which of the page's); without this, it plays or pauses. */
  onClick?(n: number): void
  /** A link to a movie clicked (k: which of the page's); without this, it does what it says. */
  onLink?(k: number): void
  /** A movie started, paused, moved to another time or stopped (for the audience window to do the same). */
  onChange?(n: number, video: HTMLVideoElement): void
  /** A link to another slide or to a web page clicked. */
  onJump(j: Jump): void
}

/** A movie placed: its video, where it goes, how it plays, and where it stops (seconds; null: at its end). */
interface Placed { v: HTMLVideoElement; m: Extras['movies'][number]; until: number | null }

export class Stage {
  private page = 0 // the page on show (0: none yet)
  private drawing = 0 // (the newest show())
  private muted = false
  private placed: Placed[] = []
  private links: { el: HTMLElement; link: Extras['links'][number] }[] = []
  private jumps: { el: HTMLElement; jump: Extras['jumps'][number] }[] = []
  private running: Animation[] = []
  private before: HTMLCanvasElement | null = null
  private gen = 0

  /** `canvas`: where the page is drawn, inside `box` (positioned: the movies go over the canvas, in it). */
  constructor(private box: HTMLElement, private canvas: HTMLCanvasElement, private o: StageOptions) {}

  /** Show a page of `slides`, as large as fits in w × h, with what comes with it: from what's on show
   *  with its transition, if `transition` (going forward, in a view the audience sees). What comes with
   *  it, and whether it's another page than the one on show; null if another show() came meanwhile. */
  async show(slides: Slides, page: number, w: number, h: number, transition: boolean): Promise<{ x: Extras; fresh: boolean } | null> {
    const my = ++this.drawing
    const x = await slides.extras(page, slides.part)
    if (my !== this.drawing) return null
    const fresh = page !== this.page
    if (fresh) this.keep(transition && !!x.trans)
    await slides.draw(this.canvas, page, slides.part, w, h)
    if (my !== this.drawing) return null
    this.shown(page, x)
    this.box.dataset.page = String(page) // (for checks: the page on show)
    return { x, fresh }
  }

  /** Nothing on show: the next show() places its movies anew (a newer PDF), and the movies and links gone. */
  reset(): void { this.clear(); this.page = 0 }

  /** Before drawing another page: the transition running ended, and what's on show kept to go from in the next, if `kept`. */
  private keep(kept: boolean): void {
    this.finish()
    const c = this.canvas
    if (!kept || !c.width || !c.height) return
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
  private shown(page: number, x: Extras): void {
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
        if (my === this.gen) this.place(x)
      }, (e) => quiet('the movies not placed after a transition', e))
    } else this.place(x)
  }

  /** A movie played or paused, at this time if it's far from it, and shown or not (stopped, its poster
   *  shows), as the presenter view says. */
  follow(n: number, playing: boolean, time: number, on: boolean): void {
    const v = this.placed[n]?.v
    if (!v) return
    if (Math.abs(v.currentTime - time) > (playing ? 0.5 : 0.05)) seek(v, time) // (playing, near enough; paused, the same frame)
    if (playing && v.paused) play(v)
    else if (!playing && !v.paused) v.pause()
    if (!playing) v.classList.toggle('on', on)
  }

  /** Play or pause a movie (played again from its start once it has ended). */
  toggle(n: number): void {
    const p = this.placed[n]
    if (!p) return
    if (!p.v.paused) { p.v.pause(); return }
    if (p.v.ended || (p.until != null && p.v.currentTime >= p.until - 0.05)) this.from(p, p.m.start, p.m.duration)
    else play(p.v)
  }

  /** Do what a link to a movie says: play it (from the start, or the time the link gives, for as long as
   *  it gives), pause it, go on with it, or stop it (back to its start, its poster showing). */
  act(k: number): void {
    const link = this.links[k]?.link
    const p = link && this.placed.find((q) => q.m.label === link.label)
    if (!p) return
    const { v, m } = p
    if (link.op === 'Play') this.from(p, link.start ?? m.start, link.duration ?? (link.start == null ? m.duration : null))
    else if (link.op === 'Pause') v.pause()
    else if (link.op === 'Resume') { if (v.paused) play(v) }
    else { // Stop
      v.classList.remove('on')
      v.pause()
      seek(v, m.start)
      p.until = m.duration == null ? null : m.start + m.duration
    }
  }

  /** Each movie's sound on or off. */
  sound(on: boolean): void { this.muted = !on; for (const { v } of this.placed) v.muted = !on }

  /** The transition ended now, and the movies and links gone. */
  clear(): void {
    this.finish()
    for (const { v } of this.placed) { v.pause(); v.removeAttribute('src'); v.load(); v.remove() }
    for (const { el } of [...this.links, ...this.jumps]) el.remove()
    this.placed = []
    this.links = []
    this.jumps = []
  }

  /** Play a movie from `start`, for `duration` seconds (null: to its end). */
  private from(p: Placed, start: number, duration: number | null) {
    p.until = duration == null ? null : start + duration
    seek(p.v, start)
    play(p.v)
  }

  private finish() {
    for (const a of this.running) a.finish()
    this.running = []
    for (const c of this.box.querySelectorAll(':scope > .present-before')) c.remove()
  }

  private place(x: Extras) {
    this.placed = x.movies.map((m, n) => {
      const v = document.createElement('video')
      v.className = 'present-movie'
      v.loop = m.loop || m.palindrome // (a palindrome, played back and forth, is played round instead)
      v.controls = m.controls
      v.playsInline = true
      v.preload = 'auto'
      v.muted = this.muted
      // shown once it plays: until then the page's poster shows (the video, unseen, takes the click)
      v.addEventListener('playing', () => v.classList.add('on'))
      v.addEventListener('click', (e) => { e.stopPropagation(); if (this.o.onClick) this.o.onClick(n); else this.toggle(n) })
      for (const ev of ['play', 'pause', 'seeked']) v.addEventListener(ev, () => this.o.onChange?.(n, v))
      const p: Placed = { v, m, until: m.duration == null ? null : m.start + m.duration }
      // (a part of the movie only: it stops at its end, or goes round to its start)
      v.addEventListener('timeupdate', () => {
        if (p.until == null || v.paused || v.currentTime < p.until) return
        if (v.loop) seek(v, m.start)
        else v.pause()
      })
      this.box.append(v)
      this.o.src(m.file).then((url) => {
        if (!url || !v.isConnected) return
        v.src = url
        if (m.start) seek(v, m.start)
        if (m.autostart) play(v)
      }, (e) => quiet(`the movie ${m.file} not loaded`, e))
      return p
    })
    // links to the page's movies, made clickable over the page (their text or button is drawn in it)
    this.links = x.links.filter((link) => x.movies.some((m) => m.label === link.label)).map((link, k) => {
      const el = document.createElement('div')
      el.className = 'present-movie-link'
      el.dataset.op = link.op // (for checks)
      el.addEventListener('click', (e) => { e.stopPropagation(); if (this.o.onLink) this.o.onLink(k); else this.act(k) })
      this.box.append(el)
      return { el, link }
    })
    // the page's other links: to another slide, a web page, back
    this.jumps = x.jumps.map((jump) => {
      const el = document.createElement('div')
      el.className = 'present-jump'
      el.dataset.to = 'page' in jump ? String(jump.page) : 'url' in jump ? jump.url : jump.named // (for checks)
      if ('url' in jump) el.title = jump.url
      el.addEventListener('click', (e) => { e.stopPropagation(); this.o.onJump(jump) })
      this.box.append(el)
      return { el, jump }
    })
    this.layout()
  }

  private layout() {
    const c = this.canvas, w = parseFloat(c.style.width) || 0, h = parseFloat(c.style.height) || 0
    const put = (el: HTMLElement, [l, t, bw, bh]: Box) =>
      Object.assign(el.style, { left: `${c.offsetLeft + l * w}px`, top: `${c.offsetTop + t * h}px`, width: `${bw * w}px`, height: `${bh * h}px` })
    for (const { v, m } of this.placed) put(v, m.box)
    for (const { el, link } of this.links) put(el, link.box)
    for (const { el, jump } of this.jumps) put(el, jump.box)
  }
}

/** Go to a time in a movie, once it knows its length if it doesn't yet. */
function seek(v: HTMLVideoElement, t: number) {
  if (v.readyState >= 1) v.currentTime = t
  else v.addEventListener('loadedmetadata', () => { v.currentTime = t }, { once: true })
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
function transition(canvas: HTMLCanvasElement, old: HTMLCanvasElement, tr: Trans): Animation[] {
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

/** The pointer hidden over `el` (its class "still") once it hasn't moved over `on` for a while. Returns what stops it. */
export function hidePointerWhenStill(el: HTMLElement, on: EventTarget = el): () => void {
  let still: ReturnType<typeof setTimeout> | undefined
  const moved = () => { el.classList.remove('still'); clearTimeout(still); still = setTimeout(() => el.classList.add('still'), 2000) }
  on.addEventListener('pointermove', moved)
  moved()
  return () => { clearTimeout(still); on.removeEventListener('pointermove', moved) }
}
