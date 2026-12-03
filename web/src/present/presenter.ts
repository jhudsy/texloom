// The presenter view, over the whole of the editor's tab while presenting: the current slide, the next
// one, the notes, how long the talk has run and the time of day, and an overview of the frames to jump
// to. It is in charge: the audience window (audience.ts), on the projector, shows what it says.
//
// Notes come from the PDF when it has them beside each slide (Beamer's `show notes on second screen`),
// and otherwise from the source: each frame's \note commands, found through SyncTeX, which names a
// frame's \end{frame} line for everything in it.
import { h } from '../dom'
import { t } from '../i18n'
import { quiet } from '../quiet'
import { getString, setString } from '../store'
import type { SyncTex } from '../synctex'
import { audienceAddress, presentChannel, type Blank, type Message } from './channel'
import { notesSide, pageNotes, steps, type Note } from './deck'
import { Slides } from './render'

/** What presenting needs from the project. */
export interface PresentHost {
  project: string
  /** The PDF on show. */
  pdf(): Uint8Array | null
  synctex(): Promise<SyncTex | null>
  /** A project file's text, or null. */
  text(file: string): string | null
  /** The project's .tex files (where Beamer's notes option would be). */
  texFiles(): string[]
}

const NOTES_SIZE = 'texloom.presentNotesSize'
const NEXT = new Set(['ArrowRight', 'ArrowDown', 'PageDown', ' ', 'Enter', 'n', 'N', 'click'])
const PREV = new Set(['ArrowLeft', 'ArrowUp', 'PageUp', 'Backspace', 'p', 'P'])

let active = false // one presentation at a time

/** Present the PDF on show: the presenter view here, and the audience window (opened at once when
 *  this computer has a second screen; otherwise from the view's button). */
export async function startPresenting(host: PresentHost): Promise<void> {
  const data = host.pdf()
  if (active || !data) return
  active = true
  let slides: Slides
  try { slides = await Slides.open(data) } catch (e) { active = false; throw e }
  slides.side = notesSide(host.texFiles().map((f) => host.text(f) ?? ''), slides.size.w, slides.size.h)
  const part = slides.side ? 'slide' : 'whole'
  // (with notes beside the slides, Beamer's page labels and SyncTeX are a page out, through pgfpages)
  const place = steps(slides.side ? null : slides.labels, slides.pages)
  const st = slides.side ? null : await host.synctex().catch((e) => { quiet('no SyncTeX: no notes from the source', e); return null })
  const noteCache = new Map<number, Note[] | null>()
  const notesOf = (p: number) => {
    if (!noteCache.has(p)) noteCache.set(p, st ? pageNotes(st.linesOn(p), (f) => host.text(f)) : null)
    return noteCache.get(p)!
  }

  let page = 1, blank: Blank = null
  let started = Date.now(), paused: number | null = null

  // ---- the view ----
  const timer = h('button', { class: 'present-timer', title: t('Pause or go on with the timer') })
  const reset = h('button', { class: 'small', title: t('Start the timer again from 0:00') }, t('Reset'))
  const clock = h('span', { class: 'present-clock' })
  const where = h('span', { class: 'present-where' })
  const overviewBtn = h('button', { class: 'small', title: t('All the frames, to go to one (O)') }, t('Overview'))
  const blackBtn = h('button', { class: 'small', title: t('Black out the audience’s screen, and back (B)') }, t('Black'))
  const audienceBtn = h('button', { class: 'small', title: t('The slides for the audience, in a window of their own: move it to the projector and press F there for full screen') }, t('Audience window'))
  const endBtn = h('button', { class: 'small', title: t('Stop presenting (Esc)') }, t('End'))
  const status = h('div', { class: 'present-status', role: 'status' })
  const current = h('canvas'), nextCanvas = h('canvas'), notesCanvas = h('canvas')
  const blankLabel = h('div', { class: 'present-blanked', hidden: true })
  const curBox = h('div', { class: 'present-current' }, current, blankLabel)
  const nextLabel = h('div', { class: 'present-label' })
  const nextBox = h('div', { class: 'present-slot present-next' }, nextCanvas)
  const notesBox = h('div', { class: 'present-notes' })
  const notesArea = h('div', { class: 'present-slot present-notes-area' }, slides.side ? notesCanvas : notesBox)
  let size = Number(getString(NOTES_SIZE)) || 20
  const setSize = (d: number) => { size = Math.min(48, Math.max(12, size + d)); notesBox.style.fontSize = `${size}px`; setString(NOTES_SIZE, String(size)) }
  setSize(0)
  const smaller = h('button', { class: 'small', title: t('Smaller notes'), onclick: () => setSize(-2) }, 'A−')
  const larger = h('button', { class: 'small', title: t('Larger notes'), onclick: () => setSize(2) }, 'A+')
  const grid = h('div', { class: 'present-grid' })
  const overview = h('div', { class: 'present-overview', hidden: true }, grid)
  const root = h('div', { class: 'present', role: 'dialog', 'aria-label': t('Presenter view') },
    h('div', { class: 'present-bar' }, timer, reset, clock, where, h('span', { class: 'spacer' }), overviewBtn, blackBtn, audienceBtn, endBtn),
    status,
    h('div', { class: 'present-main' }, curBox,
      h('div', { class: 'present-side' }, nextLabel, nextBox,
        h('div', { class: 'present-label' }, t('Notes'), slides.side ? null : h('span', { class: 'present-sizes' }, smaller, larger)), notesArea)),
    overview)
  const before = document.activeElement as HTMLElement | null
  before?.blur?.() // (keys go to the presentation, not to the editor underneath)
  document.body.append(root)

  // ---- the audience window ----
  const ch = presentChannel(host.project)
  const say = (m: Message) => ch.postMessage(m)
  let connected = false
  const showConnected = () => {
    audienceBtn.classList.toggle('on', connected)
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
  ch.onmessage = (e: MessageEvent<Message>) => {
    const m = e.data
    if (m.t === 'ask') { connected = true; showConnected(); say({ t: 'pdf', data, side: slides.side }); say({ t: 'show', page, blank }) }
    else if (m.t === 'gone') { connected = false; showConnected() }
    else if (m.t === 'key') key(m.key)
  }
  showConnected()
  say({ t: 'hello' }) // (an audience window left open from before asks for this one)
  if ((screen as Screen & { isExtended?: boolean }).isExtended) openAudience()

  // ---- showing a page ----
  let gen = 0
  const render = async () => {
    const my = ++gen
    const s = place[page - 1]
    where.textContent = slides.side ? t('Slide {{n}} of {{of}}', { n: page, of: slides.pages }) // (no frames known: see `place`)
      : [t('Frame {{n}} of {{of}}', { n: s.frame, of: s.frames }), ...(s.steps > 1 ? [t('step {{n}} of {{of}}', { n: s.step, of: s.steps })] : [])].join(' · ')
    blankLabel.hidden = !blank
    blankLabel.textContent = blank === 'white' ? t('The audience sees a white screen (W)') : t('The audience sees a black screen (B)')
    blackBtn.classList.toggle('on', !!blank)
    const last = page >= slides.pages
    nextLabel.textContent = last ? t('End of the slides') : place[page].frame === s.frame ? t('Next: the frame’s next step') : t('Next slide')
    nextCanvas.hidden = last
    root.dataset.page = String(page) // (for checks: the page on show)
    showNotes()
    await Promise.all([
      slides.draw(current, page, part, curBox.clientWidth, curBox.clientHeight),
      last ? null : slides.draw(nextCanvas, page + 1, part, nextBox.clientWidth, nextBox.clientHeight),
      slides.side ? slides.draw(notesCanvas, page, 'notes', notesArea.clientWidth, notesArea.clientHeight) : null,
    ])
    if (my !== gen) return
    slides.warm(page + 1, part, curBox.clientWidth, curBox.clientHeight)
    slides.warm(page + 2, part, nextBox.clientWidth, nextBox.clientHeight)
  }
  const showNotes = () => {
    if (slides.side) return
    const notes = notesOf(page)
    if (!notes?.length) {
      notesBox.replaceChildren(h('p', { class: 'present-none' }, !st ? t('Notes come from the \\note commands in each frame, found through SyncTeX: compile again to have them.')
        : t('No notes for this slide. Add them in its frame with \\note{…}.')))
      return
    }
    const out: HTMLElement[] = []
    let list: HTMLElement | null = null
    for (const n of notes) {
      if (n.item) { if (!list) out.push(list = h('ul')); list.append(h('li', {}, n.text)) }
      else { list = null; for (const line of n.text.split('\n')) out.push(h('p', {}, line)) }
    }
    notesBox.replaceChildren(...out)
  }
  const redraw = () => { render().catch((e) => { status.textContent = t('PDF error: {{error}}', { error: e }) }) }
  const go = (p: number) => {
    page = Math.min(slides.pages, Math.max(1, p))
    say({ t: 'show', page, blank })
    redraw()
  }
  const setBlank = (b: Blank) => { blank = blank === b ? null : b; go(page) }

  // ---- the overview ----
  const openOverview = () => {
    overview.hidden = false
    const here = place[page - 1].frame
    grid.querySelectorAll<HTMLElement>('.present-thumb').forEach((b, i) => b.classList.toggle('on', i + 1 === here))
    if (grid.childElementCount) return
    // a frame's last step (all of it), going to its first
    for (let f = 1; f <= place[place.length - 1].frame; f++) {
      const first = place.findIndex((s) => s.frame === f) + 1, last = first + place[first - 1].steps - 1
      const c = h('canvas')
      grid.append(h('button', { class: `present-thumb${f === here ? ' on' : ''}`, title: t('Frame {{n}}', { n: f }), onclick: () => { overview.hidden = true; go(first) } }, c, h('span', {}, String(f))))
      slides.draw(c, last, part, 200, 150, false).catch((e) => quiet('a thumbnail not drawn: the frame can still be chosen', e))
    }
  }

  // ---- keys, buttons, the clock ----
  function key(k: string) {
    if (!overview.hidden) { if (k === 'Escape' || k === 'o' || k === 'O') overview.hidden = true; return }
    if (NEXT.has(k)) go(page + 1)
    else if (PREV.has(k)) go(page - 1)
    else if (k === 'Home') go(1)
    else if (k === 'End') go(slides.pages)
    else if (k === 'b' || k === 'B' || k === '.') setBlank('black')
    else if (k === 'w' || k === 'W' || k === ',') setBlank('white')
    else if (k === 'o' || k === 'O') openOverview()
    else if (k === 'Escape') stop()
  }
  const onKey = (e: KeyboardEvent) => {
    if (e.metaKey || e.ctrlKey || e.altKey || e.key === 'Tab') return // (Tab still moves between the buttons)
    if ((e.target as HTMLElement | null)?.tagName === 'BUTTON' && (e.key === 'Enter' || e.key === ' ')) return // (a button with the focus is pressed)
    e.preventDefault()
    e.stopPropagation()
    key(e.key)
  }
  addEventListener('keydown', onKey, true)
  // a button clicked lets go of the focus, so that a clicker's space or Enter moves the slides, not presses it again
  root.addEventListener('click', (e) => { if (e.detail) (e.target as HTMLElement).closest('button')?.blur() })
  curBox.addEventListener('click', () => go(page + 1))
  nextBox.addEventListener('click', () => go(page + 1))
  overviewBtn.onclick = () => (overview.hidden ? openOverview() : (overview.hidden = true))
  blackBtn.onclick = () => setBlank('black')
  audienceBtn.onclick = openAudience
  endBtn.onclick = () => stop()
  const elapsed = () => {
    const s = Math.floor(((paused ?? Date.now()) - started) / 1000)
    const mm = String(Math.floor(s / 60) % 60).padStart(s >= 3600 ? 2 : 1, '0'), ss = String(s % 60).padStart(2, '0')
    return s >= 3600 ? `${Math.floor(s / 3600)}:${mm}:${ss}` : `${mm}:${ss}`
  }
  const tick = () => {
    timer.textContent = elapsed()
    timer.classList.toggle('paused', paused != null)
    clock.textContent = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  }
  timer.onclick = () => {
    if (paused == null) paused = Date.now()
    else { started += Date.now() - paused; paused = null }
    tick()
  }
  reset.onclick = () => { started = Date.now(); if (paused != null) paused = started; tick() }
  const ticking = setInterval(tick, 500)
  tick()
  let resizing: ReturnType<typeof setTimeout> | undefined
  const sized = new ResizeObserver(() => { clearTimeout(resizing); resizing = setTimeout(redraw, 100) })
  sized.observe(root)

  function stop() {
    say({ t: 'end' })
    ch.close()
    clearInterval(ticking)
    sized.disconnect()
    removeEventListener('keydown', onKey, true)
    root.remove()
    slides.destroy()
    active = false
    before?.focus?.()
  }
  go(1)
}
