// Working offline: what a project needs in this browser (every file's contents, the latest PDF, and,
// when compiling here, the TeX engine and the packages the document uses), fetched in the background
// while online, whether it's all here, and asking the browser to keep it when space runs short.
import type { Replica } from './replica'
import { defaultEngine, engineCached, requestedFiles } from './compile'
import { mainFile } from './projectfiles'
import { debounce, h } from './dom'
import { t, tn } from './i18n'
import { readJson, writeJson } from './store'
import { quiet } from './quiet'

/** A connection that costs: the browser asks to save data, or it's a mobile network. */
const metered = () => {
  const c = (navigator as any).connection
  return !!(c?.saveData || c?.type === 'cellular')
}

/** Keep the open project's files, and its latest PDF, in this browser: whatever isn't here is
 *  fetched while online (not on a metered connection unless asked), one at a time, and again as
 *  collaborators add files or compile. `check` looks soon; `now(force)` fetches at once, metered or
 *  not, resolving when done. `changed` is called after each round. */
export function keepFilesHere(r: Replica, changed: () => void) {
  let running: Promise<void> | null = null
  let again = false
  const round = async (force: boolean) => {
    do {
      again = false
      if (r.status !== 'online' || (!force && metered())) return
      for (const id of await r.notHere()) {
        if (r.status !== 'online') break
        await r.getBlob(id).catch((e) => quiet('a file no one online has just now: fetched at the next look', e))
      }
      changed()
    } while (again)
  }
  const now = (force = false): Promise<void> => {
    if (running) { again = true; return running }
    return (running = round(force).finally(() => { running = null }))
  }
  const check = debounce(() => { void now() }, 2000)
  r.bin.observe(() => check())
  r.out.observe(() => check())
  return { check, now }
}

// ---- compiling offline ----
const COMPILED = (project: string) => `texloom.offlineCompiled.${project}`

/** What compiling the project here last downloaded: the engine and the TeX Live files the
 *  document asked for by name (packages, classes, styles). */
interface Compiled { engine: string; files: string[] }

const listeners = new Set<() => void>()
/** Call `fn` when a compile in this browser succeeded (readiness may have changed). */
export const onCompiledHere = (fn: () => void) => { listeners.add(fn); return () => listeners.delete(fn) }

/** After a compile in this browser made a PDF: its engine and packages are cached now. */
export function compiledHere(project: string, files: Map<string, string | Uint8Array>, engine: string) {
  writeJson(COMPILED(project), { engine, files: requestedFiles(files) } satisfies Compiled)
  for (const fn of listeners) fn()
}

export interface Readiness {
  /** Files (and outputs) not in this browser yet. */
  missing: number
  /** Compiling here: null (this device doesn't), 'ready', 'engine' (never downloaded), or 'compile'
   *  (not compiled here, or not since the document started using other packages or another engine). */
  compile: null | 'ready' | 'engine' | 'compile'
  /** The browser has agreed to keep this site's data when space runs short. */
  kept: boolean
}

export const isReady = (x: Readiness) => x.missing === 0 && (x.compile === null || x.compile === 'ready')

export async function readiness(r: Replica, compilesHere: boolean): Promise<Readiness> {
  const missing = (await r.notHere()).length
  const kept = await navigator.storage?.persisted?.().catch(() => false) ?? false
  if (!compilesHere) return { missing, compile: null, kept }
  if (!(await engineCached())) return { missing, compile: 'engine', kept }
  const done = readJson<Compiled | null>(COMPILED(r.keys.project), null)
  const files = new Map<string, string>()
  r.files.forEach((t, p) => files.set(p, t.toString()))
  const main = mainFile(r)
  const engine = r.meta.get('engine') || (main ? defaultEngine(files, main) : 'pdflatex')
  const had = new Set(done?.files ?? [])
  const ready = !!done && done.engine === engine && requestedFiles(files).every((f) => had.has(f))
  return { missing, compile: ready ? 'ready' : 'compile', kept }
}

/** Ask the browser to keep this site's data (projects, the app, the TeX engine) when the disk runs
 *  low, rather than clear it. Chrome and Edge decide by themselves, without asking (a site installed or
 *  often used); Firefox asks the person, so there it's asked only when they've just asked for something
 *  to be kept (`asked`). Safari decides by itself too (a Home Screen app). */
export async function keepStorage(asked: boolean): Promise<boolean> {
  try {
    const s = navigator.storage
    if (!s?.persist) return false
    if (await s.persisted()) return true
    if (/firefox/i.test(navigator.userAgent) && !asked) return false
    return await s.persist()
  } catch (e) { quiet('the browser keeps its own rules for clearing site data', e); return false }
}

/** The top bar's word on working offline: "Ready offline", or "Not ready offline" with what's missing
 *  in its tooltip; a click gets it ready (fetches every file, asks the browser to keep the data, and
 *  compiles once when compiling here). Also keeps the files coming in the background (keepFilesHere).
 *  `statusChanged` is called with every sync status (cheap unless the status itself changed). */
export function offlineBadge(r: Replica, compilesHere: () => boolean, compile: () => Promise<{ ok: boolean } | null>) {
  const el = h('button', { class: 'offline-ready', hidden: true, onclick: () => { void getReady() } }) as HTMLButtonElement
  let busy = false
  const draw = async () => {
    if (busy) return
    const x = await readiness(r, compilesHere()).catch((e) => quiet('said at the next look', e))
    if (!x || busy) return
    const ready = isReady(x)
    const online = r.status === 'online'
    el.hidden = !!r.deletedAt
    el.classList.toggle('ready', ready)
    el.classList.toggle('warn', !ready && !online) // offline, and not ready: when it matters
    el.textContent = ready ? t('Ready offline') : t('Not ready offline')
    const lines = ready
      ? [t('Ready to work offline: every file and the latest PDF are in this browser.') + (x.compile ? ' ' + t('It has been compiled here, so compiling works offline too.') : '')]
      : [x.missing ? tn(x.missing, '{{n}} file isn’t in this browser yet.', '{{n}} files aren’t in this browser yet.') : '',
        x.compile === 'engine' ? t('The TeX engine isn’t downloaded yet.')
          : x.compile === 'compile' ? t('It hasn’t been compiled here with the packages it uses now, so compiling offline may fail.') : '',
        online ? t('Click to get it ready: its files are downloaded, and it’s compiled once.') : t('Connect to the internet to get it ready.')]
    if (!x.kept) lines.push(t('This browser may clear TeXLoom’s data if the disk runs low.'))
    el.title = lines.filter(Boolean).join('\n')
  }
  const render = debounce(() => { void draw() }, 500)
  const keeper = keepFilesHere(r, render)
  async function getReady() {
    if (busy) return
    if (r.status !== 'online') { alert(t('Connect to the internet to get the project ready for working offline.')); return }
    busy = true
    el.disabled = true
    el.textContent = t('Getting ready…')
    try {
      await keepStorage(true)
      await keeper.now(true)
      const x = await readiness(r, compilesHere())
      if (x.compile === 'engine' || x.compile === 'compile') await compile()
      if (x.missing) alert(tn(x.missing, '{{n}} file couldn’t be downloaded: neither the server nor anyone online has it. Try again later.', '{{n}} files couldn’t be downloaded: neither the server nor anyone online has them. Try again later.'))
    } catch (e) {
      alert(t('Couldn’t get the project ready: {{error}}', { error: e }))
    } finally {
      busy = false
      el.disabled = false
      void draw()
    }
  }
  let lastStatus = ''
  const statusChanged = () => {
    if (r.status === lastStatus) return
    lastStatus = r.status
    render()
    if (r.status === 'online') keeper.check()
  }
  onCompiledHere(render)
  r.files.observeDeep(() => render()) // (packages the document uses)
  keepStorage(false).catch((e) => quiet('the browser keeps its own rules', e))
  return { el, render, statusChanged }
}
