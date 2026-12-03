// Presenting a PDF: a presenter view in the editor's tab (the current and next slide, notes, a timer)
// and the slides full screen in a window of their own, for the projector.
//
// All of it is in this folder, with its translations in locales/*/present.ts. The rest of the app uses
// it in two places, each marked "present": main.ts (this page as the audience window) and output.ts
// (the Present button and menu item). Taking out those lines and these files takes the feature out,
// with its checks (web/scripts/check-present.mjs, scripts/check_web_present.py and its step in
// .github/workflows/web-app.yml), their fixtures (scripts/pdfview-fixture/talk*) and its README entry.
// (SyncTex.linesOn, which it uses, can stay.)
import './present.css'
import type { MenuItem } from '../contextmenu'
import { h } from '../dom'
import { t } from '../i18n'
import { startPresenting, type PresentHost } from './presenter'

export { openAudience } from './audience'
export { presentWindowProject } from './channel'

/** Whether a main file is a Beamer presentation. */
export const isBeamer = (src: string | null) => !!src && /^[^%\n]*\\documentclass\s*(?:\[[^\]]*\])?\s*\{beamer\}/m.test(src)

/** The Present button (shown for a Beamer presentation) and menu item (for any PDF). `fail`: says why it couldn't start. */
export function presentControls(host: PresentHost & { isPresentation(): boolean }, fail: (msg: string) => void) {
  const start = () => { startPresenting(host).catch((e) => fail(t('PDF error: {{error}}', { error: e }))) }
  const button = h('button', { class: 'present-btn', hidden: true, onclick: start,
    title: t('Present these slides: a presenter view here, with the next slide, your notes and a timer, and the slides full screen in a window for the projector') }, t('Present'))
  return {
    button,
    menuItem: [t('Present…'), start] as MenuItem,
    /** After each new PDF: the button shows when it is a Beamer presentation's. */
    refresh() { button.hidden = !host.pdf() || !host.isPresentation() },
  }
}
