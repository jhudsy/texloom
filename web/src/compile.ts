// In-browser LaTeX compilation via texlyre-busytex (TeX Live 2026 in WebAssembly).
// Engine assets are static files served from /core/busytex/ (the server's
// tex-assets/ directory). The browser caches them in IndexedDB per site, so they
// are downloaded once and shared by every project.
import type { BusyTexRunner } from 'texlyre-busytex'
import { bibCopies, stripComments, usesBiblatex } from './texscan'
import { compileOrder, externalDocuments } from './xr'
import { usedFiles } from './submission'
import { quiet } from './quiet'
import { digest, hex } from './bytes'
import { serverInfo } from './servers'
import { getString, setString } from './store'
import { epsFigures } from './eps'
import { metered } from './dom'

const BASE = '/core/busytex'
let runner: Promise<BusyTexRunner> | null = null
let available: Promise<boolean | null> | null = null

export type Progress = { phase: 'download' | 'compile' | 'fetch'; percent?: number; loaded?: number; total?: number; file?: string; files?: number }

/** Does the server (or the offline cache) have this TeX asset? null: no answer (offline, or the
 *  server unreachable) and not cached either. */
async function assetHere(path: string): Promise<boolean | null> {
  if (await assetCached(path)) return true
  return fetch(path, { method: 'HEAD' }).then((r) => r.ok).catch(() => null)
}
async function assetCached(path: string): Promise<boolean> {
  try { return 'caches' in self && !!(await caches.match(path)) } catch (e) { return !!quiet('the cache can’t be asked: taken as not cached', e) }
}
export const hasAsset = (path: string) => assetHere(path).then((x) => x === true)

/** Can this browser compile: 'yes', 'no' (the server hasn't in-browser compiling), or 'offline' (the
 *  engine was never downloaded here and the server can't be asked now). Only a real answer is
 *  remembered: after 'offline', the next call asks again. */
export function browserCompileState(): Promise<'yes' | 'no' | 'offline'> {
  const asked = (available ??= assetHere(`${BASE}/busytex.wasm`))
  return asked.then((x) => { if (x === null) available = null; return x === null ? 'offline' : x ? 'yes' : 'no' })
}
export const browserCompileAvailable = () => browserCompileState().then((x) => x === 'yes')

/** The engine's files are all in this browser: compiling needs no download to start. */
export async function engineHere(): Promise<boolean> {
  return (await assetCached(`${BASE}/busytex.wasm`)) && (await engineCached())
}

export async function engineCached(): Promise<boolean> {
  try {
    const { isPackageCached } = await import('texlyre-busytex')
    return await isPackageCached(`${BASE}/texlive-basic.js`)
  } catch { return false }
}

export async function clearEngineCache() {
  const { clearAllPackageCache } = await import('texlyre-busytex')
  await clearAllPackageCache()
  try { if ('caches' in self) await caches.delete('texloom-ghostscript') } catch (e) { quiet('Ghostscript stays cached', e) } // (eps.ts; sw.js keeps it)
  runner?.then((r) => r.terminate()).catch((e) => quiet('the engine had stopped already', e))
  runner = null; runnerLevel = null
}

let progressCb: ((p: Progress) => void) | undefined
let fetches = 0 // TeX Live files fetched from the server during this compile

// TeX Live files on demand: when the server offers it (/api/info → texlive), the engine asks
// it for any file it lacks (GET <endpoint>/<kpathsea format>/<name>), so the basic bundle is
// enough to start and every TeX Live package works; the big recommended/extra bundles
// aren't downloaded at all. Remembered for offline use (fetched files stay cached).
const ENDPOINT_KEY = 'texloom.texliveEndpoint'
let endpoint: Promise<string | null> | null = null
export function texliveEndpoint(): Promise<string | null> {
  return (endpoint ??= serverInfo().then((j) => {
    if (!j) return getString(ENDPOINT_KEY) // offline: as last heard
    const e = typeof j.texlive?.endpoint === 'string' && j.texlive.endpoint.startsWith('/') && !j.texlive.endpoint.startsWith('//') ? new URL(j.texlive.endpoint, location.origin).href : null
    setString(ENDPOINT_KEY, e)
    if (e) void forgetOtherTexLive(e)
    return e
  }))
}

/** The service worker keeps every TeX Live file fetched, across versions (web/sw-template.js, texloom-texlive). Those
 *  from another address (an engine's earlier release, or /texlive/2026/ before v2) are never asked for again: they
 *  go once the server has said where its files are now. */
async function forgetOtherTexLive(current: string) {
  try {
    if (!('caches' in self) || !(await caches.has('texloom-texlive'))) return
    const cache = await caches.open('texloom-texlive')
    const keep = new URL(current).pathname.replace(/\/*$/, '/')
    for (const req of await cache.keys()) if (!new URL(req.url).pathname.startsWith(keep)) await cache.delete(req)
  } catch (e) {
    quiet('the old TeX Live files stay cached until the next time', e)
  }
}

// The TeX bundles are nested: basic ⊂ recommended ⊂ extra, and each carries its own file
// index (ls-R). Loaded together, whichever finishes last hides the other's extra files
// (e.g. nicefrac.sty "not found" although extra was loaded). So a runner gets basic plus at
// most ONE of recommended/extra: recommended when it has every package and class the
// project asks for, otherwise extra (a superset). Busytex itself would enable both
// whenever any package is unresolved, which is nearly every real document.
type Level = 'recommended' | 'extra'
let runnerLevel: Level | null = null

async function bundles(): Promise<{ basic: boolean; recommended: boolean; extra: boolean }> {
  const [basic, recommended, extra] = await Promise.all(['basic', 'recommended', 'extra'].map((p) => hasAsset(`${BASE}/texlive-${p}.js`)))
  return { basic, recommended, extra }
}

let recommendedNames: Promise<Set<string> | null> | null = null
/** File names (e.g. booktabs.sty, beamer.cls) in the recommended bundle, from its file list. */
function recommendedFiles(): Promise<Set<string> | null> {
  return (recommendedNames ??= fetch(`${BASE}/texlive-recommended.txt`)
    .then((r) => (r.ok ? r.text() : Promise.reject(new Error(String(r.status)))))
    .then((t) => new Set(t.split('\n').map((l) => l.slice(l.lastIndexOf('/') + 1).trim()).filter((n) => /\.(sty|cls|bst|bbx|cbx|lbx|def|cfg|fd|clo|tex)$/.test(n))))
    .catch(() => { recommendedNames = null; return null }))
}

/** Files the project asks TeX for by name (packages, classes, bibliography styles, Beamer themes). */
export function requestedFiles(files: Map<string, string | Uint8Array>): string[] {
  const out = new Set<string>()
  const add = (list: string, ext: string) => {
    for (const n of list.split(',')) { const t = n.trim(); if (/^[\w.@+-]+$/.test(t)) out.add(t.endsWith(ext) ? t : t + ext) }
  }
  for (const [path, v] of files) {
    if (typeof v !== 'string' || !/\.(tex|sty|cls|ltx)$/i.test(path)) continue
    const src = stripComments(v)
    for (const m of src.matchAll(/\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]{0,300}\]\s*)?\{([^}]{0,2000})\}/g)) add(m[1], '.sty')
    for (const m of src.matchAll(/\\(?:documentclass|LoadClass)\s*(?:\[[^\]]{0,300}\]\s*)?\{([^}]{0,2000})\}/g)) add(m[1], '.cls')
    for (const m of src.matchAll(/\\bibliographystyle\s*\{([^}]*)\}/g)) add(m[1], '.bst')
    for (const m of src.matchAll(/\\use(|color|font|inner|outer)theme\s*(?:\[[^\]]*\]\s*)?\{([^}]*)\}/g)) add(`beamer${m[1]}theme${m[2].trim()}`, '.sty')
  }
  const local = new Set([...files.keys()].map((p) => p.slice(p.lastIndexOf('/') + 1)))
  return [...out].filter((n) => !local.has(n))
}

/** The engine a document names in an editor's magic comment, `% !TeX program = xelatex` (TeXShop's `TS-program` too),
 *  as TeXstudio, TeXShop and LaTeX Workshop read it. Only an engine this app has, by its name alone: a comment can
 *  choose among them and do nothing more. Anything else (options such as --shell-escape, a command, arara, latexmk)
 *  is ignored; nothing else about the compile changes (browser compiles never run programs). From the file's start. */
export function namedEngine(text: string): 'lualatex' | 'xelatex' | 'pdflatex' | null {
  const m = /^[ \t]*%[ \t]*![ \t]*tex[ \t]+(?:ts-)?program[ \t]*=[ \t]*([A-Za-z]+)[ \t\r]*$/im.exec(text.slice(0, 4000))
  return (m && ENGINE_NAMES.get(m[1].toLowerCase())) ?? null
}
const ENGINE_NAMES = new Map<string, 'lualatex' | 'xelatex' | 'pdflatex'>([ // (a Map: no names from Object's prototype)
  ['pdflatex', 'pdflatex'], ['pdftex', 'pdflatex'], ['xelatex', 'xelatex'], ['xetex', 'xelatex'],
  ['lualatex', 'lualatex'], ['luatex', 'lualatex'], ['luahblatex', 'lualatex'],
])

/** The engine this project compiles with: the one chosen in its settings, else what its main file needs. */
export function projectEngine(meta: { get(key: string): unknown }, files: Map<string, string | Uint8Array>, main: string): string {
  return (meta.get('engine') as string | undefined) || defaultEngine(files, main)
}

/** A test of which engine is running: \ifxetex, \ifluatex, \iftutex, \ifPDFTeX and the like, iftex's \RequireXeTeX
 *  and so on, LaTeX3's \sys_if_engine_…, \ifdefined\XeTeXversion or \directlua. */
const ENGINE_TEST = /\\(?:if(?:xetex|luatex|tutex|pdftex|XeTeX|LuaTeX|PDFTeX|TUTeX)\b|Require(?:XeTeX|LuaTeX|TUTeX|PDFTeX)\b|sys_if_engine_|ifdefined\s*\\(?:XeTeXversion|directlua|luatexversion)\b|IfXeTeX|IfLuaTeX)/

/** The engine for `main` when the project hasn't chosen one: the one its magic comment names, else from the files it
 *  uses (not another document's in the project: slides with fontspec don't make the paper beside them XeLaTeX).
 *  ctex, xeCJK, fontspec, polyglossia and unicode-math can't work on pdfLaTeX, where they stop with an error that
 *  doesn't say what to do; markdown, luacode and luatexja need Lua (on pdfLaTeX markdown would run Lua through shell
 *  escape, which no engine here has). */
export function defaultEngine(files: Map<string, string | Uint8Array>, main: string): 'lualatex' | 'xelatex' | 'pdflatex' {
  const text = files.get(main)
  const named = typeof text === 'string' ? namedEngine(text) : null
  if (named) return named
  // a file that tests the engine works on any of them: what it loads for one (acmart.cls: unicode-math on XeTeX and
  // LuaTeX only) doesn't choose
  const asked = requestedFiles(new Map(usedFiles(files, main).flatMap((p) => {
    const v = files.get(p)
    return v === undefined || (typeof v === 'string' && ENGINE_TEST.test(stripComments(v))) ? [] : [[p, v] as const]
  })))
  if (asked.some((n) => /^(?:markdown|luacode|luatexja(?:-fontspec)?|ltj(?:s?article|book|report))\.(?:cls|sty)$/.test(n))) return 'lualatex'
  return asked.some((n) => /^(?:ctex(?:art|rep|book|beamer)?|xeCJK|fontspec|polyglossia|unicode-math)\.(?:cls|sty)$/.test(n)) ? 'xelatex' : 'pdflatex'
}

/** The one optional bundle this project needs. */
async function levelFor(files: Map<string, string | Uint8Array>): Promise<Level | null> {
  if (await texliveEndpoint()) return null // basic, plus single files from the server
  const have = await bundles()
  if (!have.extra) return have.recommended ? 'recommended' : null
  if (!have.recommended || runnerLevel === 'extra') return 'extra' // extra covers everything recommended has
  const names = await recommendedFiles()
  return names && requestedFiles(files).every((n) => names.has(n)) ? 'recommended' : 'extra'
}

async function getRunner(level: Level | null): Promise<BusyTexRunner> {
  if (runner && runnerLevel === 'recommended' && level === 'extra') { // need the bigger bundle: start over
    runner.then((r) => r.terminate()).catch((e) => quiet('the engine had stopped already', e))
    runner = null
  }
  return (runner ??= (async () => {
    const { BusyTexRunner } = await import('texlyre-busytex')
    const have = await bundles()
    runnerLevel = level
    const r = new BusyTexRunner({
      busytexBasePath: BASE,
      preloadDataPackages: have.basic ? [`${BASE}/texlive-basic.js`] : [], // loaded up front
      catalogDataPackages: level ? [`${BASE}/texlive-${level}.js`] : [], // fetched only if a document needs it
      onDownloadProgress: (p) => progressCb?.({ phase: 'download', ...p }),
    })
    await r.initialize(true)
    // each TeX Live file the engine fetches from the server as TeX reaches it (deploy/patch-busytex.py, "fetch notice")
    const worker = (r as unknown as { worker?: Worker }).worker
    worker?.addEventListener('message', ({ data }) => {
      if (typeof data?.texlive_fetch === 'string') progressCb?.({ phase: 'fetch', file: data.texlive_fetch, files: ++fetches })
      if (typeof data?.texloom_bundle_missing === 'string') bundleMissing(data.texloom_bundle_missing) // (deploy/patch-busytex.py, "bundle unreachable")
    })
    return r
  })().catch((e) => { runner = null; runnerLevel = null; throw e }))
}

const DRIVERS = {
  pdflatex: 'pdftex_bibtex8',
  xelatex: 'xetex_bibtex8_dvipdfmx',
  lualatex: 'luahbtex_bibtex8',
} as const

/** After a failed compile, LaTeX's own .log (and BibTeX's .blg) from the engine's files.
 *  The engine keeps only the last step's log: when biber or BibTeX fails (a missing .bib,
 *  say), that is its output, and LaTeX's log, which names the problem, would be lost. */
async function withTexLog(r: BusyTexRunner, main: string, log: string): Promise<string> {
  try {
    const base = main.replace(/\.tex$/i, '')
    const files = await r.readProjectFiles()
    const text = (ext: string) => {
      const f = files.find((x) => x.path === base + ext)
      return f ? (typeof f.content === 'string' ? f.content : new TextDecoder().decode(f.content)) : ''
    }
    const tex = text('.log'), blg = text('.blg')
    const extra = [tex && !log.includes(tex.slice(0, 200)) ? `TEX LOG (${base}.log):\n${tex}` : '', blg && !log.includes(blg.slice(0, 200)) ? `BIBTEX LOG (${base}.blg):\n${blg}` : '']
    return [log, ...extra].filter(Boolean).join('\n\n======\n\n')
  } catch {
    return log
  }
}

/** Get the engine ready while a project is open, so the first Compile starts sooner. Not where it
 *  would cost a surprise: a metered connection (dom.ts), a first download (about 125 MB) on a slow
 *  connection, or a phone, where memory and data are tighter. */
export async function warmUp(files: Map<string, string | Uint8Array>) {
  try {
    const net = (navigator as any).connection as { effectiveType?: string } | undefined
    if (metered()) return
    if (matchMedia('(pointer: coarse)').matches && Math.min(screen.width, screen.height) < 768) return
    if (!(await browserCompileAvailable())) return
    if (/(^|-)[23]g$/.test(net?.effectiveType ?? '') && !(await engineCached())) return
    await getRunner(await levelFor(files))
  } catch (e) { quiet('the first Compile tries again and says what went wrong', e) }
}

/** The .aux of each document compiled first for another's \externaldocument, kept while what it
 *  was compiled from is unchanged, so editing the main document doesn't compile the others again. */
const auxCache = new Map<string, { key: string; aux: Uint8Array }>()

/** What `doc`'s .aux depends on: every file but `main` (another document can't \input it, as it
 *  has its own \documentclass, and isn't given main's .aux: that cycle is cut), and the settings. */
async function auxKey(files: Map<string, string | Uint8Array>, main: string, doc: string, settings: string): Promise<string> {
  const enc = new TextEncoder(), parts: Uint8Array[] = [enc.encode(`${doc}\0${settings}\0`)]
  for (const [path, v] of [...files].sort(([a], [b]) => (a < b ? -1 : 1))) {
    if (path === main) continue
    const bytes = typeof v === 'string' ? enc.encode(v) : v
    parts.push(enc.encode(`${path}\0${bytes.length}\0`), bytes)
  }
  const all = new Uint8Array(parts.reduce((n, p) => n + p.length, 0))
  let at = 0
  for (const p of parts) { all.set(p, at); at += p.length }
  return hex(await digest('SHA-256', all))
}

export class CompileStopped extends Error {}
/** TeX's engine itself failed (a WebAssembly abort, as a damaged image causes): it was ended, so the next compile starts a new one. */
export class EngineFailed extends Error {}
/** The document needs a TeX Live bundle this browser hasn't downloaded, and it couldn't be fetched now (offline). */
export class BundleUnavailable extends Error {}
type Job = { stopped: boolean; inEngine: boolean; stop: (e: Error) => void }
let job: Job | null = null

/** A bundle the engine fetches as TeX needs it (texlive-recommended.data, say) that couldn't be fetched (offline) fails
 *  in the engine's worker, where nothing catches it: the compile would wait forever. The worker says so (getRunner), and
 *  the compile in progress ends, saying why. */
function bundleMissing(name: string) {
  if (!job) return
  runner?.then((r) => r.terminate()).catch((e) => quiet('the engine had stopped already', e))
  runner = null
  runnerLevel = null
  job.stopped = true
  job.stop(new BundleUnavailable(name))
}

/** Stop the compile in progress. While it's still downloading, the download carries on for next time. */
export function stopBrowserCompile() {
  if (!job) return
  job.stopped = true
  if (job.inEngine) { // TeX can only be stopped by ending its worker; the next compile starts a new one
    runner?.then((r) => r.terminate()).catch((e) => quiet('the engine had stopped already', e))
    runner = null
    runnerLevel = null
  }
  job.stop(new CompileStopped())
}

/** `pdf` is what TeX made, errors or not (TeX goes on past an error, as on a computer); `errors`: whether it had any. */
type CompileResult = { pdf: Uint8Array | null; errors: boolean; log: string; synctex: Uint8Array | null; bbl: string | null }
type CompileOptions = { engine?: string; bib?: string; fresh?: boolean; project?: string }

/** What the last successful compile of a document made (.aux, .toc, .bbl, …), given to the next one with the project:
 *  TeX then usually needs one run instead of three or four, and BibTeX or biber none (deploy/patch-busytex.py, "earlier
 *  files"). Per project, main file, engine and bibliography tool; “Compile from scratch” forgets it. */
const kept = new Map<string, { path: string; content: string | Uint8Array }[]>()
const KEPT_MAX = 32 * 1024 * 1024 // more than this (pictures a package wrote out, say) isn't kept
const NOT_KEPT = /\.(pdf|log|synctex|synctex\.gz|xdv|dvi|blg|ilg|fls)$/i // results, and logs TeX doesn't read back

// The engine handles one call at a time: each one replaces its worker's message handler, so a
// second call while one runs takes the first's result and leaves it waiting until busytex gives
// up (3 minutes). Calls are queued here, whatever asks for them.
let engineQueue: Promise<unknown> = Promise.resolve()

export function compileInBrowser(
  files: Map<string, string | Uint8Array>,
  main: string,
  opts: CompileOptions = {},
  onProgress?: (p: Progress) => void,
): Promise<CompileResult> {
  const mine: Job = { stopped: false, inEngine: false, stop: () => {} }
  const stopped = new Promise<never>((_, reject) => { mine.stop = reject })
  const run = engineQueue.then(() => {
    if (mine.stopped) throw new CompileStopped()
    job = mine
    return compiling(mine, files, main, opts, onProgress)
  })
  const done = Promise.race([run, stopped]).finally(() => { if (job === mine) job = null })
  engineQueue = done.catch((e) => quiet('a stopped compile: it reports itself, the queue only waits for it', e)) // stopped, it ends here at once (its engine is ended too: see stopBrowserCompile)
  return done
}

async function compiling(
  mine: Job,
  files: Map<string, string | Uint8Array>,
  main: string,
  opts: CompileOptions,
  onProgress?: (p: Progress) => void,
): Promise<CompileResult> {
  progressCb = onProgress
  fetches = 0
  try {
    const r = await getRunner(await levelFor(files))
    if (mine.stopped) throw new CompileStopped()
    const driver = DRIVERS[(opts.engine ?? 'pdflatex') as keyof typeof DRIVERS] ?? DRIVERS.pdflatex
    const notes: string[] = []
    const eps = await epsFigures(files, main) // EPS figures as epstopdf would make them (eps.ts)
    if (mine.stopped) throw new CompileStopped()
    if (eps.pdfs.size) files = new Map([...files, ...eps.pdfs])
    notes.push(...eps.notes)
    mine.inEngine = true
    onProgress?.({ phase: 'compile' })
    // what the document uses decides (a project can hold several, one per venue, each with its own bibliography)
    const all = usedFiles(files, main).map((p) => files.get(p)).filter((v): v is string => typeof v === 'string').join('\n')
    let biber = false, bibtex = false
    const bib = opts.bib ?? 'auto'
    if (bib === 'auto') {
      const biblatex = usesBiblatex(all), text = stripComments(all)
      biber = biblatex && !/backend\s*=\s*bibtex/.test(text)
      bibtex = !biber && (biblatex || /\\bibliography\s*\{/.test(text)) // biblatex's backend=bibtex: \addbibresource
    } else {
      biber = bib === 'biber'
      bibtex = bib === 'bibtex'
    }
    if (bibtex) { // \bibliography{refs.bib}, which bibtex8 reads as refs.bib.bib (texscan.ts)
      const copies = bibCopies(all, files.keys())
      if (copies.size) files = new Map([...files, ...[...copies].map(([copy, of]) => [copy, files.get(of)!] as const)])
    }
    const makeindex = /\\makeindex\b/.test(all)
    const remote = (await texliveEndpoint()) ?? undefined
    const texts = new Map([...files].filter((e): e is [string, string] => typeof e[1] === 'string'))
    // Documents this one takes labels from (\externaldocument) first, each with the .aux files it reads.
    const auxes = new Map<string, Uint8Array>()
    const input = (doc: string) => {
      const out = new Map(files)
      for (const { aux, tex } of externalDocuments(texts, doc)) { const a = auxes.get(tex); if (a) out.set(aux, a) }
      return [...out].map(([path, content]) => ({ path, content }))
    }
    const keptKey = `${opts.project ?? ''}\0${main}\0${driver} ${bibtex} ${biber}`
    if (opts.fresh) { kept.delete(keptKey); auxCache.clear() }
    for (const doc of compileOrder(texts, main)) {
      const key = await auxKey(files, main, doc, `${driver} ${bibtex} ${biber}`)
      let aux = auxCache.get(doc)?.key === key ? auxCache.get(doc)!.aux : null
      if (!aux) {
        const res = await r.compile(input(doc), doc, bibtex, biber, makeindex, true, 'silent', driver, null, remote)
        if (mine.stopped) throw new CompileStopped()
        const out = (await r.readProjectFiles()).find((f) => f.path === doc.replace(/\.tex$/i, '.aux'))
        aux = out ? (typeof out.content === 'string' ? new TextEncoder().encode(out.content) : out.content) : null
        if (aux && res.success) auxCache.set(doc, { key, aux })
        if (!res.success) notes.push(`texloom: ${doc}, which ${main} takes labels from (\\externaldocument), has errors: compile it on its own to see them.`)
      }
      if (aux) auxes.set(doc, aux)
    }
    const earlier = (kept.get(keptKey) ?? []).filter((f) => !files.has(f.path))
    const rerun = { kept: earlier.map((f) => f.path) } as unknown as boolean // (the engine's patch reads it; unpatched, it is just true)
    const res = await r.compile([...input(main), ...earlier], main, bibtex, biber, makeindex, rerun, 'silent', driver, null, remote)
    if (mine.stopped) throw new CompileStopped()
    const made = await r.readProjectFiles()
    if (res.success && res.pdf) {
      const keep = made.filter((f) => !files.has(f.path) && !NOT_KEPT.test(f.path))
      if (keep.reduce((n, f) => n + f.content.length, 0) <= KEPT_MAX) kept.set(keptKey, keep)
      else kept.delete(keptKey)
    }
    let log = res.log ?? ''
    if (!res.success) log = await withTexLog(r, main, log)
    // a font only Metafont can draw (bbm): the server draws it for pdfLaTeX and XeLaTeX, but this engine's LuaTeX aborts
    // on bitmap fonts, so it isn't given one (deploy/patch-busytex.py, "bitmap fonts")
    const bitmap = /font 3_([A-Za-z0-9_+-]+) at \d+ not found/.exec(log)
    if (bitmap) notes.push(`texloom: the font ${bitmap[1]} exists only as Metafont sources, which LuaLaTeX can't use in the browser: compile with pdfLaTeX or XeLaTeX, or on a computer.`)
    // REVTeX 4.2f expands the 2026 longtable's cell ends in an \edef: TeX Live 2026 itself, not the browser
    if (/^! Incomplete \\iffalse/m.test(log) && /revtex4-2\.cls/.test(log) && /longtable\.sty/.test(log))
      notes.push('texloom: REVTeX 4.2 and longtable don’t work together in TeX Live 2026, which compiles here (TeX Live 2025 and older are fine): "Incomplete \\iffalse" at \\begin{document}. Until REVTeX is updated, use table* with tabular in place of longtable.')
    if (notes.length) log = `${notes.join('\n')}\n\n${log}`
    let bbl: string | null = null // the compiled bibliography, which a submission needs (submission.ts)
    if (bibtex || biber) {
      const f = made.find((f) => f.path === main.replace(/\.tex$/i, '.bbl'))
      if (f) bbl = typeof f.content === 'string' ? f.content : new TextDecoder().decode(f.content)
    }
    return { pdf: res.pdf?.length ? res.pdf : null, errors: !res.success, log, synctex: res.pdf?.length ? res.synctex ?? null : null, bbl }
  } catch (e) {
    if (e instanceof CompileStopped || mine.stopped || !mine.inEngine) throw e
    // after an abort the engine's memory is left broken: every later compile would fail ("Assertion failed: mitem == NULL")
    runner?.then((r) => r.terminate()).catch((x) => quiet('the engine had stopped already', x))
    runner = null
    runnerLevel = null
    throw new EngineFailed(e instanceof Error ? e.message : String(e))
  } finally {
    if (progressCb === onProgress) progressCb = undefined // a stopped compile may end after a new one began
  }
}
