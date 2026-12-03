// Full screen, for any PDF: one page at a time, as large as the screen allows, from the page on show,
// in this tab (no presenter view, no second window). The same keys as presenting; Esc (or leaving full
// screen any other way) ends it, and so does the ✕ that shows when the pointer moves.
import { h } from '../dom'
import { t } from '../i18n'
import { quiet } from '../quiet'
import { notesSide } from './deck'
import { NEXT, PREV } from './keys'
import { Slides } from './render'

let showing = false

/** Show `data` full screen from page `from`. `sources`: the project's .tex files' text (a PDF with
 *  Beamer's notes beside each slide shows the slides alone). Called from a click or key, since a page
 *  may only go full screen then. */
export function showFullScreen(data: Uint8Array, from: number, sources: () => string[]): void {
  if (showing) return
  showing = true
  const canvas = h('canvas')
  const exit = h('button', { class: 'present-show-exit', title: t('Leave full screen (Esc)') }, '✕')
  const root = h('div', { class: 'present-show', tabindex: '-1' }, canvas, exit)
  document.body.append(root)
  // full screen first: the browser allows it only straight after the click or key
  root.requestFullscreen().catch((e) => quiet('the browser refused full screen: the pages fill the window instead', e))
  root.focus()

  let slides: Slides | null = null, page = from, blank: 'black' | 'white' | null = null, gen = 0
  const draw = async () => {
    const my = ++gen
    root.dataset.blank = blank ?? ''
    if (!slides || blank) return
    const part = slides.side ? 'slide' : 'whole'
    await slides.draw(canvas, page, part, root.clientWidth, root.clientHeight)
    if (my !== gen) return
    root.dataset.page = String(page) // (for checks: the page on show)
    slides.warm(page + 1, part, root.clientWidth, root.clientHeight)
  }
  const redraw = () => { draw().catch((e) => quiet('a page not drawn: the next key draws it again', e)) }
  const go = (p: number) => { if (slides) page = Math.min(slides.pages, Math.max(1, p)); redraw() }
  Slides.open(data).then((s) => {
    s.side = notesSide(sources(), s.size.w, s.size.h)
    slides = s
    go(from)
  }, (e) => { quiet('the PDF could not be opened for full screen', e); stop() })

  const onKey = (e: KeyboardEvent) => {
    if (e.metaKey || e.ctrlKey || e.altKey || e.key === 'Tab') return
    e.preventDefault()
    e.stopPropagation()
    const k = e.key
    if (NEXT.has(k)) go(page + 1)
    else if (PREV.has(k)) go(page - 1)
    else if (k === 'Home') go(1)
    else if (k === 'End') go(slides?.pages ?? page)
    else if (k === 'b' || k === 'B' || k === '.') { blank = blank === 'black' ? null : 'black'; redraw() }
    else if (k === 'w' || k === 'W' || k === ',') { blank = blank === 'white' ? null : 'white'; redraw() }
    else if (k === 'Escape') stop()
  }
  addEventListener('keydown', onKey, true)
  canvas.addEventListener('click', () => go(page + 1))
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
    slides?.destroy()
  }
}
