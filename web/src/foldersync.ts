// Keep a folder on this computer in sync from the browser itself (Chrome, Edge and
// other Chromium browsers: the File System Access API), with nothing to install.
// Works while the tab is open; the texloom helper does the same without a browser.
import type { Replica } from './replica'
import { cleanPath, isText, mainFile, movePath, putBinary, putText } from './projectfiles'
import { applyText, merge3 } from './diff'
import { addedProgramLines, latexOutput, type ProgramLine } from './texscan'
import { tn, t, locale } from './i18n'
import { quiet } from './quiet'
import { digest, hex } from './bytes'
import { openDb, req } from './idb'

const DB = 'texloom-folders'
const SKIP_DIRS = new Set(['.texloom', '.git', '.svn', 'node_modules', '__pycache__', '.idea', '.vscode'])
// copies a file-sync service makes when a file changed on two computers at once (Dropbox's
// "x (Ann's conflicted copy 2026-11-20).tex", Syncthing's "x.sync-conflict-…"): never shared, left
// for a person to merge (as CONFLICT_COPY in texloom/folderrules.py)
export const CONFLICT_COPY = / \([^()/]*conflicted copy[^()/]*\)|\.sync-conflict-\d{8}-\d{6}/i
// Build output and editor droppings: never synced. Same list as IGNORE_* in texloom/folderrules.py.
export const BUILD = latexOutput('|bbl|idx|ilg|ind|swp|swx|tmp|texloom-tmp', String.raw`|~$|(^|\/)\.#|(^|\/)\.DS_Store$|(^|\/)Thumbs\.db$`)
const MAX = 50 * 1024 * 1024
const SETTLE = 200, SETTLE_DOUBT = 2000, SETTLE_BIG = 1000, BIG = 1_000_000 // ms a changed file must stay unchanged before it's read; for one that became empty or went missing; for a big one (settleFor below)
/** How long (ms) a file must stay unchanged before it's read, given its size and how many times in a
 *  row it was found still changing: each time doubles the wait, up to SETTLE_DOUBT. Same rule as
 *  settle_for in texloom/folder.py; scripts/folder-rules.json checks both. */
export const settleFor = (size: number, times: number) => Math.min(SETTLE_DOUBT, Math.max(SETTLE * 2 ** times, size >= BIG ? SETTLE_BIG : 0))
/** A project text as its file holds it: \r\n line endings if it had them (as on_disk in texloom/folderrules.py). */
export const onDisk = (text: string, windows: boolean) => new TextEncoder().encode(windows ? text.replace(/\r?\n/g, '\r\n') : text)
const sameBytes = (a: Uint8Array | null, b: Uint8Array) => !!a && a.length === b.length && a.every((x, i) => x === b[i])

type Known = Record<string, { h: string; m: number; z: number; c?: boolean }> // c: the file on disk ends lines with \r\n

/** Whether text ends its lines with \r\n (saved on Windows): kept that way on disk, though the project has \n. */
export function crlf(d: Uint8Array): boolean {
  const i = d.indexOf(10)
  return i > 0 && d[i - 1] === 13
}
type Dir = FileSystemDirectoryHandle

export const folderSyncSupported = () => 'showDirectoryPicker' in window

/** What's kept in this browser under `key` (value undefined: read it; null: forget it). */
async function kv<T>(key: string, value?: T | null): Promise<T | undefined> {
  const st = (await openDb(DB, 1, (d) => d.createObjectStore('kv'))).transaction('kv', value === undefined ? 'readonly' : 'readwrite').objectStore('kv')
  const got = await req((value === undefined ? st.get(key) : value === null ? st.delete(key) : st.put(value, key)) as IDBRequest)
  return value === undefined ? got as T | undefined : undefined
}

async function sha(data: Uint8Array): Promise<string> {
  return hex((await digest('SHA-256', data)).subarray(0, 16))
}

/** Whether a file at this path in the folder is one of the project's files: not in a tools' folder
 *  or any dot folder, not LaTeX's working files or editors' droppings, not a file-sync service's
 *  conflicted copy, not the compiled PDF of `main`, and a path the project accepts. Same rule as
 *  synced_file in texloom/folderrules.py; scripts/folder-rules.json checks both. */
export function syncedPath(rel: string, main: string | null): boolean {
  const parts = rel.split('/'), name = parts[parts.length - 1]
  if (parts.slice(0, -1).some((d) => SKIP_DIRS.has(d) || d.startsWith('.'))) return false
  if (BUILD.test(rel) || CONFLICT_COPY.test(name) || cleanPath(rel) !== rel) return false
  return !main || rel !== main.replace(/\.tex$/, '.pdf')
}

/** Files renamed or moved: of the files gone from the folder (path -> the content's hash, as last
 *  synced) and those new in it (path -> hash), which new one each gone one became: new path -> old
 *  path. The same content moved, the same name first (a folder renamed), else the first by path;
 *  each gone file goes to one new one, taken in order of path. Same rule as pick_moves in
 *  texloom/folderrules.py; scripts/folder-rules.json checks both. */
export function pickMoves(gone: Record<string, string>, fresh: Record<string, string>): Record<string, string> {
  const name = (x: string) => x.slice(x.lastIndexOf('/') + 1)
  const byPath = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0)
  const left = Object.keys(gone).sort(byPath)
  const out: Record<string, string> = {}
  for (const p of Object.keys(fresh).sort(byPath)) {
    const same = left.filter((g) => gone[g] === fresh[p])
    if (!same.length) continue
    const from = same.find((g) => name(g) === name(p)) ?? same[0]
    left.splice(left.indexOf(from), 1)
    out[p] = from
  }
  return out
}

async function walk(dir: Dir, prefix = '', out = new Map<string, FileSystemFileHandle>(), dirs?: Set<string>) {
  for await (const [name, handle] of (dir as any).entries() as AsyncIterable<[string, FileSystemHandle]>) {
    const rel = prefix + name
    if (handle.kind === 'directory') {
      if (SKIP_DIRS.has(name) || name.startsWith('.')) continue
      dirs?.add(rel)
      await walk(handle as Dir, rel + '/', out, dirs)
    }
    else if (syncedPath(rel, null)) out.set(rel, handle as FileSystemFileHandle)
  }
  return out
}

async function fileHandle(root: Dir, rel: string, create: boolean): Promise<FileSystemFileHandle | null> {
  const parts = rel.split('/')
  let d = root
  try {
    for (const p of parts.slice(0, -1)) d = await d.getDirectoryHandle(p, { create })
    return await d.getFileHandle(parts[parts.length - 1], { create })
  } catch { return null }
}

/** Files in a folder that sync would pick up (to warn before importing an unrelated folder). */
export async function folderFiles(dir: Dir): Promise<string[]> {
  return [...(await walk(dir)).keys()]
}

/** What a folder sync stops to ask (FolderSync's `ask`): the folder isn't the one linked (deleted, and a
 *  new one made in its place: a sync would take every file missing from it for deleted), or every file
 *  synced with it is gone at once (deleted, or the folder emptied). */
export type FolderQuestion = { name: string } & ({ kind: 'replaced' } | { kind: 'emptied'; n: number })

/** The hidden folder of link records: one file per browser linking this folder, named by its link's
 *  id. A folder made where a linked one was has none, so it isn't taken for that one. (Not `.texloom`,
 *  which says the app syncs the folder: see round below.) */
export const LINK_DIR = '.texloom-browser'

export interface FolderSync {
  name: string; stop(): void; status: () => string; onChange: (() => void) | null
  /** Lines that ask to run programs, newly written into the folder (from collaborators). */
  onPrograms: ((lines: ProgramLine[]) => void) | null
}

/** Start syncing `root` with the project. Disk wins for files changed on both sides. `ask` answers a
 *  FolderQuestion: true carries on (a replaced folder linked afresh; an emptied one's files deleted
 *  from the project), false stops the sync with nothing changed. */
export async function startFolderSync(r: Replica, root: Dir, ask: (q: FolderQuestion) => Promise<boolean> = async () => false): Promise<FolderSync> {
  const KEY = `known.${r.keys.project}`
  const DKEY = `dirs.known.${r.keys.project}`
  const RKEY = `recent.${r.keys.project}` // the versions recently on disk, and who wrote the latest
  const LKEY = `link.${r.keys.project}` // the id of this browser's link record in the folder
  // What was in sync is remembered for the folder last linked. For any other folder, start
  // afresh: otherwise every project file missing from it would count as deleted on disk.
  const prev = await savedFolder(r.keys.project)
  const same = !!prev && (await (prev as any).isSameEntry(root).catch(() => false))
  const known: Known = (same && (await kv<Known>(KEY))) || {}
  const knownDirs = new Set<string>((same && (await kv<string[]>(DKEY))) || []) // folders mirrored both ways
  let linkId = same ? (await kv<string>(LKEY)) ?? null : null
  let emptiedSince = 0, emptyOk = false // every synced file gone from the folder: since when; deleting them was agreed
  let busy = false, stopped = false, last = '', errors = 0
  // Text files: the text last synced with disk (the base of a three-way merge), and the hashes
  // of versions recently written or read here. An older one reappearing on disk is a replay
  // (an editor saving or reloading a stale copy), not an edit. Same rules as texloom/folder.py.
  // Only when the latest was written here by the sync (others' changes) can an older version be a
  // stale copy coming back; when it was a save in the folder, going back is that editor's undo.
  const base = new Map<string, string>(), recent = new Map<string, string[]>(), wroteLast = new Map<string, boolean>()
  // kept with the folder's other records: a page closed and opened again still knows an older copy
  // coming back for what it is (without them it read as an edit, undoing what the sync last wrote)
  if (same) {
    const kept = await kv<{ recent: Record<string, string[]>; wrote: Record<string, boolean> }>(RKEY).catch((e) => quiet('the versions recently on disk not kept: an older copy coming back reads as an edit', e))
    for (const [p, hs] of Object.entries(kept?.recent ?? {})) if (known[p] && Array.isArray(hs)) recent.set(p, hs.filter((h) => typeof h === 'string').slice(-30))
    for (const [p, w] of Object.entries(kept?.wrote ?? {})) if (known[p] && typeof w === 'boolean') wroteLast.set(p, w)
  }
  // Each text file's last-synced text is kept in this browser's storage too, with the hash noted for
  // the file (base is what the file holds): reopening the page needs it to merge a save made while it
  // was closed. Without it the save replaced the project's text, undoing changes the file never got.
  const BKEY = (p: string) => `base.${r.keys.project}.${p}`
  const savedBase = new Map<string, string>() // path -> hash of the base kept in storage
  if (same) {
    for (const p of Object.keys(known)) {
      const b = await kv<{ h: string; t: string }>(BKEY(p)).catch((e) => quiet('a file’s last synced copy not kept: the next change is merged as a whole', e))
      if (b && b.h === known[p].h) { base.set(p, b.t); savedBase.set(p, b.h) }
    }
  }
  let rewrite = false
  const remember = (p: string, h: string, wrote?: boolean) => {
    const seen = (recent.get(p) ?? []).filter((x) => x !== h)
    seen.push(h); recent.set(p, seen.slice(-30))
    if (wrote !== undefined) wroteLast.set(p, wrote)
  }
  const stale = (p: string, h: string) => !!wroteLast.get(p) && (recent.get(p) ?? []).slice(0, -1).includes(h)
  // A changed file is read only once it has stopped changing: a read halfway through a save (some
  // editors empty a file, then write it) or through copying a big file in would share a cut-off
  // file, for text its missing end as deleted. Same rules as _settle in texloom/folder.py.
  // A big file, or one found still changing, must stay unchanged for longer: copying one in can
  // pause for a moment, on a slow or busy disk for more than SETTLE. Each time a file is found still
  // changing doubles the wait, up to SETTLE_DOUBT (settle_for in texloom/folder.py).
  const seen = new Map<string, { m: number; z: number; at: number; n: number }>() // changes noticed, not yet read; n: times in a row
  const missing = new Map<string, number>() // known files gone from the folder: since when
  const unread = new Set<string>() // written here, then changed by someone else: read before writing again
  let soon: ReturnType<typeof setTimeout> | undefined
  const lookAgain = (ms: number) => { clearTimeout(soon); soon = setTimeout(() => round('in'), ms) }
  const settled = (p: string, f: File): boolean => {
    const was = seen.get(p), now = Date.now()
    const changed = !was || was.m !== f.lastModified || was.z !== f.size
    const n = !was ? 0 : changed ? was.n + 1 : was.n
    const wait = f.size === 0 && (known[p]?.z ?? 0) > 0 ? SETTLE_DOUBT : settleFor(f.size, n) // emptied: rarely meant
    if (changed) { seen.set(p, { m: f.lastModified, z: f.size, at: now, n }); lookAgain(wait + 50); return false }
    if (now - was.at < wait) { lookAgain(wait - (now - was.at) + 50); return false }
    seen.delete(p)
    return true
  }
  /** A file's bytes, or null if it changed while being read (the browser refuses then): look again shortly. */
  const bytes = async (f: File): Promise<Uint8Array | null> => {
    try { return new Uint8Array(await f.arrayBuffer()) } catch { lookAgain(SETTLE + 50); return null }
  }
  const saveBases = async () => {
    for (const [p, t] of base) {
      const h = known[p]?.h
      if (!h || savedBase.get(p) === h) continue
      await kv(BKEY(p), { h, t }); savedBase.set(p, h)
    }
    for (const p of [...savedBase.keys()]) if (!known[p]) { await kv(BKEY(p), null); savedBase.delete(p) }
  }
  const save = () => Promise.all([kv(KEY, known), kv(DKEY, [...knownDirs]), saveBases(),
    kv(RKEY, { recent: Object.fromEntries([...recent].filter(([p]) => known[p])), wrote: Object.fromEntries([...wroteLast].filter(([p]) => known[p])) })]).catch((e) => quiet('browser storage unavailable: the folder’s records stay in memory', e))
  const sync: FolderSync = { name: root.name, stop, status: () => last, onChange: null, onPrograms: null }
  const note = (s: string) => { last = s; sync.onChange?.() }

  let owed = false // a write failed (the file open in another program): the poll tries again
  async function writeOut() {
    owed = false
    let n = 0
    const want = new Set<string>(), programs: ProgramLine[] = []
    for (const [p, yt] of r.files) {
      if (cleanPath(p) !== p || BUILD.test(p)) continue
      want.add(p)
      if (unread.has(p)) continue // an editor's save is there: it's read first
      const text = yt.toString(), data = onDisk(text, !!known[p]?.c)
      const h = await sha(data)
      if (known[p]?.h === h) { base.set(p, text); continue } // what disk holds, as the project has it
      if (await unreadNow(p)) continue
      const prev = await readText(p)
      let wrote = false
      try { wrote = await put(p, data, h, text) } catch { owed = true /* refused (open in another program): the poll tries again */ }
      if (wrote) { n++; programs.push(...addedProgramLines(p, prev, text)) }
    }
    if (programs.length) sync.onPrograms?.(programs)
    for (const [p, b] of r.bin) {
      if (cleanPath(p) !== p || BUILD.test(p) || !b?.h) continue
      want.add(p)
      if (unread.has(p)) continue
      if (known[p]?.h === b.h) continue
      if (await unreadNow(p)) continue
      try { if (await put(p, await r.getBlob(b.h), b.h)) n++ } catch { owed = true /* not fetched yet, or refused: next round */ }
    }
    const dirs = new Set([...r.dirs.keys()])
    for (const d of dirs) { // explicit (possibly empty) folders
      if (!knownDirs.has(d) && cleanPath(d) === d) {
        try { let h = root; for (const x of d.split('/')) h = await h.getDirectoryHandle(x, { create: true }); knownDirs.add(d); n++ } catch (e) { quiet('a folder that can’t be made here (a name the system refuses, or no permission)', e) }
      }
    }
    for (const d of [...knownDirs].filter((x) => !dirs.has(x)).sort((a, b) => b.length - a.length)) { // deleted remotely
      knownDirs.delete(d); n++
      try {
        const parts = d.split('/')
        let h = root
        for (const x of parts.slice(0, -1)) h = await h.getDirectoryHandle(x)
        const sub = await h.getDirectoryHandle(parts[parts.length - 1])
        let empty = true
        for await (const _ of (sub as any).keys()) { empty = false; break }
        if (empty) await h.removeEntry(parts[parts.length - 1])
      } catch (e) { quiet('a folder gone already, or not empty: left as it is', e) }
    }
    for (const p of Object.keys(known)) {
      if (want.has(p)) continue
      const parts = p.split('/')
      try {
        let d = root
        for (const x of parts.slice(0, -1)) d = await d.getDirectoryHandle(x)
        await d.removeEntry(parts[parts.length - 1])
      } catch (e) { quiet('a file gone from the folder already', e) }
      delete known[p]; n++
    }
    if (n) { await save(); note(tn(n, '↓ {{n}} file · {{time}}', '↓ {{n}} files · {{time}}', { time: new Date().toLocaleTimeString(locale) })) }
  }

  /** The file changed in the folder since the sync last saw it (a save not read yet, or still being
   *  written): it's read first, and written once its changes are in. Writing over it would lose that
   *  save: changes arriving from others start a write 300 ms later, before the next look at the folder. */
  async function unreadNow(p: string): Promise<boolean> {
    const fh = await fileHandle(root, p, false)
    if (!fh) return false
    let f: File
    try { f = await fh.getFile() } catch { return false }
    const k = known[p]
    if (k && k.m === f.lastModified && k.z === f.size) return false
    unread.add(p); lookAgain(SETTLE + 50)
    return true
  }

  /** A file's current text in the folder, or null. */
  async function readText(p: string): Promise<string | null> {
    const fh = await fileHandle(root, p, false)
    try { return fh ? await (await fh.getFile()).text() : null } catch { return null }
  }

  /** Write a file. `text`: a project text's content, noted as what the file holds once it's there
   *  (not before: while a write fails, or an editor's save replaces it, the file holds something
   *  else, and a save made there must be merged against that, or the unwritten edit looks deleted). */
  async function put(p: string, data: Uint8Array, h: string, text?: string): Promise<boolean> {
    const fh = await fileHandle(root, p, true)
    if (!fh) return false
    const w = await fh.createWritable()
    await w.write(data as BufferSource); await w.close()
    const f = await fh.getFile()
    // An editor saving just now would be taken for this write, and its save never shared: what's
    // there is checked first (up to 1 MB; bigger files by size).
    const back = f.size === data.length && (data.length > 1 << 20 || sameBytes(await bytes(f), data))
    if (back) { known[p] = { h, m: f.lastModified, z: f.size, c: crlf(data) }; remember(p, h, true); if (text !== undefined) base.set(p, text) }
    else { unread.add(p); lookAgain(SETTLE + 50) }
    return true
  }

  /** Take the folder's changes into the project. False if the sync stopped (asked about an emptied folder). */
  async function ingest(): Promise<boolean> {
    if (!r.keys.writable) return true
    const diskDirs = new Set<string>()
    const disk = await walk(root, '', new Map(), diskDirs)
    let n = 0
    // Every file synced with the folder gone from it at once (the folder emptied, or deleted and made
    // again by a program that copies hidden folders too): asked before deleting them all from the project.
    const all = Object.keys(known), mainPdf = mainFile(r)?.replace(/\.tex$/, '.pdf')
    if (all.length && !all.some((p) => disk.has(p)) && ![...disk.keys()].some((p) => p !== mainPdf) && !emptyOk) {
      emptiedSince ||= Date.now()
      if (Date.now() - emptiedSince < SETTLE_DOUBT) { lookAgain(SETTLE_DOUBT - (Date.now() - emptiedSince) + 50); return true }
      if (!(await ask({ kind: 'emptied', n: all.length, name: root.name }))) { note(t('stopped: the folder’s files are gone')); stop(); return false }
      emptyOk = true
    } else {
      emptiedSince = 0
      if (!all.length || all.some((p) => disk.has(p))) emptyOk = false // asked again next time
    }
    const addDirs = [...diskDirs].filter((d) => cleanPath(d) === d && !knownDirs.has(d) && !r.dirs.has(d))
    const goneDirs = [...knownDirs].filter((d) => !diskDirs.has(d))
    if (addDirs.length || goneDirs.length) {
      r.doc.transact(() => {
        for (const d of addDirs) r.dirs.set(d, true)
        for (const d of goneDirs) for (const k of [...r.dirs.keys()]) if (k === d || k.startsWith(d + '/')) r.dirs.delete(k)
      })
      for (const d of addDirs) knownDirs.add(d)
      for (const d of goneDirs) knownDirs.delete(d)
      n += addDirs.length + goneDirs.length
    }
    for (const d of diskDirs) if (r.dirs.has(d)) knownDirs.add(d)
    const main = mainFile(r)
    const ownPdf = main ? main.replace(/\.tex$/, '.pdf') : null // compiled on this computer: output, not source
    // Renamed or moved in the folder: a file gone from it whose last synced content is now in a
    // file the project doesn't have yet has moved there. It moves as renaming here does
    // (movePath), so comments and suggestions on it follow. Same rule as pick_moves in texloom/folderrules.py.
    const gone = Object.keys(known).filter((p) => !disk.has(p))
    if (gone.length) {
      const sizes = new Set(gone.map((g) => known[g].z))
      const fresh = new Map<string, { h: string; f: File; data: Uint8Array; text: string | null }>()
      for (const [p, fh] of disk) {
        if (cleanPath(p) !== p || known[p] || r.files.has(p) || r.bin.has(p) || p === ownPdf) continue
        const f = await fh.getFile()
        if (!sizes.has(f.size) || !settled(p, f)) continue
        const data = await bytes(f)
        if (!data) continue
        const text = isText(p, data)
        fresh.set(p, { h: text !== null ? await sha(data) : await r.keys.blobId(data), f, data, text })
      }
      const moved = pickMoves(Object.fromEntries(gone.map((g) => [g, known[g].h])), Object.fromEntries([...fresh].map(([p, x]) => [p, x.h])))
      for (const [p, from] of Object.entries(moved)) {
        const { h, f, data, text } = fresh.get(p)!
        movePath(r, from, p)
        if (base.has(from)) { base.set(p, base.get(from)!); base.delete(from) }
        delete known[from]; missing.delete(from)
        known[p] = { h, m: f.lastModified, z: f.size, c: crlf(data) }; remember(p, h); n++
        if (text !== null && r.files.get(p)?.toString() !== text) rewrite = true // collaborators changed it since
      }
    }
    for (const [p, fh] of disk) {
      const path = cleanPath(p)
      if (!path || path === ownPdf) continue
      const f = await fh.getFile()
      const k = known[path]
      if (k && k.m === f.lastModified && k.z === f.size) { seen.delete(path); continue }
      if (f.size > MAX) continue
      if (!settled(path, f)) continue
      const data = await bytes(f)
      if (!data) continue
      unread.delete(path)
      const text = isText(path, data)
      const h = text !== null ? await sha(data) : await r.keys.blobId(data)
      if (k?.h === h) { // saved back to what it held (an edit and its undo, say): nothing to read in
        known[path] = { h, m: f.lastModified, z: f.size, c: crlf(data) }
        if (text !== null) base.set(path, text)
        // but a write held back while that save was unread (unreadNow) is still owed: the project
        // may have changed meanwhile (typed here, or from collaborators), and nothing else would write it
        if (text !== null ? r.files.get(path)?.toString() !== text : r.bin.get(path)?.h !== h) rewrite = true
        continue
      }
      if (text !== null && data.length && stale(path, h)) { // (an empty file is an editor halfway through saving)
        // an older version came back: not an edit (it would undo collaborators' changes)
        console.warn(`${path}: an older version reappeared in the folder; keeping the project's text`)
        if (known[path]) known[path] = { ...known[path], h: '', m: f.lastModified, z: f.size } // written again; its line endings stay as noted, not the copy's
        rewrite = true
        continue
      }
      if (text !== null) {
        r.doc.transact(() => {
          const yt = r.files.get(path)
          if (!yt || r.bin.has(path)) { putText(r, path, text); base.set(path, text); return }
          // only what changed on disk since it was last synced, on top of collaborators' changes
          const cur = yt.toString(), b = base.get(path)
          const merged = b !== undefined ? merge3(b, cur, text) : text
          applyText(yt, cur, merged)
          base.set(path, text) // what the file holds; the merged text once it's written there (put)
          if (merged !== text) rewrite = true // the file lacks collaborators' changes
        })
      } else { const id = await r.putBlob(data); r.doc.transact(() => putBinary(r, path, id, data.length)) }
      known[path] = { h, m: f.lastModified, z: f.size, c: crlf(data) }; remember(path, h, false); n++
    }
    for (const p of Object.keys(known)) {
      if (disk.has(p)) { missing.delete(p); continue }
      // gone for a moment while an editor saves (some delete and write again): not deleted yet
      const since = missing.get(p) ?? Date.now()
      missing.set(p, since)
      if (Date.now() - since < SETTLE_DOUBT) { lookAgain(SETTLE_DOUBT - (Date.now() - since) + 50); continue }
      r.doc.transact(() => { r.files.delete(p); r.bin.delete(p) }) // deleted on disk
      delete known[p]; missing.delete(p); n++
    }
    if (n) { await save(); note(tn(n, '↑ {{n}} file · {{time}}', '↑ {{n}} files · {{time}}', { time: new Date().toLocaleTimeString(locale) })) }
    if (rewrite) { rewrite = false; await writeOut() }
    return true
  }

  /** Whether the folder is the one linked: it has this browser's link record. One linked before link
   *  records has none yet: it gets one if most files synced with it are still there. A record is
   *  written when a folder is first linked. Throws if the folder itself is gone. */
  async function isLinked(): Promise<boolean> {
    if (linkId) {
      const id = linkId
      if (await root.getDirectoryHandle(LINK_DIR).then((d) => d.getFileHandle(id)).then(() => true, () => false)) return true
      for await (const _ of (root as any).keys()) break // throws if the folder itself is gone
      return false
    }
    const all = Object.keys(known)
    if (all.length) {
      const disk = await walk(root)
      if (all.filter((p) => disk.has(p)).length * 2 < all.length) return false
    }
    await writeLinkRecord()
    return true
  }
  async function writeLinkRecord() {
    const id = crypto.randomUUID()
    const d = await root.getDirectoryHandle(LINK_DIR, { create: true })
    const w = await (await d.getFileHandle(id, { create: true })).createWritable()
    await w.write(`A browser keeps this folder in sync with a TeXLoom project. This file tells it that this is the folder it linked.\n`); await w.close()
    linkId = id; await kv(LKEY, id)
  }
  /** Start again as for a folder just linked: nothing taken for deleted, the project's files written in. */
  async function forgetFolder() {
    for (const p of Object.keys(known)) delete known[p]
    knownDirs.clear(); base.clear(); recent.clear(); wroteLast.clear(); seen.clear(); missing.clear(); unread.clear()
    await save()
  }

  async function round(dir: 'in' | 'out' | 'both') {
    if (busy || stopped) return
    busy = true
    try {
      // A texloom helper (the app, `texloom run`) keeps this folder in sync too: two syncs on
      // one folder each take the other's writes for edits, duplicating text. Leave it to the helper.
      if (await root.getDirectoryHandle('.texloom').then(() => true, () => false)) {
        note(t('stopped: the TeXLoom app (or texloom helper) already syncs this folder'))
        stop()
        return
      }
      if (!(await isLinked())) {
        if (!(await ask({ kind: 'replaced', name: root.name }))) { note(t('stopped: not the folder that was linked')); stop(); return }
        await forgetFolder(); await writeLinkRecord()
      }
      if (dir !== 'out' && !(await ingest())) return
      if (dir !== 'in') await writeOut()
      errors = 0
    } catch (e) {
      // the folder deleted or moved (or its disk gone): nothing to try again
      if ((e as Error)?.name === 'NotFoundError') { note(t('stopped: the folder is gone (deleted or moved)')); stop() }
      else if (++errors >= 3) { note(t('stopped: {{error}}', { error: e })); stop() }
    } finally { busy = false }
  }

  let outTimer: ReturnType<typeof setTimeout> | undefined
  const onDoc = (_e: unknown, tr: { local: boolean }) => { clearTimeout(outTimer); outTimer = setTimeout(() => round('out'), tr?.local ? 1200 : 300) }
  r.files.observeDeep(onDoc as any); r.bin.observe(onDoc as any); r.dirs.observe(onDoc as any)
  const poll = setInterval(() => { if (document.visibilityState === 'visible') round(owed ? 'both' : 'in') }, 2000)
  function stop() {
    stopped = true
    clearInterval(poll); clearTimeout(outTimer); clearTimeout(soon)
    r.files.unobserveDeep(onDoc as any); r.bin.unobserve(onDoc as any); r.dirs.unobserve(onDoc as any)
  }
  await round('both')
  if (!last) note(t('in sync'))
  return sync
}

// ---- remembering the folder across visits --------------------------------------------------
export async function savedFolder(project: string): Promise<Dir | undefined> {
  try { return await kv<Dir>(`dir.${project}`) } catch { return undefined }
}

export async function rememberFolder(project: string, dir: Dir | null) {
  await kv(`dir.${project}`, dir)
  if (!dir) { await kv(`known.${project}`, null); await kv(`dirs.known.${project}`, null); await kv(`link.${project}`, null) }
}

/** Permission to use a remembered folder: 'granted', or 'prompt' (needs a click). */
export async function folderPermission(dir: Dir, ask: boolean): Promise<PermissionState> {
  const opts = { mode: 'readwrite' } as const
  const h = dir as any
  let s: PermissionState = await h.queryPermission(opts)
  if (s !== 'granted' && ask) s = await h.requestPermission(opts)
  return s
}

export async function pickFolder(): Promise<Dir | null> {
  try { return await (window as any).showDirectoryPicker({ mode: 'readwrite', id: 'texloom' }) } catch { return null }
}
