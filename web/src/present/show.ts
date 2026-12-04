// Full screen, for any PDF: one page at a time, as large as the screen allows, from the page on show,
// in this tab (no presenter view, no second window), with the PDF's transitions, movies and links
// (stage.ts). The same keys as presenting (L makes the mouse pointer a red dot); Esc (or leaving full
// screen any other way, as opening a web page from a link does) ends it, and so does the ✕ that shows
// when the pointer moves.
import { h } from '../dom'
import { t } from '../i18n'
import { quiet } from '../quiet'
import { plainKey, slideAction } from './keys'
import { SlideShow } from './slideshow'
import { hidePointerWhenStill, movieUrls, Stage, type MovieFile } from './stage'
import { workOut, type TalkSource } from './talk'

let showing = false

/** Show `data` full screen from page `from` of the PDF. A Beamer PDF with notes (beside each slide, or
 *  on pages of their own) shows the slides alone. Called from a click or key, since a page may only go
 *  full screen then. `file`: a movie's file. */
export function showFullScreen(data: Uint8Array, from: number, src: TalkSource, file: MovieFile): void {
  if (showing) return
  showing = true
  const canvas = h('canvas')
  const exit = h('button', { class: 'present-show-exit', title: t('Leave full screen (Esc)') }, '✕')
  const goto = h('div', { class: 'present-goto', hidden: true }) // (a number being typed)
  const root = h('div', { class: 'present-show', tabindex: '-1' }, canvas, exit, goto)
  document.body.append(root)
  // full screen first: the browser allows it only straight after the click or key
  root.requestFullscreen().catch((e) => quiet('the browser refused full screen: the pages fill the window instead', e))
  root.focus()

  const urls = movieUrls(file)
  const stage = new Stage(root, canvas, {
    src: urls.src,
    onJump: (j) => { if ('url' in j) window.open(j.url, '_blank', 'noopener,noreferrer'); else show?.follow(j) },
  })
  let show: SlideShow | null = null
  const draw = async (s: SlideShow) => {
    root.dataset.blank = s.blank ?? ''
    if (s.blank) return
    const { slides, seq } = s.talk, w = root.clientWidth, h = root.clientHeight
    const got = await stage.show(slides, seq[s.i], w, h, s.forward)
    if (!got) return
    if (got.fresh) s.advance(got.x.advance)
    else if (s.countdown()?.held) s.holdOrGo() // (held while the screen was blank, the only hold here: it counts on)
    if (!s.last) slides.warm(seq[s.i + 1], slides.part, w, h)
  }
  const redraw = () => { if (show) draw(show).catch((e) => quiet('a page not drawn: the next key draws it again', e)) }
  workOut(data, src).then((talk) => {
    if (!showing) { talk.slides.destroy(); return }
    show = new SlideShow(talk, redraw, () => {
      goto.hidden = !show?.typed
      goto.textContent = talk.framed ? t('Frame {{n}}: Enter to go there', { n: show!.typed }) : t('Slide {{n}}: Enter to go there', { n: show!.typed })
    })
    show.go(talk.seq.filter((p) => p <= from).length - 1) // (the page on show, or the slide before a notes page)
  }, (e) => { quiet('the PDF could not be opened for full screen', e); stop() })

  const onKey = (e: KeyboardEvent) => {
    if (!plainKey(e)) return
    e.preventDefault()
    e.stopPropagation()
    const rest = show ? show.press(e.key) : slideAction(e.key)
    if (rest === 'stop') stop()
    else if (rest === 'pointer') root.classList.toggle('pointing')
  }
  addEventListener('keydown', onKey, true)
  canvas.addEventListener('click', () => show?.act('next'))
  exit.addEventListener('click', () => stop())
  const unhide = hidePointerWhenStill(root)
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
    unhide()
    show?.stop()
    stage.clear()
    urls.revoke()
    if (document.fullscreenElement === root) document.exitFullscreen().catch((e) => quiet('already left full screen', e))
    root.remove()
    show?.talk.slides.destroy()
  }
}
