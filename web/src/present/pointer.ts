// The pointer (L): a red dot over the slide, drawn by the page in place of the mouse's pointer (a cursor
// image isn't drawn by every browser, and full screen hides the mouse when it keeps still, as it does
// when pointing at something). In the presenter view, full screen and the audience window, where the
// presenter's dot shows too.
import { h } from '../dom'

export class Pointer {
  private dot = h('div', { class: 'present-laser', hidden: true })
  private mouse: PointerEvent | null = null // (where the mouse last was over the box, for the dot to show there at once when L is pressed)
  on = false

  /** `box`: where the dot goes (positioned, holding `slide`); `moved`: where the mouse now is on the slide
   *  while on, as fractions of it across and down (null: not on it). */
  constructor(private box: HTMLElement, private slide: HTMLElement, private moved?: (at: [number, number] | null) => void) {
    box.append(this.dot)
    box.addEventListener('pointermove', (e) => this.follow(e))
    box.addEventListener('pointerleave', () => this.follow(null))
  }

  /** On or off; on, the dot shows where the mouse is, without waiting for it to move. */
  set(on: boolean) {
    if (on === this.on) return
    this.on = on
    this.box.classList.toggle('pointing', on)
    if (on) this.follow(this.mouse)
    else this.place(null)
  }

  private follow(e: PointerEvent | null) {
    this.mouse = e
    if (!this.on) return
    const at = e && this.at(e)
    this.place(at)
    this.moved?.(at)
  }

  /** Show the dot at `at` on the slide (fractions of it), or hide it. */
  place(at: [number, number] | null) {
    this.dot.hidden = !at
    if (at) Object.assign(this.dot.style, { left: `${this.slide.offsetLeft + at[0] * this.slide.offsetWidth}px`, top: `${this.slide.offsetTop + at[1] * this.slide.offsetHeight}px` })
  }

  private at(e: PointerEvent): [number, number] | null {
    const r = this.slide.getBoundingClientRect()
    const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height
    return x >= 0 && x <= 1 && y >= 0 && y <= 1 ? [x, y] : null
  }
}
