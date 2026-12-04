// The pointer (L): a red dot over the slide, drawn by the page in place of the mouse's pointer (a cursor
// image isn't drawn by every browser, and full screen hides the mouse when it keeps still, as it does
// when pointing at something). In the presenter view, full screen and the audience window, where the
// presenter's dot shows too.
import { h } from '../dom'

export class Pointer {
  private dot = h('div', { class: 'present-laser', hidden: true })
  on = false

  /** `box`: where the dot goes (positioned, holding `slide`); `moved`: where the mouse now is on the slide
   *  while on, as fractions of it across and down (null: not on it). */
  constructor(private box: HTMLElement, private slide: HTMLElement, moved?: (at: [number, number] | null) => void) {
    box.append(this.dot)
    const follow = (e: PointerEvent | null) => {
      if (!this.on) return
      const at = e && this.at(e)
      this.place(at)
      moved?.(at)
    }
    box.addEventListener('pointermove', (e) => follow(e))
    box.addEventListener('pointerleave', () => follow(null))
  }

  set(on: boolean) {
    this.on = on
    this.box.classList.toggle('pointing', on)
    if (!on) this.place(null)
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
