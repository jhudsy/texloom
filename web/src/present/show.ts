// Full screen, for any PDF: one page at a time, as large as the screen allows, from the page on show,
// in this tab (no presenter view, no second window). The same keys as presenting; Esc (or leaving full
// screen any other way) ends it, and so does the ✕ that shows when the pointer moves.
import { h } from '../dom'
import { t } from '../i18n'
import { quiet } from '../quiet'
import { NEXT, PREV } from './keys'
import { workOut, type Talk, type TalkSource } from './talk'

let showing = false

/** Show `data` full screen from page `from` of the PDF. A Beamer PDF with notes (beside each slide, or
 *  on pages of their own) shows the slides alone. Called from a click or key, since a page may only go
 *  full screen then. */
export function showFullScreen(data: Uint8Array, from: number, src: TalkSource): void {
  if (showing) return
  showing = true
  const canvas = h('canvas')
  const exit = h('button', { class: 'present-show-exit', title: t('Leave full screen (Esc)') }, '✕')
  const root = h('div', { class: 'present-show', tabindex: '-1' }, canvas, exit)
  document.body.append(root)
  // full screen first: the browser allows it only straight after the click or key
  root.requestFullscreen().catch((e) => quiet('the browser refused full screen: the pages fill the window instead', e))
  root.focus()

  let talk: Talk | null = null, i = 0, blank: 'black' | 'white' | null = null, gen = 0 // i: an index into talk.seq
  const draw = async () => {
    const my = ++gen
    root.dataset.blank = blank ?? ''
    if (!talk || blank) return
    const { slides, part, seq } = talk
    await slides.draw(canvas, seq[i], part, root.clientWidth, root.clientHeight)
    if (my !== gen) return
    root.dataset.page = String(seq[i]) // (for checks: the page on show)
    if (i + 1 < seq.length) slides.warm(seq[i + 1], part, root.clientWidth, root.clientHeight)
  }
  const redraw = () => { draw().catch((e) => quiet('a page not drawn: the next key draws it again', e)) }
  const go = (n: number) => { if (talk) i = Math.min(talk.seq.length - 1, Math.max(0, n)); redraw() }
  workOut(data, src).then((made) => {
    if (!showing) { made.slides.destroy(); return }
    talk = made
    go(talk.seq.filter((p) => p <= from).length - 1) // (the page on show, or the slide before a notes page)
  }, (e) => { quiet('the PDF could not be opened for full screen', e); stop() })

  const onKey = (e: KeyboardEvent) => {
    if (e.metaKey || e.ctrlKey || e.altKey || e.key === 'Tab') return
    e.preventDefault()
    e.stopPropagation()
    const k = e.key
    if (NEXT.has(k)) go(i + 1)
    else if (PREV.has(k)) go(i - 1)
    else if (k === 'Home') go(0)
    else if (k === 'End') go(Infinity)
    else if (k === 'b' || k === 'B' || k === '.') { blank = blank === 'black' ? null : 'black'; redraw() }
    else if (k === 'w' || k === 'W' || k === ',') { blank = blank === 'white' ? null : 'white'; redraw() }
    else if (k === 'Escape') stop()
  }
  addEventListener('keydown', onKey, true)
  canvas.addEventListener('click', () => go(i + 1))
  exit.addEventListener('click', () => stop())
  let still: ReturnType<typeof setTimeout> | undefined
  const moved = () => { root.classList.remove('still'); clearTimeout(still); still = setTimeout(() => root.classList.add('still'), 2000) }
  root.addEventListener('pointermove', moved)
  moved()
  // leaving full screen (Esc, which the browser keeps for itself in full screen, or its own controls) ends it
  const onFull = () => { if (!document.fullscreenElement) stop() }
  document.addEventListener('fullscreenchange', onFull)
  const sized = new ResizeObserver(() => redraw())
  sized.observe(root)

  function stop() {
    if (!showing) return
    showing = false
    removeEventListener('keydown', onKey, true)
    document.removeEventListener('fullscreenchange', onFull)
    sized.disconnect()
    clearTimeout(still)
    if (document.fullscreenElement === root) document.exitFullscreen().catch((e) => quiet('already left full screen', e))
    root.remove()
    talk?.slides.destroy()
  }
}
