// The audience window: the slide, as large as the screen allows, on black, and nothing else (but its
// transition and movies: stage.ts). The presenter view says what to show, and how the movies play. Keys pressed here and clicks are sent back to it, as a clicker
// sends its keys to whichever window has the focus, which during a talk is often this one.
import { $, h } from '../dom'
import { t } from '../i18n'
import { quiet } from '../quiet'
import { presentChannel, type Blank, type Message } from './channel'
import { Slides } from './render'
import { movieUrls, Stage } from './stage'

export function openAudience(project: string) {
  document.title = t('Presentation')
  const app = $('#app')
  app.className = 'present-audience'
  const canvas = h('canvas')
  const wait = h('p', { class: 'present-wait' }, t('Waiting for the presenter view…'))
  const hint = h('p', { class: 'present-hint' }, t('Press F or click for full screen.'))
  app.replaceChildren(canvas, wait, hint)
  const ch = presentChannel(project)
  const say = (m: Message) => ch.postMessage(m)
  let slides: Slides | null = null
  let page = 1, blank: Blank = null, gen = 0, forward = true

  // movies' files come from the presenter view, asked for when a page has one
  const asked = new Map<string, (data: Blob | null) => void>()
  const urls = movieUrls((file) => new Promise((done) => { asked.set(file, done); say({ t: 'file?', file }) }))
  const stage = new Stage(app, canvas, { src: urls.src, sound: () => true, onClick: (n) => say({ t: 'toggle', n }), onLink: (k) => say({ t: 'link', k }) })

  const draw = async () => {
    const my = ++gen
    app.dataset.blank = blank ?? ''
    if (!slides || blank) return
    const part = slides.side ? 'slide' : 'whole'
    if (page !== stage.page) stage.keep(forward)
    const [, x] = await Promise.all([slides.draw(canvas, page, part, innerWidth, innerHeight), slides.extras(page, part)])
    if (my !== gen) return
    stage.shown(page, x)
    app.dataset.page = String(page) // (for checks: the page on show)
    slides.warm(page + 1, part, innerWidth, innerHeight)
  }
  const redraw = () => { draw().catch((e) => { wait.hidden = false; wait.textContent = t('PDF error: {{error}}', { error: e }) }) }

  ch.onmessage = (e: MessageEvent<Message>) => {
    const m = e.data
    if (m.t === 'pdf') {
      slides?.destroy()
      stage.clear()
      stage.page = 0 // (a newer PDF: its movies placed again)
      Slides.open(m.data).then((s) => { s.side = m.side; slides = s; wait.hidden = true; redraw() },
        (err) => { wait.hidden = false; wait.textContent = t('PDF error: {{error}}', { error: err }) })
    } else if (m.t === 'show') { forward = m.page > page; page = m.page; blank = m.blank; redraw() }
    else if (m.t === 'movie') stage.follow(m.n, m.playing, m.time, m.on)
    else if (m.t === 'file') { asked.get(m.file)?.(m.data); asked.delete(m.file) }
    else if (m.t === 'hello') say({ t: 'ask' })
    else if (m.t === 'end') window.close()
  }

  const full = () => !!document.fullscreenElement
  const toggleFull = () => {
    if (full()) document.exitFullscreen().catch((e) => quiet('already left full screen', e))
    else document.documentElement.requestFullscreen().catch((e) => quiet('the browser refused full screen (no click or key first)', e))
  }
  document.addEventListener('fullscreenchange', () => { hint.hidden = full() })
  setTimeout(() => { hint.classList.add('faded') }, 6000)
  addEventListener('keydown', (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return
    if (e.key === 'f' || e.key === 'F') { e.preventDefault(); toggleFull(); return }
    e.preventDefault()
    say({ t: 'key', key: e.key })
  })
  // a click: full screen the first time, then the next slide (as in other presentation programs)
  app.addEventListener('click', () => { if (!full()) toggleFull(); else say({ t: 'key', key: 'click' }) })
  // the pointer hides when it hasn't moved for a while
  let still: ReturnType<typeof setTimeout> | undefined
  addEventListener('pointermove', () => {
    app.classList.remove('still')
    clearTimeout(still)
    still = setTimeout(() => app.classList.add('still'), 2000)
  })
  let resizing: ReturnType<typeof setTimeout> | undefined
  addEventListener('resize', () => { clearTimeout(resizing); resizing = setTimeout(redraw, 100) })
  addEventListener('pagehide', () => say({ t: 'gone' }))
  say({ t: 'ask' })
}
