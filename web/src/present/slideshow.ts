// Going through a talk's slides, for the presenter view and full screen alike: which slide is on show,
// whether the screen is blanked, whether the last move was forward (for transitions), what the keys do
// (a number typed, then Enter, goes to that frame; Beamer's “go to page” symbol asks for one), links
// followed (and back and forward), and a slide that moves
// on by itself (Beamer's \transduration), which can be held.
import { t } from '../i18n'
import type { Blank } from './channel'
import { slideAction, type SlideAction } from './keys'
import type { Jump } from './render'
import type { Talk } from './talk'

export class SlideShow {
  /** The slide on show: an index into talk.seq. */
  i = 0
  blank: Blank = null
  forward = true
  private timer: ReturnType<typeof setTimeout> | undefined
  private autoFor = -1 // the slide that moves on by itself (-1: none)
  private total = 0 // its time, in ms
  private end = 0 // when it moves on (0: held)
  private left = 0 // the time left when it was held
  /** A number being typed, to go to on Enter (a frame's, or a slide's without frames); '' when asked for and none
   *  typed yet, null when none is. */
  typed: string | null = null
  private forget: ReturnType<typeof setTimeout> | undefined
  private from: number[] = [] // the slides links (and numbers typed) went from, for going back
  private ahead: number[] = [] // and those gone back from, for going forward again

  /** `render`: show the slide (called after every change); `status`: the countdown started, was held or
   *  went on, or the number being typed changed. */
  constructor(public talk: Talk, private render: () => void, private status: () => void = () => undefined) {}

  get last(): boolean { return this.i >= this.talk.seq.length - 1 }

  go(n: number) {
    const to = Math.min(this.talk.seq.length - 1, Math.max(0, n))
    this.forward = to > this.i
    this.i = to
    this.render()
  }

  /** Blank the screen black or white, or show the slide again. */
  setBlank(b: Exclude<Blank, null>) {
    this.blank = this.blank === b ? null : b
    this.render()
  }

  /** A key pressed: what it does to the slides, done; or what it does if that isn't for here (the
   *  overview, the pointer, stopping), or null. Digits are a number to go to, on Enter. */
  press(key: string): SlideAction | null {
    if (/^[0-9]$/.test(key)) { this.type(((this.typed ?? '') + key).slice(-4)); return null }
    if (this.typed != null) {
      const n = Number(this.typed), none = !this.typed
      if (key === 'Backspace') { this.type(this.typed.slice(0, -1)); return null }
      this.type(null)
      if (key === 'Escape' || (key === 'Enter' && none)) return null
      if (key === 'Enter') {
        const { framed, place } = this.talk, k = framed ? place.findIndex((p) => p.frame >= n) : n - 1
        this.jumpTo(k < 0 ? Infinity : k)
        return null
      }
    }
    const a = slideAction(key)
    return this.act(a) ? null : a
  }

  /** Follow a link (but to a web page): to the slide that shows its page (a notes page: its slide), or as a named action says. */
  follow(j: Exclude<Jump, { url: string }>) {
    if ('page' in j) {
      let k = 0
      this.talk.seq.forEach((p, n) => { if (p <= j.page) k = n })
      this.jumpTo(k)
    } else if (j.named === 'GoBack' || j.named === 'GoForward') {
      const [off, on] = j.named === 'GoBack' ? [this.from, this.ahead] : [this.ahead, this.from]
      const to = off.pop()
      if (to == null) return
      on.push(this.i)
      this.go(to)
    } else if (j.named === 'GoToPage') this.type('')
    else this.act(({ NextPage: 'next', PrevPage: 'prev', FirstPage: 'first', LastPage: 'last' } as const)[j.named])
  }

  /** Do what a key says, if it's one for going through the slides; false if it isn't. */
  act(a: SlideAction | null): boolean {
    if (a === 'next') this.go(this.i + 1)
    else if (a === 'prev') this.go(this.i - 1)
    else if (a === 'first') this.go(0)
    else if (a === 'last') this.go(Infinity)
    else if (a === 'black' || a === 'white') this.setBlank(a)
    else return false
    return true
  }

  /** The slide on show was drawn anew: it moves on by itself after `ms`, if given (not the last). */
  advance(ms: number | null) {
    clearTimeout(this.timer)
    this.autoFor = ms && !this.last ? this.i : -1
    this.total = ms ?? 0
    if (this.autoFor >= 0) this.count(this.total)
    else this.status()
  }

  /** The slide on show's countdown: ms left and in all, and whether it's held. Null if it doesn't move on by itself. */
  countdown(): { left: number; total: number; held: boolean } | null {
    if (this.autoFor !== this.i) return null
    return { left: this.end ? Math.max(0, this.end - Date.now()) : this.left, total: this.total, held: !this.end }
  }

  /** Hold the slide that moves on by itself, or let it count on from where it was. */
  holdOrGo() {
    if (this.autoFor !== this.i) return
    if (!this.end) { this.count(this.left || this.total); return }
    clearTimeout(this.timer)
    this.left = Math.max(0, this.end - Date.now())
    this.end = 0
    this.status()
  }

  stop() { clearTimeout(this.timer); clearTimeout(this.forget); this.autoFor = -1 }

  /** Go to a slide, remembered to go back from (GoBack). */
  private jumpTo(k: number) {
    this.from.push(this.i)
    if (this.from.length > 50) this.from.shift()
    this.ahead = []
    this.go(k)
  }

  /** What to show of the number being typed, or null. */
  get typing(): string | null {
    const n = this.typed, framed = this.talk.framed
    return n == null ? null : n ? (framed ? t('Frame {{n}}: Enter to go there', { n }) : t('Slide {{n}}: Enter to go there', { n }))
      : framed ? t('Go to frame: type its number, then Enter') : t('Go to slide: type its number, then Enter')
  }

  /** The number being typed now, or none (forgotten after a few seconds without a key). */
  private type(s: string | null) {
    clearTimeout(this.forget)
    this.typed = s
    if (s != null) this.forget = setTimeout(() => this.type(null), 6000)
    this.status()
  }

  private count(ms: number) {
    clearTimeout(this.timer)
    this.end = Date.now() + ms
    this.timer = setTimeout(() => {
      if (this.i !== this.autoFor) return
      if (this.blank) { this.holdOrGo(); return } // (not while the screen is blank: held, to go on from)
      this.autoFor = -1
      this.go(this.i + 1)
    }, ms)
    this.status()
  }
}
