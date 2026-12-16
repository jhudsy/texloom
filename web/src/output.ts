// Compiling and the PDF pane: PDF view, download, progress, and the compile log
// underneath (resizable, toggled with "Log").
import type { Replica } from './replica'
import type { Device } from './settings'
import { h, saveFile, sleep, verticalResizer } from './dom'
import { icon } from './icons'
import { quiet } from './quiet'
import { PdfView, type CommentTarget, type PdfSelection } from './pdfview'
import { anchorInSource, clickInSource, environmentEnding, findAnywhere, macrosIn, overlap, placesInSource, wordsAt, type Anchor, type Macros } from './pdfanchor'
import { addItem, allItems, rangeOf, reply, setResolved } from './review'
import type { PdfNote } from './pdfnotes'
import { openContextMenu } from './contextmenu'
import * as Y from 'yjs'
import { pdfWindowLink } from './pdfwindow'
import { compileInBrowser, projectEngine, browserCompileState, engineHere, type Progress, BundleUnavailable, CompileStopped, EngineFailed, stopBrowserCompile } from './compile'
import { compiledHere } from './offline'
import { allFiles, fileBase, mainFile, isDocument, rootOf } from './projectfiles'
import { parseLog, type Problem } from './latexlog'
import { SyncTex } from './synctex'
import { t, tn, locale } from './i18n'
import { keyedTitle, keySuffix, watchKeys, withKey } from './keybindings'
import { getString, setString } from './store'
import { assistantReady, onAssistantChange } from './assistant/providers'
import { presentControls } from './present' // present

export type CompileOut = { ok: boolean; log: string } | null
type Fail = (msg: (tr: typeof t) => string) => CompileOut
/** How much source either side of a comment the PDF shading may also match (from a line's start), to find the right copy of its words (pdfanchor.ts: as much as it takes). */
const AROUND = 2000
/** t() without translating: the English text with its placeholders filled. */
const english: typeof t = (en, vars) => (vars ? en.replace(/\{\{(\w+)\}\}/g, (m, k: string) => (k in vars ? String(vars[k]) : m)) : en)

export interface Output {
  pane: HTMLElement
  compileBtn: HTMLButtonElement
  /** Look again at whether Compile can work here (the device's compile setting changed). */
  refreshCompile(): void
  compile(interactive?: boolean, fromScratch?: boolean, file?: string): Promise<CompileOut>
  lastLog(): string
  pdfView: PdfView
  problems(): Problem[]
  onProblems: (() => void)[]
  showInPdf(file: string, line: number): boolean
  /** Jump to the source of the last-clicked PDF point (or the middle of the view); false without SyncTeX. */
  showInSource(): boolean
  /** Set by the host: called by the ⇥ button to show the editor's current line. */
  syncRequest: (() => void) | null
  /** Download the PDF on show (a choice first, under `from`, if it has comments); false if there is none yet. */
  downloadPdf(from: HTMLElement): boolean
  /** The host says whether the compiled PDF is on screen. New PDFs are downloaded only while it is (or a pop-out window is open). */
  looking(on: boolean): void
}

export function createOutput(r: Replica, writable: boolean, device: () => Device, userName: () => string,
  goto: (file: string, line: number, flash?: boolean, col?: number) => void, selected: () => string | null,
  ask?: (p: Problem) => void): Output {
  const pdfView = new PdfView()
  const pdfWindow = pdfWindowLink(r.keys.project, () => String(r.meta.get('name') ?? ''), (at) => pdfView.onPick?.(at.page, at.x, at.y),
    writable ? (sel) => commentTarget(sel) : null, () => renderLatest().catch(console.error), (id, act, text) => noteAct(id, act, text))
  const info = h('div', { class: 'pdfinfo muted' }, t('No PDF yet.'))
  // While this browser shows another document's PDF (main_short.tex, say), a collaborator's new PDF of
  // the main document doesn't replace it: this offers it instead.
  const newer = h('button', { class: 'small newer', hidden: true, title: t('Show the main document’s newest PDF in place of this one'),
    onclick: () => { showingOther = null; renderLatest().catch(console.error) } })
  const progress = h('div', { class: 'progress', hidden: true }, h('div', { class: 'bar' }), h('span', {}))
  const logPre = h('pre', { class: 'log', hidden: true })
  const problemList = h('ul', { class: 'problems' })
  const logSplit = h('div', { class: 'hsplit' })
  const probTab = h('button', { class: 'ltab on', onclick: () => showLogView(false) }, t('Problems'))
  const rawTab = h('button', { class: 'ltab', onclick: () => showLogView(true) }, t('Raw log'))
  const scratchBtn = h('button', { class: 'scratch', title: t('Delete LaTeX’s working files (.aux, .bbl, …) and compile again: for when an out-of-date one causes an error.'),
    onclick: () => compile(true, true) }, '↻ ', t('Compile from scratch'))
  const logBox = h('div', { class: 'logbox' }, logSplit, h('div', { class: 'ltabs' }, probTab, rawTab, h('span', { class: 'spacer' }), scratchBtn), problemList, logPre)
  const showLogView = (raw: boolean) => {
    logPre.hidden = !raw; problemList.hidden = raw
    probTab.classList.toggle('on', !raw); rawTab.classList.toggle('on', raw)
  }
  let problems: Problem[] = []
  const onProblems: (() => void)[] = []
  let synctex: SyncTex | null = null
  let synctexBytes: Uint8Array | null = null
  let lastPdf: Uint8Array | null = null
  let pdfError: string | null = null
  let lastLog = ''

  const LOG_KEY = 'texloom.logOpen'
  const setLogOpen = (open: boolean) => {
    logBox.hidden = !open
    logBtn.classList.toggle('on', open)
    logBtn.setAttribute('aria-pressed', String(open))
    setString(LOG_KEY, open ? '1' : '')
  }
  const logBtn = h('button', { title: t('Show/hide the compile log'), onclick: () => setLogOpen(!!logBox.hidden) }, t('Log'))
  const download = () => lastPdf && saveFile(`${pdfName ?? fileBase(r)}.pdf`, lastPdf, 'application/pdf')
  // with comments in the PDF, a choice: the PDF as compiled, or with them in it as the PDF's own comments
  /** Download the PDF on show; with comments in it, first a choice, in a menu under `from`. */
  const downloadPdf = async (from: HTMLElement) => {
    const pdf = lastPdf
    if (!pdf) return
    const placed = await pdfView.notes.placements()
    if (!placed.length) { download(); return }
    const box = from.getBoundingClientRect()
    openContextMenu(box.left, box.bottom + 2, [
      [t('Download the PDF'), download],
      [tn(placed.length, 'With its comment, for any PDF reader', 'With its {{n}} comments, for any PDF reader'), () => {
        import('./pdfexport').then(({ pdfWithComments }) => pdfWithComments(pdf, placed))
          .then((out) => saveFile(`${pdfName ?? fileBase(r)} ${t('(comments)')}.pdf`, out, 'application/pdf'))
          .catch((e) => alert(t('Couldn’t add the comments to the PDF: {{error}}', { error: e })))
      }]])
  }
  const dlBtn: HTMLButtonElement = h('button', { class: 'iconbtn', title: t('Download the PDF'), 'aria-label': t('Download the PDF'), 'aria-haspopup': 'menu', disabled: true,
    onclick: () => downloadPdf(dlBtn) }, icon('download'), t('PDF'))
  const compileBtn = h('button', { class: 'primary', title: withKey(t('Compile'), 'compile'), onclick: (e: Event) => {
    if (stopRunning) { e.stopImmediatePropagation(); again = null; stopRunning() } else compile() // stopping shouldn't change what's on show
  } }, t('Compile')) as HTMLButtonElement
  let stopRunning: (() => void) | null = null
  let again: { fromScratch: boolean; file?: string } | null = null // asked to compile while one ran
  let starting = false // a compile is past the check below but not yet marked as running (it awaits first)
  const next = () => { if (again) { const a = again; again = null; setTimeout(() => compile(true, a.fromScratch, a.file)) } }
  /** While something is compiling, the Compile button stops it. */
  const setRunning = (stop: (() => void) | null, label = t('Stop'), title = t('Stop this compile')) => {
    stopRunning = stop
    compileBtn.textContent = stop ? label : t('Compile')
    compileBtn.title = stop ? title : idleTitle()
    compileBtn.classList.toggle('primary', !stop)
    compileBtn.classList.toggle('danger', !!stop)
  }
  watchKeys(() => { if (!stopRunning) compileBtn.title = idleTitle() }) // its key changed in the shortcuts list
  /** Offline, compiling in this browser, with the engine never downloaded here: Compile is greyed out,
   *  saying why (a click says so too: aria-disabled, so its tooltip shows in every browser). */
  let noEngine = false
  /** Compile's tooltip while nothing compiles. */
  function idleTitle() {
    return noEngine ? t('Offline: compiling in this browser needs the TeX engine, which downloads the first time you compile while online.') : withKey(t('Compile'), 'compile')
  }
  const checkEngine = async () => {
    const off = device().compile === 'browser' && !navigator.onLine && !(await engineHere())
    if (off === noEngine) return
    noEngine = off
    compileBtn.setAttribute('aria-disabled', String(off))
    compileBtn.classList.toggle('unavailable', off)
    if (!stopRunning) compileBtn.title = idleTitle()
  }
  addEventListener('online', () => { void checkEngine() })
  addEventListener('offline', () => { void checkEngine() })
  setTimeout(() => { void checkEngine() })
  const windowBtn = h('button', { class: 'to-window wide-only iconbtn', title: t('Open the PDF in a separate window, for example on another screen. It updates when you compile.'), onclick: () => popOut() }, icon('window'), t('Pop out')) // labelled: as an icon alone, people didn't find it
  const popOut = () => {
    if (!pdfWindow.open()) info.textContent = t('Your browser blocked the new window: allow pop-ups for this site and try again.')
  }
  // present: presenting the PDF (web/src/present/)
  const present = presentControls({
    project: r.keys.project, pdf: () => lastPdf, synctex: () => syncTex(), text: (f) => r.files.get(f)?.toString() ?? null,
    texFiles: () => allFiles(r).filter((f) => f.endsWith('.tex')),
    page: () => pdfView.currentPage(), doc: () => showingOther ?? mainFile(r),
    bytes: (f) => { const b = r.bin.get(f); return b ? r.getBlob(b.h) : Promise.resolve(null) },
  }, (msg) => { info.textContent = msg })
  compileBtn.addEventListener('pointerenter', () => { // says which file, when it isn't the main one
    if (stopRunning || noEngine) return
    const file = device().compile === 'local' ? null : target()
    compileBtn.title = withKey(file && file !== mainFile(r) ? t('Compile {{file}}', { file }) : t('Compile'), 'compile')
  })
  const summary = h('button', { class: 'psummary', title: t('Show problems'), hidden: true, onclick: () => { setLogOpen(true); showLogView(false) } })

  const pane = h('div', { class: 'pane output' },
    h('div', { class: 'pdfbar' }, info, newer, summary, h('span', { class: 'spacer' }),
      h('span', { class: 'pdftools' }, pdfView.controls, present.button, present.fullButton /* present */, windowBtn, dlBtn, logBtn)),
    progress, pdfView.el, logBox)
  verticalResizer(logSplit, logBox, 'texloom.logHeight', 60, 180)
  setLogOpen(getString(LOG_KEY) === '1')

  // double-click or right-click → “Go to source” in the PDF: jump to the source line
  pdfView.menuExtras = () => [[t('Open the PDF in a separate window'), popOut], ...present.menuItems() /* present */, [t('Download the PDF'), () => dlBtn.click()], [t('Compile'), () => { compile() }]]
  // the project's simple macros (\newcommand{\Aq}{A^?}), read as they print when matching the source
  // to the PDF's text: from its .tex, .sty and .cls files, read again only once they've changed
  let macroCache: Macros | null = null
  r.files.observeDeep(() => (macroCache = null))
  const macros = () => (macroCache ??= macrosIn([...r.files.entries()].filter(([p]) => /\.(tex|sty|cls|ltx)$/i.test(p)).map(([, t]) => t.toString())))
  pdfView.onPick = async (page, x, y) => {
    const st = await syncTex()
    const hit = st?.toSource(page, x, y)
    if (hit) {
      // a line that ends an environment, as SyncTeX gives for everything in a Beamer frame: the
      // clicked words are looked for in its body
      const src = r.files.get(hit.file)?.toString()
      const body = src != null ? environmentEnding(src, hit.line) : null
      const clicked = body && wordsAt(await pdfView.notes.pageText(page), x, y)
      const at = clicked && clickInSource(src!, body, clicked.words, clicked.at, macros())
      if (at == null) goto(hit.file, hit.line, true)
      else {
        const before = src!.slice(0, at)
        goto(hit.file, before.split('\n').length, true, at - (before.lastIndexOf('\n') + 1))
      }
    } else info.textContent = st ? t('No source line for that spot.') : t('Compile first: the PDF has no SyncTeX data yet.')
  }
  if (writable) pdfView.onComment = (sel) => commentTarget(sel)

  // The open comments and suggestions, shaded in the PDF (pdfnotes.ts), here and in a pop-out window:
  // what each says and is on, and SyncTeX's box for its first line to look for its words near.
  async function notes(): Promise<PdfNote[]> {
    const st = await syncTex()
    const texts = new Map<string, string>(), ms = macros()
    return allItems(r).flatMap((it): PdfNote[] => {
      const rg = rangeOf(r, it.id), yt = r.files.get(it.file)
      if (it.resolved || it.merge || !rg || !yt) return []
      if (!texts.has(it.file)) texts.set(it.file, yt.toString())
      const src = texts.get(it.file)!
      const note = { id: it.id, kind: it.kind, by: it.by, signed: it.signed, at: it.at, text: it.text, quote: it.quote, replies: it.replies }
      return [{ ...note, ...onText(st, it.file, src, rg.from, rg.to, ms) }]
    })
  }
  /** What a comment on src[from, to) of `file` is on, as the PDF's shading looks for it (pdfnotes.ts). */
  function onText(st: SyncTex | null, file: string, src: string, from: number, to: number, macros: Macros): Pick<PdfNote, 'source' | 'around' | 'near' | 'whole' | 'macros'> {
    const source = src.slice(from, to)
    const around: [string, string] = [src.slice(src.lastIndexOf('\n', from - AROUND) + 1, from), src.slice(to, to + AROUND)]
    // the preamble (\usepackage and the like) mostly makes no text, and SyncTeX's nearest line would be the document's first
    const begin = src.indexOf('\\begin{document}')
    if (begin >= 0 && to <= begin) return { source, around, near: null, whole: true, macros } // (pdfnotes.ts: its words on the first page, else a marker)
    return { source, around, near: st?.toPdf(file, src.slice(0, from).split('\n').length) ?? null, whole: false, macros }
  }
  let notesTimer: ReturnType<typeof setTimeout> | undefined
  const showNotes = () => {
    clearTimeout(notesTimer) // (many changes at once, a collaborator's save, say: once)
    notesTimer = setTimeout(() => notes().then((n) => { pdfView.notes.set(n); pdfWindow.notes(n, writable, pdfView.mentionNames()) }).catch(console.error), 200)
  }
  r.review.observeDeep(showNotes)
  function noteAct(id: string, act: 'reply' | 'resolve' | 'source', text = '') {
    if (act === 'source') {
      const it = allItems(r).find((i) => i.id === id), rg = rangeOf(r, id), yt = it && r.files.get(it.file)
      if (it && rg && yt) goto(it.file, yt.toString().slice(0, rg.from).split('\n').length, true)
    } else if (!writable) return
    else if (act === 'reply') reply(r, id, text, userName())
    else setResolved(r, id, true)
  }
  pdfView.notes.actions = writable
    ? { source: (id) => noteAct(id, 'source'), reply: (id, text) => noteAct(id, 'reply', text), resolve: (id) => noteAct(id, 'resolve') }
    : { source: (id) => noteAct(id, 'source') }

  /** Where a comment on text selected in the PDF goes: SyncTeX's lines, then the selected words
   *  near them; failing that, those lines; for text SyncTeX can't place (a bibliography from a .bib
   *  file), the file that has the words. */
  async function commentTarget(sel: PdfSelection): Promise<CommentTarget | string> {
    const st = await syncTex()
    const texts = () => [...r.files.entries()].map(([name, yt]) => ({ name, text: yt.toString() }))
    const ms = macros()
    const a = st?.toSource(sel.start.page, sel.start.x, sel.start.y)
    const b = st?.toSource(sel.end.page, sel.end.x, sel.end.y)
    let at: { file: string; from: number; to: number; exact: boolean } | null = null
    if (a && r.files.has(a.file)) {
      const src = r.files.get(a.file)!.toString()
      let m = anchorInSource(src, a.line, b?.file === a.file ? b.line : a.line, sel.text, ms)
      // shown where it was selected, else it's another copy of the words: the title's, which SyncTeX
      // puts on \maketitle's line, are often in the abstract below it too. The other copies are tried.
      const there = async (c: Anchor) => overlap((await pdfView.notes.locate(onText(st, a.file, src, c.from, c.to, ms))).boxes, sel.boxes)
      if (m.exact && !(await there(m))) {
        for (const c of placesInSource(src, sel.text, m.from, ms)) if (c.from !== m.from && await there(c)) { m = c; break }
      }
      at = { file: a.file, ...m }
    }
    if (!at?.exact) {
      const found = findAnywhere(texts(), sel.text, ms)
      if (found) at = { ...found, exact: true }
    }
    if (!at) return st ? t('Couldn’t find where this text is in the source.') : t('Compile first: the PDF has no SyncTeX data yet.')
    const { file, from, to, exact } = at
    const yt = r.files.get(file)!
    const src = yt.toString()
    const where = `${file}:${src.slice(0, from).split('\n').length}`
    // positions that follow the text as people keep editing while the comment is written
    const start = Y.createRelativePositionFromTypeIndex(yt, from), end = Y.createRelativePositionFromTypeIndex(yt, to, -1)
    return {
      where, quote: src.slice(from, to), exact,
      async save(text: string) {
        const x = Y.createAbsolutePositionFromRelativePosition(start, r.doc), y = Y.createAbsolutePositionFromRelativePosition(end, r.doc)
        if (!x || !y || x.type !== yt || y.type !== yt || y.index <= x.index) return t('The text you selected has since been removed.')
        if (!addItem(r, 'comment', file, x.index, y.index, text, userName())) return t('Couldn’t add the comment.')
        info.textContent = t('Comment added on {{where}}.', { where })
        return null
      },
    }
  }

  async function syncTex(): Promise<SyncTex | null> {
    if (!synctex && synctexBytes) synctex = await SyncTex.load(synctexBytes, allFiles(r)).catch(() => null)
    return synctex
  }

  function renderProblems() {
    const n = { error: 0, warning: 0, box: 0 }
    for (const p of problems) n[p.severity]++
    const parts = [n.error && tn(n.error, '✗ {{n}} error', '✗ {{n}} errors'), n.warning && tn(n.warning, '⚠ {{n}} warning', '⚠ {{n}} warnings'), n.box && tn(n.box, '{{n}} bad box', '{{n}} bad boxes')].filter(Boolean)
    summary.hidden = !parts.length
    summary.textContent = parts.join(' · ')
    summary.classList.toggle('has-errors', n.error > 0)
    problemList.replaceChildren(...(problems.length ? problems.map((p) => h('li', {
      class: `${p.severity} ${p.file ? 'clickable' : ''}`,
      title: p.file ? t('Go to this line') : '',
      // (not when text in it was being selected, to copy the message: that click ends a selection)
      onclick: () => { if (p.file && !window.getSelection()?.toString()) goto(p.file, p.line ?? 1) },
    }, h('span', { class: 'sev' }, p.severity === 'error' ? '✗' : p.severity === 'warning' ? '⚠' : '▭'),
      h('span', { class: 'msg' }, p.message),
      p.file ? h('span', { class: 'loc' }, `${p.file}${p.line ? `:${p.line}` : ''}`) : null,
      ask && assistantReady() ? h('button', { class: 'small ask', title: t('Ask the Assistant to fix this: the message goes into its box, for you to add to and send'),
        onclick: (e: Event) => { e.stopPropagation(); ask(p) } }, t('Ask the Assistant')) : null))
      : [h('li', { class: 'muted' }, lastLog ? t('No errors or warnings.') : t('No compile log yet.'))]))
    for (const fn of onProblems) fn()
  }

  /** Offline, a TeX Live file this browser never downloaded is "not found": say why, and what to do. Only
   *  for a compile here (`compiledOffline`), not a collaborator's log. */
  let compiledOffline = false
  const isOffline = () => !navigator.onLine || r.status === 'offline' || r.status === 'connecting'
  function offlineNote(found: Problem[]): Problem[] {
    if (!compiledOffline) return found
    return found.map((p) => {
      const m = /File [`']([^`']+)' not found/.exec(p.message)
      return m && !allFiles(r).some((f) => f === m[1] || f.endsWith('/' + m[1]))
        ? { ...p, message: t('{{file}} isn’t in this browser yet, and you’re offline. If it’s part of TeX Live, compile once while online: it’s downloaded then, and kept for offline use.', { file: m[1] }) }
        : p
    })
  }

  /** pdfLaTeX's graphicx loads epstopdf, which warns whenever TeX may not run programs: always in the
   *  browser, and with "Never" for your own TeX. That's noise unless the project has .eps images, which
   *  then aren't converted to PDF: the warning says so plainly then, and is left out otherwise (the raw
   *  log keeps it). */
  function epsNote(found: Problem[]): Problem[] {
    const eps = allFiles(r).filter((f) => /\.eps$/i.test(f))
    return found.flatMap((p) => !p.message.startsWith('epstopdf: Shell escape feature is not enabled') ? [p]
      : eps.length ? [{ ...p, message: t('The .eps images ({{files}}) can’t be converted to PDF here, as compiling here runs no other programs. Convert them to PDF and upload those (\\includegraphics finds them without the extension), or compile with your own TeX in the TeXLoom app, with Running programs set to TeX Live’s safe list.', { files: eps.slice(0, 5).join(', ') + (eps.length > 5 ? ', …' : '') }) }]
      : [])
  }

  let pdfName: string | null = null // the file name for downloading a PDF that isn't the main document's
  let showingOther: string | null = null // the document shown, when it isn't the main one (compiled here only)
  function show(pdf: Uint8Array | null, log: string, text: string, ok: boolean, stx?: Uint8Array | null) {
    if (stx !== undefined) { synctexBytes = stx; synctex = null }
    if (pdf) {
      lastPdf = pdf
      pdfError = null
      dlBtn.removeAttribute('disabled')
      pdfView.show(pdf).catch((e) => { console.error('PDF render failed', e); pdfError = t('PDF error: {{error}}', { error: e }); info.textContent = pdfError })
      pdfWindow.pdf(pdf)
      present.refresh() // present
    }
    if (pdf || stx !== undefined) showNotes() // (SyncTeX's boxes are this PDF's)
    logPre.textContent = log
    lastLog = log
    info.textContent = pdfError ?? text
    problems = offlineNote(epsNote(parseLog(log, allFiles(r))))
    compiledOffline = false
    const unexplained = !ok && !problems.some((p) => p.severity === 'error')
    if (unexplained) problems.unshift({ severity: 'error', file: null, line: null, message: t('The compile failed without a LaTeX error message: the raw log shows what happened.') })
    renderProblems()
    if (!ok) { setLogOpen(true); showLogView(unexplained) }
  }

  // Collaborators' (or the folder helper's) latest published output. The log is small and always read (the
  // editor marks its problems); the PDF and its SyncTeX are the big files, so they come only while someone is
  // looking at them (the PDF panel is showing, or the PDF is popped out), and only the newest one.
  let looking = false
  let loadedPdf: string | null = null // the id of the PDF on show, so one that is already here isn't fetched again
  const wanted = () => looking || pdfWindow.connected()
  const renderOnce = async () => {
    const o = r.out.get('latest')
    if (!o) return
    if (showingOther) { // keep the document this browser is looking at; say there's a newer main PDF
      newer.textContent = t('{{name}} compiled {{file}} · Show it', { name: o.by, file: o.main ?? mainFile(r) ?? '' })
      newer.hidden = false
      return
    }
    newer.hidden = true
    pdfName = null
    const dec = new TextDecoder()
    const fetchPdf = !!o.pdf && o.pdf !== loadedPdf && wanted()
    const [pdf, log, stx] = await Promise.all([
      fetchPdf ? r.getBlob(o.pdf) : null,
      o.log ? r.getBlob(o.log).then((b) => dec.decode(b)) : '',
      fetchPdf ? (o.synctex ? r.getBlob(o.synctex).catch(() => null) : null) : o.pdf ? undefined : null, // a compile with no PDF has no SyncTeX; otherwise what is on show keeps its own
    ])
    if (pdf) loadedPdf = o.pdf
    show(pdf, log, `${o.ok ? '✓' : t('✗ errors')} · ${o.by} · ${new Date(o.at * 1000).toLocaleTimeString(locale)}`, !!o.ok, stx)
  }
  // One at a time: a compile that comes while a PDF is being fetched waits for it, and then only the newest is fetched.
  let rendering: Promise<void> | null = null
  let renderAgain = false
  const renderLatest = (): Promise<void> => {
    if (rendering) { renderAgain = true; return rendering }
    rendering = (async () => {
      try { do { renderAgain = false; await renderOnce() } while (renderAgain) } finally { rendering = null }
    })()
    return rendering
  }
  r.out.observe(() => renderLatest().catch(console.error))
  renderLatest().catch(console.error)

  const MB = (b?: number) => ((b ?? 0) / 1048576).toFixed(0)
  let fetchQuiet: ReturnType<typeof setTimeout> | undefined
  function showProgress(p: Progress | null, label?: string) {
    clearTimeout(fetchQuiet)
    progress.hidden = !p
    if (!p) return
    const bar = progress.firstChild as HTMLElement, text = progress.lastChild as HTMLElement
    const fromCache = p.phase === 'download' && (p.total ?? 0) < 1048576 // the engine kept in this browser, read back: its packages are tens of MB
    if (fromCache) {
      bar.style.width = '100%'
      text.textContent = t('Starting TeX…')
    } else if (p.phase === 'download') {
      bar.style.width = `${p.percent ?? 0}%`
      text.textContent = t('Downloading TeX (once per browser) — {{percent}}%', { percent: Math.round(p.percent ?? 0) }) + (p.total ? ` · ${t('{{loaded}} / {{total}} MB', { loaded: MB(p.loaded), total: MB(p.total) })}` : '')
    } else if (p.phase === 'fetch') {
      // TeX asks for files one at a time as it reaches them: once it stops asking, it's compiling again
      bar.style.width = '100%'
      text.textContent = tn(p.files ?? 0, 'Loading TeX packages… {{file}} ({{n}} file)', 'Loading TeX packages… {{file}} ({{n}} files)', { file: p.file ?? '' }) // (from this browser's cache once fetched)
      fetchQuiet = setTimeout(() => showProgress({ phase: 'compile' }), 1500)
    } else {
      bar.style.width = '100%'
      text.textContent = label ?? t('Compiling…')
    }
    progress.classList.toggle('busy', p.phase !== 'download' || fromCache)
  }

  /** Compile per this device's setting. `interactive` shows alerts (button, ⌘S) instead of returning them (assistant).
   *  A failure message is a function of the translator: alerts are in the interface language, while the
   *  returned log (read by the assistant) stays in English. */
  async function compile(interactive = true, fromScratch = false, file?: string): Promise<CompileOut> {
    const fail: Fail = (msg) => {
      if (interactive) alert(msg(t))
      return { ok: false, log: msg(english) }
    }
    const d = device()
    if (d.compile === 'none') return interactive ? fail((t) => t('Compiling is turned off on this device (⚙ Settings → Compiling).')) : null
    const main = target(interactive ? file : undefined)
    if (!main) return fail((t) => t('No .tex file with \\documentclass found.'))
    if (main === mainFile(r)) { showingOther = null; newer.hidden = true } // back to the main document: its PDFs show again
    if (stopRunning || starting) { // one at a time: asked again meanwhile, it compiles once more when this one ends, with the text as it is then
      if (!interactive) return fail((t) => t('A compile is already running; try again in a moment.'))
      again = { fromScratch: again?.fromScratch || fromScratch, file }
      info.textContent = t('Compiling again when this compile finishes…')
      return null
    }
    if (d.compile === 'local') {
      if (file && file !== mainFile(r)) return fail((t) => t('Your texloom helper compiles only the main file. Use “Set as main file”, or compile in this browser (⚙ Settings → Compiling).'))
      return compileLocally(fail, fromScratch)
    }
    starting = true
    let available: 'yes' | 'no' | 'offline'
    try { available = await browserCompileState() } finally { starting = false }
    if (available === 'offline') return fail((t) => t('Compiling in this browser needs the TeX engine, which hasn’t been downloaded here yet. It downloads the first time you compile while online (about 125 MB), and is then kept for offline use.'))
    if (available === 'no') {
      return fail((t) => t('In-browser compilation is not installed on this server.\n\nChoose “With my own TeX installation” in ⚙ Settings → Compiling, and tick “Compile with my own TeX” for this project’s folder in the TeXLoom app.'))
    }
    let stopped = false // before the engine has the job, stopping is noted here
    setRunning(() => { stopped = true; stopBrowserCompile() })
    showProgress({ phase: 'compile' }, t('Gathering the project’s files…'))
    try {
      const t0 = performance.now()
      const files = await r.snapshotFiles()
      if (stopped) throw new CompileStopped()
      showProgress({ phase: 'download', percent: 0 })
      const engine = projectEngine(r.meta, files, main)
      compiledOffline = isOffline()
      const res = await compileInBrowser(files, main,
        { engine, bib: r.meta.get('bib') || 'auto', fresh: fromScratch, project: r.keys.project }, (p) => showProgress(p))
      const secs = ((performance.now() - t0) / 1000).toFixed(1)
      const another = main !== mainFile(r) // shown here only: collaborators keep the main document
      pdfName = another ? main.slice(main.lastIndexOf('/') + 1).replace(/\.[^.]+$/, '') : null
      showingOther = another ? main : null
      if (!another) newer.hidden = true
      if (res.pdf && !another) compiledHere(r.keys.project, files, engine) // its engine and packages are here now (offline.ts)
      const ok = !!res.pdf && !res.errors // a PDF made despite errors is shown, marked as having them
      show(res.pdf, res.log, `${ok ? '✓' : t('✗ errors')} · ${another ? `${main} · ` : ''}${t('in browser')} · ${t('{{secs}}s', { secs })}`, ok, res.synctex)
      if (writable && res.pdf && !another) { // publish so collaborators see it without compiling
        const [pdfId, logId, stxId] = await Promise.all([r.putBlob(res.pdf, 'output'), r.putBlob(new TextEncoder().encode(res.log), 'output'),
          res.synctex ? r.putBlob(res.synctex, 'output') : null])
        loadedPdf = pdfId // it is on show already
        r.out.set('latest', { pdf: pdfId, log: logId, ...(stxId ? { synctex: stxId } : {}), ok, by: t('{{name}} (browser)', { name: userName() }), at: Date.now() / 1000, main })
      }
      return { ok, log: res.log }
    } catch (e) {
      if (e instanceof CompileStopped) {
        info.textContent = t('Compile stopped.')
        return { ok: false, log: 'The compile was stopped.' }
      }
      if (e instanceof BundleUnavailable) return fail((t) => t('This document needs more of TeX Live than this browser has downloaded, and it can’t be downloaded now (offline?). Compile it once while online: what it needs is then kept for offline use.'))
      if (e instanceof EngineFailed) return fail((t) => t('TeX stopped unexpectedly while compiling. A damaged file can cause this, most often an image that won’t open elsewhere either: check the figures you added last. The next compile starts TeX afresh.\n\n({{error}})', { error: e.message }))
      return fail((t) => t('Compile failed: {{error}}', { error: e }))
    } finally {
      compiledOffline = false // (a compile that failed or was stopped showed no log)
      showProgress(null)
      setRunning(null)
      next()
    }
  }

  async function compileLocally(fail: Fail, fromScratch = false): Promise<CompileOut> {
    // only writers may ask another computer to compile (and only they could share what it makes)
    if (!writable) return fail((t) => t('With a read-only link, compile in this browser (⚙ Settings → Compiling), or with your own TeX in the TeXLoom app: the PDF stays on your computer.'))
    if (!(await r.requestCompile(fromScratch))) return fail((t) => t('Not connected, so no local helper can be reached.'))
    showProgress({ phase: 'compile' }, t('Asking your computer to compile…'))
    let acked = false
    let failed: { by: string; why: string } | null = null
    r.onCompileAck = (p) => { acked = true; showProgress({ phase: 'compile' }, t('Compiling with {{name}}…', { name: p.by })) }
    r.onCompileError = (p) => { failed = p }
    const before = r.out.get('latest')?.at
    let stopped = false
    setRunning(() => { stopped = true }, t('Stop waiting'), t('Stop waiting for your texloom helper. It finishes any compile it has started.'))
    try {
      for (let i = 0; i < 240; i++) {
        await sleep(250)
        if (stopped) return { ok: false, log: 'Stopped waiting for the texloom helper.' }
        if (r.out.get('latest')?.at !== before) break
        if (failed) { const f: { by: string; why: string } = failed; return fail((t) => t('{{name}} couldn’t compile: {{why}}', { name: f.by, why: f.why })) }
        if (i === 20 && !acked) return fail((t) => t('No computer answered. In the TeXLoom app, tick “Compile with my own TeX” for this project’s folder (or run texloom run <folder> --compile), or compile in this browser instead (⚙ Settings → Compiling).'))
      }
    } finally {
      showProgress(null)
      setRunning(null)
      next()
    }
    const o = r.out.get('latest')
    if (!o || o.at === before) return fail((t) => t('Your computer didn’t finish compiling within 60 seconds. It may still be working: the PDF appears here when it’s done.'))
    const log = o.log ? new TextDecoder().decode(await r.getBlob(o.log)) : ''
    return { ok: !!o.ok, log }
  }

  /** What a compile applies to: `file`, else the open file if it is a document in its own right, else the main file. */
  function target(file?: string): string | null {
    const wanted = file ?? selected()
    return rootOf(r, wanted) ?? (isDocument(r, wanted) ? wanted : mainFile(r))
  }

  // optional auto-compile after a pause in typing (local edits only)
  let autoTimer: ReturnType<typeof setTimeout> | undefined
  r.files.observeDeep((_e, tr) => {
    const d = device()
    if (!d.autoCompile || d.compile === 'none' || typeof tr.origin === 'symbol') return
    clearTimeout(autoTimer)
    autoTimer = setTimeout(() => { if (!stopRunning) compile() }, 2500)
  })

  function showInPdf(file: string, line: number): boolean {
    if (!synctexBytes) return false
    ;(rendering ?? Promise.resolve()).catch((e) => quiet('the PDF could not be fetched; the highlight uses what is on show', e)).then(syncTex).then((st) => { // after the PDF that is being fetched, if one is
      const at = st?.toPdf(file, line)
      if (at) { pdfView.highlight(at.page, at.x, at.y, at.w, at.h); pdfWindow.mark(at.page, at.x, at.y, at.w, at.h) }
      else info.textContent = t('That line isn’t in the PDF (yet): compile first?')
    })
    return true
  }
  function showInSource(): boolean {
    const at = pdfView.focusPoint()
    if (!synctexBytes || !at) return false
    pdfView.onPick?.(at.page, at.x, at.y)
    return true
  }
  const out: Output = {
    pane, compileBtn, refreshCompile: () => { void checkEngine() }, compile, lastLog: () => lastLog, pdfView, problems: () => problems, onProblems, showInPdf, showInSource, syncRequest: null,
    downloadPdf: (from) => { if (!lastPdf) return false; downloadPdf(from).catch(console.error); return true },
    looking(on: boolean) {
      if (on === looking) return
      looking = on
      const o = r.out.get('latest')
      if (on && o?.pdf && o.pdf !== loadedPdf) renderLatest().catch(console.error) // compiled while nobody was looking
    },
  }
  const backBtn = keyedTitle(h('button', { class: 'narrow-only', 'aria-label': t('Go to source'), onclick: () => { if (!showInSource()) info.textContent = t('Compile first: the PDF has no SyncTeX data yet.') } }, '⇤'),
    () => t('Go to the source of the spot you last clicked in the PDF, or the middle of the view{{keys}}. Double-click or right-click the PDF also works.', { keys: keySuffix('showSource') }))
  const syncBtn = keyedTitle(h('button', { class: 'narrow-only', 'aria-label': t('Show in PDF'), onclick: () => out.syncRequest?.() }, '⇥'), () => withKey(t('Show the editor’s line in the PDF'), 'showInPdf'))
  dlBtn.before(backBtn, syncBtn) // small windows only: the arrows on the divider aren't shown there
  renderProblems()
  if (ask) onAssistantChange(renderProblems) // its Ask buttons come and go with an assistant set up
  return out
}
