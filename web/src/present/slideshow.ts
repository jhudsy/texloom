// Going through a talk's slides, for the presenter view and full screen alike: which slide is on show,
// whether the screen is blanked, whether the last move was forward (for transitions), what the keys do,
// and a slide that moves on by itself (Beamer's \transduration), which can be held.
import type { Blank } from './channel'
import type { SlideAction } from './keys'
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

  /** `render`: show the slide (called after every change); `counted`: the countdown started, was held or went on. */
  constructor(public talk: Talk, private render: () => void, private counted: () => void = () => undefined) {}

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
    else this.counted()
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
    this.counted()
  }

  stop() { clearTimeout(this.timer); this.autoFor = -1 }

  private count(ms: number) {
    clearTimeout(this.timer)
    this.end = Date.now() + ms
    this.timer = setTimeout(() => {
      if (this.i !== this.autoFor) return
      if (this.blank) { this.holdOrGo(); return } // (not while the screen is blank: held, to go on from)
      this.autoFor = -1
      this.go(this.i + 1)
    }, ms)
    this.counted()
  }
}
