// The audience window: the slide, as large as the screen allows, on black, and nothing else (but its
// transition, movies and links: stage.ts, and the pointer: pointer.ts). The presenter view says what to
// show, how the movies play and where the pointer is.
// Keys pressed here and clicks are sent back to it, as a clicker sends its keys to whichever window
// has the focus, which during a talk is often this one.
import { $, debounce, h } from '../dom'
import { t } from '../i18n'
import { quiet } from '../quiet'
import { presentChannel, type Message } from './channel'
import { keyOf, plainKey } from './keys'
import { Pointer } from './pointer'
import { Slides } from './render'
import { hidePointerWhenStill, movieUrls, Stage } from './stage'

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
  let show: Extract<Message, { t: 'show' }> | null = null // (what the presenter view said to show)

  // movies' files come from the presenter view, asked for when a page has one
  const asked = new Map<string, (data: Blob | null) => void>()
  const urls = movieUrls((file) => new Promise((done) => { asked.set(file, done); say({ t: 'file?', file }) }))
  const stage = new Stage(app, canvas, {
    src: urls.src, onClick: (n) => say({ t: 'toggle', n }), onLink: (k) => say({ t: 'link', k }),
    // a web page opens in a window over this one (on the projector); a slide, through the presenter view
    onJump: (j) => {
      if ('url' in j) window.open(j.url, '_blank', `noopener,noreferrer,popup=yes,left=${screenX},top=${screenY},width=${outerWidth},height=${outerHeight}`)
      else say({ t: 'jump', j })
    },
  })

  // the pointer, on and off from the presenter view: the presenter's dot, and this window's mouse's (a talk given from this window)
  const pointer = new Pointer(app, canvas)

  const failed = (e: unknown) => { wait.hidden = false; wait.textContent = t('PDF error: {{error}}', { error: e }) }
  const draw = async () => {
    app.dataset.blank = show?.blank ?? ''
    if (!slides || !show || show.blank) return
    const s = slides, { page, forward, next } = show
    if (await stage.show(s, page, innerWidth, innerHeight, forward) && next) s.warm(next, s.part, innerWidth, innerHeight)
  }
  const redraw = () => { draw().catch(failed) }

  ch.onmessage = (e: MessageEvent<Message>) => {
    const m = e.data
    if (m.t === 'pdf') {
      slides?.destroy()
      stage.reset() // (a newer PDF: its movies placed again)
      Slides.open(m.data, () => m.side).then((s) => { slides = s; wait.hidden = true; redraw() }, failed)
    } else if (m.t === 'show') { show = m; redraw() }
    else if (m.t === 'movie') stage.follow(m.n, m.playing, m.time, m.on)
    else if (m.t === 'pointer') {
      const turned = m.on !== pointer.on
      pointer.set(m.on)
      if (!turned || m.at) pointer.place(m.at) // (turned on with the presenter's mouse off its slide: this window's mouse's dot kept)
    }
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
    if (!plainKey(e)) return
    e.preventDefault()
    if (e.key === 'f' || e.key === 'F') toggleFull()
    else say({ t: 'key', key: keyOf(e) })
  })
  // a click: full screen the first time, then the next slide (as in other presentation programs)
  app.addEventListener('click', () => { if (!full()) toggleFull(); else say({ t: 'key', key: 'click' }) })
  hidePointerWhenStill(app, window)
  addEventListener('resize', debounce(redraw, 100))
  addEventListener('pagehide', () => say({ t: 'gone' }))
  say({ t: 'ask' })
}
