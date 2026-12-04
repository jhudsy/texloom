// The presenter view, over the whole of the editor's tab while presenting: the current slide, the next
// one, the notes, how long the talk has run (and, given its length, how long is left) and the time of
// day, and an overview of the frames to jump to. It is in charge: the audience window (audience.ts),
// on the projector, shows what it says, and, with the pointer on, a red dot where the mouse points on
// the current slide.
//
// Notes come from the PDF when it has them (beside each slide, Beamer's `show notes on second screen`,
// or on a page after it, `show notes`), and otherwise from the source: each frame's \note commands as
// they are now (edits show without compiling again), found through SyncTeX, with their maths rendered.
import { debounce, h } from '../dom'
import { locale, t } from '../i18n'
import { loadKatex, mathSpans, projectMacros, render as renderMath } from '../mathpreview'
import { quiet } from '../quiet'
import { getString, setString } from '../store'
import { audienceAddress, presentChannel, type Message } from './channel'
import { plainKey, slideAction } from './keys'
import { SlideShow } from './slideshow'
import { movieUrls, Stage, type MovieFile } from './stage'
import type { Note } from './deck'
import { workOut, type Talk, type TalkSource } from './talk'

/** What presenting needs from the project. */
export interface PresentHost extends TalkSource {
  project: string
  /** The PDF on show. */
  pdf(): Uint8Array | null
}

const NOTES_SIZE = 'texloom.presentNotesSize'
const lengthKey = (project: string) => `texloom.presentLength.${project}`

/** The presentation on now, told of each new PDF (see presentPdfChanged). */
let active: { newPdf(): void } | null = null
let starting = false

/** A new PDF has come (a compile): the presenter view, if one is open, offers it. */
export function presentPdfChanged() { active?.newPdf() }

/** Present the PDF on show: the presenter view here, and the audience window (opened at once when
 *  this computer has a second screen; otherwise from the view's button). */
export async function startPresenting(host: PresentHost, file: MovieFile): Promise<void> {
  let data = host.pdf()
  if (active || starting || !data) return
  starting = true
  let talk: Talk
  try { talk = await workOut(data, host) } finally { starting = false }

  let started = Date.now(), paused: number | null = null
  let length = Number(getString(lengthKey(host.project))) || 0 // minutes; 0: none set

  // ---- the view ----
  const timer = h('button', { class: 'present-timer', title: t('Pause or go on with the timer') })
  const reset = h('button', { class: 'small', title: t('Start the timer again from 0:00') }, t('Reset'))
  const left = h('span', { class: 'present-left' })
  const lengthBox = h('input', { type: 'number', min: '0', max: '600', step: '1', class: 'present-length', value: length ? String(length) : '',
    placeholder: '—', title: t('The talk’s length in minutes: the time left shows beside the timer'), 'aria-label': t('The talk’s length in minutes: the time left shows beside the timer') }) as HTMLInputElement
  const clock = h('span', { class: 'present-clock' })
  const where = h('span', { class: 'present-where' })
  const overviewBtn = h('button', { class: 'small', title: t('All the frames, to go to one (O)') }, t('Overview'))
  const blackBtn = h('button', { class: 'small', title: t('Black out the audience’s screen, and back (B)') }, t('Black'))
  const pointerBtn = h('button', { class: 'small', title: t('Show the audience where you point on the current slide, as a red dot (L)') }, t('Pointer'))
  const audienceBtn = h('button', { class: 'small', title: t('The slides for the audience, in a window of their own: move it to the projector and press F there for full screen') }, t('Audience window'))
  const endBtn = h('button', { class: 'present-exit', title: t('Stop presenting (Esc)') }, `✕ ${t('Exit')}`)
  const status = h('div', { class: 'present-status', role: 'status' })
  const newer = h('div', { class: 'present-newer', hidden: true }, t('A newer PDF has been compiled.'), ' ', h('button', { class: 'small', onclick: () => useNewer() }, t('Show it')))
  const current = h('canvas'), nextCanvas = h('canvas'), notesCanvas = h('canvas')
  const blankLabel = h('div', { class: 'present-blanked', hidden: true })
  // a slide that moves on by itself (Beamer's \transduration): how long until it does, and a click holds it
  const autoText = h('span'), autoBar = h('span', { class: 'present-auto-bar' })
  const countdown = h('button', { class: 'present-auto', hidden: true,
    title: t('This slide moves on by itself (\\transduration): click to hold it here, and again to go on counting') }, autoText, autoBar)
  const goto = h('div', { class: 'present-goto', hidden: true }) // (a number being typed)
  const curBox = h('div', { class: 'present-current' }, current, blankLabel, countdown, goto)
  const nextLabel = h('div', { class: 'present-label' })
  const nextBox = h('div', { class: 'present-slot present-next' }, nextCanvas)
  const notesBox = h('div', { class: 'present-notes' })
  const notesArea = h('div', { class: 'present-slot present-notes-area' }, notesCanvas, notesBox)
  let size = Number(getString(NOTES_SIZE)) || 20
  const setSize = (d: number) => { size = Math.min(48, Math.max(12, size + d)); notesBox.style.fontSize = `${size}px`; setString(NOTES_SIZE, String(size)) }
  setSize(0)
  const sizes = h('span', { class: 'present-sizes' },
    h('button', { class: 'small', title: t('Smaller notes'), onclick: () => setSize(-2) }, 'A−'),
    h('button', { class: 'small', title: t('Larger notes'), onclick: () => setSize(2) }, 'A+'))
  const grid = h('div', { class: 'present-grid' })
  const overview = h('div', { class: 'present-overview', hidden: true }, grid)
  const root = h('div', { class: 'present', role: 'dialog', 'aria-label': t('Presenter view') },
    h('div', { class: 'present-bar' }, timer, reset, left, h('label', { class: 'present-length-label' }, lengthBox, t('min')), clock, where,
      h('span', { class: 'spacer' }), overviewBtn, blackBtn, pointerBtn, audienceBtn, endBtn),
    status, newer,
    h('div', { class: 'present-main' }, curBox,
      h('div', { class: 'present-side' }, nextLabel, nextBox, h('div', { class: 'present-label' }, t('Notes'), sizes), notesArea)),
    overview)
  // the current slide's movies: played here too, without their sound while the audience window plays them
  const urls = movieUrls(file)
  const stage = new Stage(curBox, current, {
    src: urls.src,
    onChange: (n, v) => say({ t: 'movie', n, playing: !v.paused, time: v.currentTime, on: v.classList.contains('on') }),
    onJump: (j) => { if ('url' in j) window.open(j.url, '_blank', 'noopener,noreferrer'); else show.follow(j) },
  })
  const before = document.activeElement as HTMLElement | null
  before?.blur?.() // (keys go to the presentation, not to the editor underneath)
  document.body.append(root)

  // ---- the audience window ----
  const ch = presentChannel(host.project)
  const say = (m: Message) => ch.postMessage(m)
  let connected = false
  const showConnected = () => {
    audienceBtn.classList.toggle('on', connected)
    stage.sound(!connected)
    status.textContent = connected ? '' : t('No audience window: open it with “Audience window”, move it to the projector and press F there for full screen.')
  }
  const openAudience = () => {
    const win = window.open(audienceAddress(host.project), `texloom-present-${host.project}`, 'popup=yes,width=960,height=600')
    if (!win) { status.textContent = t('Your browser blocked the new window: allow pop-ups for this site and try again.'); return }
    win.focus()
    // Chrome and Edge can say where the other screen is (once allowed): the window goes there, the size of it
    const w = window as Window & { getScreenDetails?: () => Promise<{ currentScreen: unknown; screens: { availLeft: number; availTop: number; availWidth: number; availHeight: number }[] }> }
    w.getScreenDetails?.().then((d) => {
      const other = d.screens.find((s) => s !== d.currentScreen)
      if (other) { win.moveTo(other.availLeft, other.availTop); win.resizeTo(other.availWidth, other.availHeight) }
    }).catch((e) => quiet('not allowed to see the screens: the window stays where it opened, to be moved by hand', e))
  }
  const sendPdf = () => say({ t: 'pdf', data: data!, side: talk.slides.side })
  const sendShow = () => {
    const { i, blank, forward, last, talk: { seq } } = show
    say({ t: 'show', page: seq[i], blank, forward, next: last ? null : seq[i + 1] })
  }
  ch.onmessage = (e: MessageEvent<Message>) => {
    const m = e.data
    if (m.t === 'ask') { connected = true; showConnected(); sendPdf(); sendShow() }
    else if (m.t === 'gone') { connected = false; showConnected() }
    else if (m.t === 'key') key(m.key)
    else if (m.t === 'toggle') stage.toggle(m.n)
    else if (m.t === 'link') stage.act(m.k)
    else if (m.t === 'jump') show.follow(m.j)
    else if (m.t === 'file?') file(m.file).then((d) => say({ t: 'file', file: m.file, data: d }), (e) => { quiet('a movie\'s file not read', e); say({ t: 'file', file: m.file, data: null }) })
  }
  showConnected()
  say({ t: 'hello' }) // (an audience window left open from before asks for this one)
  if ((screen as Screen & { isExtended?: boolean }).isExtended) openAudience()

  // ---- a slide that moves on by itself: its countdown, drawn while it counts ----
  let frame = 0
  const showAuto = () => {
    cancelAnimationFrame(frame)
    const c = show.countdown()
    countdown.hidden = !c
    if (!c) return
    // (in the slide's bottom right corner)
    countdown.style.right = `${curBox.clientWidth - current.offsetLeft - current.offsetWidth + 8}px`
    countdown.style.bottom = `${curBox.clientHeight - current.offsetTop - current.offsetHeight + 8}px`
    autoText.textContent = c.held ? t('Held: click to go on counting') : t('Next slide in {{n}} s', { n: Math.ceil(c.left / 1000) })
    countdown.classList.toggle('held', c.held)
    autoBar.style.width = `${100 * (1 - c.left / c.total)}%`
    if (!c.held) frame = requestAnimationFrame(showAuto)
  }
  countdown.addEventListener('click', (e) => { e.stopPropagation(); show.holdOrGo() })
  const showTyped = () => {
    goto.hidden = !show.typed
    goto.textContent = talk.framed ? t('Frame {{n}}: Enter to go there', { n: show.typed }) : t('Slide {{n}}: Enter to go there', { n: show.typed })
  }

  // ---- the pointer: where the mouse is on the current slide, as fractions of it, to the audience window ----
  let pointing = false, at: [number, number] | null = null, sending = 0
  const point = (e: PointerEvent | null) => {
    const r = current.getBoundingClientRect()
    const x = e && (e.clientX - r.left) / r.width, y = e && (e.clientY - r.top) / r.height
    at = x != null && y != null && x >= 0 && x <= 1 && y >= 0 && y <= 1 ? [x, y] : null
    if (!sending) sending = requestAnimationFrame(() => { sending = 0; say({ t: 'pointer', at: pointing ? at : null }) }) // (once a frame at most)
  }
  const setPointer = (on: boolean) => {
    pointing = on
    pointerBtn.classList.toggle('on', on)
    curBox.classList.toggle('pointing', on)
    point(null)
  }
  curBox.addEventListener('pointermove', (e) => { if (pointing) point(e) })
  curBox.addEventListener('pointerleave', () => { if (pointing) point(null) })

  // ---- showing a slide ----
  const render = async () => {
    const { i, blank, last } = show, { slides, place, seq } = talk, part = slides.part
    const s = place[i]
    where.textContent = !talk.framed ? t('Slide {{n}} of {{of}}', { n: i + 1, of: seq.length })
      : [t('Frame {{n}} of {{of}}', { n: s.frame, of: s.frames }), ...(s.steps > 1 ? [t('step {{n}} of {{of}}', { n: s.step, of: s.steps })] : [])].join(' · ')
    blankLabel.hidden = !blank
    blankLabel.textContent = blank === 'white' ? t('The audience sees a white screen (W)') : t('The audience sees a black screen (B)')
    blackBtn.classList.toggle('on', !!blank)
    showAuto()
    nextLabel.textContent = last ? t('End of the slides') : talk.framed && place[i + 1].frame === s.frame ? t('Next: the frame’s next step') : t('Next slide')
    nextCanvas.hidden = last
    root.dataset.page = String(seq[i]) // (for checks: the page on show)
    // the notes: a page of the PDF's (beside the slide, or after it), or the source's
    const notesView = talk.notesView(i)
    const pdfNotes = !!notesView
    notesCanvas.hidden = !pdfNotes
    notesBox.hidden = pdfNotes
    sizes.hidden = pdfNotes
    if (!pdfNotes) showNotes()
    const [got] = await Promise.all([
      stage.show(slides, seq[i], curBox.clientWidth, curBox.clientHeight, false), // (no transitions here: the audience sees them)
      last ? null : slides.draw(nextCanvas, seq[i + 1], part, nextBox.clientWidth, nextBox.clientHeight),
      notesView ? slides.draw(notesCanvas, notesView.page, notesView.part, notesArea.clientWidth, notesArea.clientHeight) : null,
    ])
    if (!got) return
    if (got.fresh) show.advance(got.x.advance)
    if (!last) slides.warm(seq[i + 1], part, curBox.clientWidth, curBox.clientHeight)
    if (i + 2 < seq.length) slides.warm(seq[i + 2], part, nextBox.clientWidth, nextBox.clientHeight)
  }

  // notes from the source, as it is now: drawn again when they change (looked at with the clock)
  let shownNotes: Note[] | null | undefined // (the same array while unchanged: talk.notes)
  let macros: Record<string, string> | null = null
  const showNotes = () => {
    const notes = talk.notes(show.i)
    if (notes === shownNotes) return
    shownNotes = notes
    if (!notes?.length) {
      notesBox.replaceChildren(h('p', { class: 'present-none' }, !talk.synced ? t('Notes come from the \\note commands in each frame, found through SyncTeX: compile again to have them.')
        : t('No notes for this slide. Add them in its frame with \\note{…}.')))
      return
    }
    const out: HTMLElement[] = []
    let list: HTMLElement | null = null
    for (const n of notes) {
      if (n.item) { if (!list) out.push(list = h('ul')); list.append(h('li', {}, ...withMaths(n.text))) }
      else { list = null; for (const line of n.text.split('\n')) out.push(h('p', {}, ...withMaths(line))) }
    }
    notesBox.replaceChildren(...out)
  }
  /** Text with its maths rendered (once KaTeX has loaded; as written until then, or offline before it ever has). */
  const withMaths = (text: string): (string | HTMLElement)[] => {
    const out: (string | HTMLElement)[] = []
    let at = 0
    for (const m of mathSpans(text)) {
      out.push(text.slice(at, m.from))
      const el = h('span', { class: 'present-math' }, text.slice(m.from, m.to))
      loadKatex().then((k) => renderMath(k, el, m, macros ??= projectMacros(host.texFiles().map((f) => host.text(f) ?? ''))),
        (e) => quiet('KaTeX not loaded (offline before it ever was): the maths shows as written', e))
      out.push(el)
      at = m.to
    }
    out.push(text.slice(at))
    return out
  }
  const redraw = () => { render().catch((e) => { status.textContent = t('PDF error: {{error}}', { error: e }) }) }
  const show = new SlideShow(talk, () => { sendShow(); redraw() }, () => { showAuto(); showTyped() })

  // ---- a newer PDF: offered, and shown at the same frame and step ----
  const newPdf = () => { newer.hidden = host.pdf() === data }
  const useNewer = async () => {
    const fresh = host.pdf()
    if (!fresh || fresh === data) return
    newer.hidden = true
    const was = talk.place[show.i]
    let next: Talk
    try { next = await workOut(fresh, host) } catch (e) { status.textContent = t('PDF error: {{error}}', { error: e }); return }
    talk.slides.destroy()
    show.talk = talk = next
    data = fresh
    stage.reset() // (its movies placed again, from the new PDF)
    grid.replaceChildren()
    shownNotes = undefined
    macros = null
    const same = talk.place.findIndex((p) => p.frame === was.frame && p.step === was.step)
    sendPdf()
    show.go(same >= 0 ? same : show.i)
  }

  // ---- the overview ----
  const openOverview = () => {
    overview.hidden = false
    const here = talk.place[show.i].frame
    grid.querySelectorAll<HTMLElement>('.present-thumb').forEach((b, k) => b.classList.toggle('on', k + 1 === here))
    if (grid.childElementCount) return
    // a frame's last step (all of it), going to its first
    const { place, seq, slides } = talk
    for (let f = 1; f <= place[place.length - 1].frame; f++) {
      const first = place.findIndex((s) => s.frame === f), last = first + place[first].steps - 1
      const c = h('canvas')
      grid.append(h('button', { class: `present-thumb${f === here ? ' on' : ''}`, title: t('Frame {{n}}', { n: f }), onclick: () => { overview.hidden = true; show.go(first) } }, c, h('span', {}, String(f))))
      slides.draw(c, seq[last], slides.part, 200, 150, false).catch((e) => quiet('a thumbnail not drawn: the frame can still be chosen', e))
    }
  }

  // ---- keys, buttons, the clock ----
  function key(k: string) {
    const a = slideAction(k)
    if (!overview.hidden) { if (a === 'stop' || a === 'overview') overview.hidden = true; return }
    const rest = show.press(k)
    if (rest === 'overview') openOverview()
    else if (rest === 'pointer') setPointer(!pointing)
    else if (rest === 'stop') stop()
  }
  const onKey = (e: KeyboardEvent) => {
    if (!plainKey(e)) return // (Tab still moves between the buttons)
    if (e.target === lengthBox && e.key !== 'Escape') { if (e.key === 'Enter') lengthBox.blur(); return } // (typing the length)
    if ((e.target as HTMLElement | null)?.tagName === 'BUTTON' && (e.key === 'Enter' || e.key === ' ')) return // (a button with the focus is pressed)
    e.preventDefault()
    e.stopPropagation()
    key(e.key)
  }
  addEventListener('keydown', onKey, true)
  // a button clicked lets go of the focus, so that a clicker's space or Enter moves the slides, not presses it again
  root.addEventListener('click', (e) => { if (e.detail) (e.target as HTMLElement).closest('button')?.blur() })
  curBox.addEventListener('click', () => show.act('next'))
  nextBox.addEventListener('click', () => show.act('next'))
  overviewBtn.onclick = () => (overview.hidden ? openOverview() : (overview.hidden = true))
  blackBtn.onclick = () => show.setBlank('black')
  pointerBtn.onclick = () => setPointer(!pointing)
  audienceBtn.onclick = openAudience
  endBtn.onclick = () => stop()
  lengthBox.addEventListener('input', () => {
    length = Math.max(0, Math.min(600, Number(lengthBox.value) || 0))
    setString(lengthKey(host.project), length ? String(length) : '')
    tick()
  })
  const time = (s: number) => {
    const mm = String(Math.floor(s / 60) % 60).padStart(s >= 3600 ? 2 : 1, '0'), ss = String(s % 60).padStart(2, '0')
    return s >= 3600 ? `${Math.floor(s / 3600)}:${mm}:${ss}` : `${mm}:${ss}`
  }
  const tick = () => {
    const ran = Math.floor(((paused ?? Date.now()) - started) / 1000)
    timer.textContent = time(ran)
    timer.classList.toggle('paused', paused != null)
    // the time left, amber in the last tenth (at least the last minute), red once over
    const rest = length * 60 - ran
    left.hidden = !length
    left.textContent = rest >= 0 ? t('{{time}} left', { time: time(rest) }) : t('{{time}} over', { time: time(-rest) })
    left.classList.toggle('warn', rest >= 0 && rest <= Math.max(60, length * 6))
    left.classList.toggle('over', rest < 0)
    clock.textContent = new Date().toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' })
    if (!notesBox.hidden) showNotes() // (edited meanwhile?)
  }
  timer.onclick = () => {
    if (paused == null) paused = Date.now()
    else { started += Date.now() - paused; paused = null }
    tick()
  }
  reset.onclick = () => { started = Date.now(); if (paused != null) paused = started; tick() }
  const ticking = setInterval(tick, 500)
  tick()
  const resized = debounce(redraw, 100)
  const sized = new ResizeObserver(resized)
  sized.observe(root)

  function stop() {
    say({ t: 'end' })
    ch.close()
    clearInterval(ticking)
    resized.cancel()
    show.stop()
    cancelAnimationFrame(frame)
    cancelAnimationFrame(sending)
    stage.clear()
    urls.revoke()
    sized.disconnect()
    removeEventListener('keydown', onKey, true)
    root.remove()
    talk.slides.destroy()
    active = null
    before?.focus?.()
  }
  active = { newPdf }
  newPdf()
  show.go(0)
}
