// Presenting a PDF: a presenter view in the editor's tab (the current and next slide, notes, a timer)
// and the slides full screen in a window of their own, for the projector; or, for any PDF, simply full
// screen in this tab (show.ts).
//
// All of it is in this folder, with its translations in locales/*/present.ts. The rest of the app uses
// it in four places, each marked "present": main.ts (this page as the audience window), output.ts
// (the Present and Full screen buttons and menu items), shortcuts.ts (its keys in the list) and
// icons.ts (the Full screen icon).
// Taking out those lines and these files takes the feature out, with its checks
// (web/scripts/check-present.mjs, scripts/check_web_present.py and its step in
// .github/workflows/web-app.yml), their fixtures (scripts/pdfview-fixture/talk*, media*, clip.webm)
// and its README entry.
// (SyncTex.linesOn, which it uses, can stay.)
import './present.css'
import type { MenuItem } from '../contextmenu'
import { h } from '../dom'
import { t } from '../i18n'
import { icon } from '../icons'
import { stripComments } from '../texscan'
import { presentPdfChanged, startPresenting, type PresentHost } from './presenter'
import { showFullScreen } from './show'
import { projectMovie } from './stage'

export { openAudience } from './audience'
export { presentWindowProject } from './channel'

/** Whether a main file is a Beamer presentation. */
const isBeamer = (src: string | null) => !!src && /\\documentclass\s*(?:\[[^\]]*\])?\s*\{beamer\}/.test(stripComments(src))

/** What the buttons need from the editor: as presenting does, and `page`, the page on show (full
 *  screen starts there), `doc`, the document the PDF is of, and `bytes`, a project file's contents (for movies). */
export interface ControlsHost extends PresentHost {
  page(): number
  doc(): string | null
  bytes(path: string): Promise<Uint8Array | null>
}

/** The Present button (shown for a Beamer presentation), the Full screen button (for any PDF), and
 *  their menu items. `fail`: says why presenting couldn't start. */
export function presentControls(host: ControlsHost, fail: (msg: string) => void) {
  const file = (name: string) => projectMovie(name, host.doc(), host.bytes)
  const start = () => { startPresenting(host, file).catch((e) => fail(t('PDF error: {{error}}', { error: e }))) }
  const full = () => {
    const data = host.pdf()
    if (data) showFullScreen(data, host.page(), host, file)
  }
  const button = h('button', { class: 'present-btn', hidden: true, onclick: start,
    title: t('Present these slides: a presenter view here, with the next slide, your notes and a timer, and the slides full screen in a window for the projector') }, t('Present'))
  const fullButton = h('button', { class: 'present-full iconbtn wide-only', hidden: true, onclick: full,
    title: t('The PDF full screen, a page at a time, from this page: the arrows move, Esc leaves') }, icon('expand'), t('Full screen'))
  return {
    button,
    fullButton,
    menuItems: (): MenuItem[] => (host.pdf() ? [[t('Full screen'), full], [t('Present…'), start]] : []),
    /** After each new PDF: Present shows when it is a Beamer presentation's, Full screen for any. */
    refresh() { button.hidden = !host.pdf() || !isBeamer(host.text(host.doc() ?? '')); fullButton.hidden = !host.pdf(); presentPdfChanged() },
  }
}

/** The keys, for the keyboard shortcuts list (shortcuts.ts): what each does, and the keys. */
export function presentShortcuts(): [string, [string, string][]] {
  return [t('Presenting and full screen'), [
    [t('Next, previous slide (a clicker’s keys too)'), '→ ↓ PageDown Space   ← ↑ PageUp'],
    [t('First, last slide'), 'Home  End'],
    [t('Black or white screen, and back'), 'B  W'],
    [t('All the frames, to go to one'), 'O'],
    [t('Go to a frame: its number, then Enter'), '1 2 3 … Enter'],
    [t('A red dot to point with, on and off'), 'L'],
    [t('Full screen, in the audience window'), 'F'],
    [t('Stop presenting, leave full screen'), 'Esc'],
  ]]
}
