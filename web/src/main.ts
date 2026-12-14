// TeXLoom web app entry: the start page or a project, whichever the address asks for.
import { missingKeysDialog, projectFromAddress, templateFromAddress } from './addressbar'
import { copyFromTemplate } from './copyproject'
import { prefs } from './settings'
import { handleListHash, takeListHash } from './listdialog'
import { startListSync } from './listsync'
import { watchForNewVersion } from './updatenotice'
import { openPdfWindow, pdfWindowProject } from './pdfwindow'
import { openAudience, presentWindowProject } from './present' // present
import { refreshProjects } from './appinfo'
import { landing } from './startpage'
import { openProject } from './projectview'
import './style.css'
import { getString } from './store'
import { isShortCode, openShortLink } from './shortlinks'
import { $, h } from './dom'
import { t } from './i18n'

// Offline app: a service worker caches the app itself (projects already live in IndexedDB).
const noSW = getString('texloom.nosw') === '1' // debugging switch
if ('serviceWorker' in navigator && !noSW && (location.protocol === 'https:' || location.hostname === 'localhost')) {
  const hadController = !!navigator.serviceWorker.controller
  navigator.serviceWorker.register('/sw.js').then((reg) => { if (!pdfWindowProject() && !presentWindowProject() /* present */) watchForNewVersion(reg, hadController) }, (e) => console.warn('service worker:', e))
}

window.addEventListener('hashchange', () => location.reload())

// A short link (shortlinks.ts): the full link it stands for is fetched, then opened as if it were the address.
const short = location.hash.slice(1)
if (isShortCode(short)) {
  $('#app').replaceChildren(h('p', { class: 'opening-short muted' }, t('Opening the link…')))
  openShortLink(location.origin, short).then((fragment) => {
    history.replaceState(null, '', `${location.pathname}${location.search}#${fragment}`)
    location.reload()
  }, (e) => {
    history.replaceState(null, '', location.pathname + location.search)
    alert(e instanceof Error ? e.message : String(e))
    start()
  })
} else start()

function start() {
  const pdfWindowFor = pdfWindowProject() // this page is only a window showing a project's PDF
  const audienceFor = presentWindowProject() // present: this page is only the slides, for the audience
  const listHash = pdfWindowFor || audienceFor ? null : takeListHash()
  const template = pdfWindowFor || audienceFor ? null : (() => { try { return templateFromAddress() } catch (e) { alert(e); return null } })()
  const opened = template ? null : (() => { try { return projectFromAddress() } catch (e) { alert(e); return null } })()
  const openedProject = opened === 'no-key' ? null : opened

  // Last, so that everything above is defined by the time the page is built.
  if (audienceFor) openAudience(audienceFor) // present
  else if (pdfWindowFor) openPdfWindow(pdfWindowFor)
  else {
    if (openedProject) openProject(openedProject.keys, openedProject.server)
    else landing()
    startListSync(() => refreshProjects())
    if (listHash) handleListHash(listHash)
    if (opened === 'no-key') missingKeysDialog()
    if (template) void copyFromTemplate(template.keys, template.server, prefs.name)
  }
}
