// Project file and folder operations on the shared Yjs document, plus zip export.
// Folders are implied by file paths ("sections/intro.tex"); the `dirs` map records
// explicit folders so that empty ones exist too.
import * as Y from 'yjs'
import { zipSync, type Zippable } from 'fflate'
import type { Replica } from './replica'
import { setText } from './diff'
import { t, tn } from './i18n'
import { flushSuggestions } from './suggestmode'
import { lf } from './lineends'

export const IMAGE_RE = /\.(png|jpe?g|gif|svg|webp|pdf|eps|ps|bmp|tiff?)$/i

// Keep in sync with safe_rel() in texloom/folder.py.
// Files TeX tools read as configuration or run (latexmk runs latexmkrc as Perl), and folders
// whose contents tools act on (.git hooks/config, editor settings): never part of a project,
// whatever a collaborator or an imported archive puts there.
const UNSAFE_NAMES = new Set(['latexmkrc', '.latexmkrc', 'texmf.cnf', '.texmf.cnf', 'mktexlsr', 'ls-r', 'biber.conf'])
const PROTECTED_DIRS = new Set(['.texloom', '.git', '.hg', '.jj', '.sl', '.bzr', '.svn', '.vscode', '.idea'])

/** Normalise and validate a project-relative path; returns null if unacceptable. Every path
 *  that reaches a disk (folder sync, import) passes through here. */
/** Unicode's Default_Ignorable_Code_Point characters (invisible: zero-width spaces and joiners, direction
 *  marks, variation selectors, tags…). Keep in sync with IGNORABLE in texloom/paths.py. */
const IGNORABLE = /[­͏؜ᅟᅠ឴឵᠋-᠏​-‏‪-‮⁠-⁯ㅤ︀-️﻿ﾠ￰-￸\u{1bca0}-\u{1bca3}\u{1d173}-\u{1d17a}\u{e0000}-\u{e0fff}]/gu

export function cleanPath(input: string): string | null {
  const p = input.trim().replace(/\\/g, '/').replace(/\/+/g, '/').replace(/^\.?\//, '').replace(/\/$/, '')
  if (!p || p.length > 300) return null
  for (const seg of p.split('/')) {
    if (!seg || seg === '.' || seg === '..' || /[\x00-\x1f<>:"|?*]/.test(seg)) return null
    // (compared without invisible characters, which some file systems drop: macOS's HFS+ stores
    // ".l​atexmkrc" as ".latexmkrc")
    const bare = seg.replace(IGNORABLE, '')
    // Windows drops trailing dots and spaces (".git." is ".git") and has 8.3 aliases ("GIT~1")
    if (bare === '' || bare === '.' || bare === '..' || /[. ]$/.test(seg) || /[. ]$/.test(bare) || /~\d/.test(bare)) return null
    // compared the way case-insensitive file systems (macOS, Windows) see names: ".GIT" is ".git"
    const n = bare.normalize('NFKC').toLowerCase()
    if (PROTECTED_DIRS.has(n) || UNSAFE_NAMES.has(n) || n.endsWith('.latexmkrc')) return null
  }
  return p
}

/** The file as text (editable, merged by lines), or null if it's kept as it is, byte for byte: UTF-8, not too big, no
 *  NUL near the start, and not a kind that's never text; or a TeX source in Latin-1 or Windows-1252 (legacyText).
 *  Same rule as as_text in texloom/folderrules.py; scripts/folder-rules.json checks both. */
export function isText(path: string, data: Uint8Array): string | null {
  if (data.length > 4 * 1024 * 1024 || data.subarray(0, 8192).includes(0)) return null
  if (/\.(png|jpe?g|gif|pdf|eps|webp|zip|gz|ttf|otf|woff2?|bmp|tiff?)$/i.test(path)) return null
  try { return lf(new TextDecoder('utf-8', { fatal: true }).decode(data)) } catch { return legacyText(path, data) }
}

// inputenc's names for the encodings converted, by the name TextDecoder knows (latin1 is windows-1252 there)
const LEGACY_ENCODINGS: Record<string, string> = { latin1: 'windows-1252', ansinew: 'windows-1252', cp1252: 'windows-1252', latin9: 'iso-8859-15' }
const INPUTENC = /(\\usepackage\s*\[)([^\]]*)(\]\s*\{inputenc\})|(\\inputencoding\s*\{)([^}]*)(\})/g

/** A TeX source in Latin-1, Latin-9 or Windows-1252, as UTF-8 text, its inputenc option made utf8 to match, so it
 *  compiles as before. Converted when the file says it is in one of those (inputenc), or says nothing and reads like
 *  Latin text: mostly accented letters (0xC0-0xFF), a non-ASCII byte next to another only in a word's few letters
 *  ("Größe", "ção"). Text in Shift-JIS (a lead byte 0x81-0x9F, then another), EUC or GBK (long runs) isn't converted,
 *  nor one whose only non-ASCII characters are punctuation (“ ” –: it could be Shift-JIS). Same as legacy_text in
 *  texloom/folderrules.py. */
function legacyText(path: string, data: Uint8Array): string | null {
  if (!/\.(tex|ltx|sty|cls|bib|bst|bbx|cbx|lbx|dtx|ins|def|cfg|clo|fd)$/i.test(path)) return null
  const raw = new TextDecoder('iso-8859-1').decode(data) // (windows-1252 there: only for finding ASCII text)
  const said = new Set([...raw.matchAll(INPUTENC)].flatMap((m) => (m[2] ?? m[5]).split(',').map((o) => o.trim().toLowerCase()).filter(Boolean)))
  const named = new Set([...said].filter((o) => o in LEGACY_ENCODINGS).map((o) => LEGACY_ENCODINGS[o]))
  if (named.size > 1 || [...said].some((o) => !(o in LEGACY_ENCODINGS))) return null // two, or another (utf8 with bytes that aren't, koi8-r, …)
  if (!named.size) {
    let letters = 0, high = 0, run: number[] = []
    const ends = () => { const bad = run.length > 1 && (run.length > 3 || Math.min(...run) < 0xc0); run = []; return bad }
    for (const b of data) {
      if (b < 0x80) { if (ends()) return null; continue }
      high++; if (b >= 0xc0) letters++
      run.push(b)
    }
    if (ends() || 2 * letters <= high) return null
  }
  const text = new TextDecoder(named.has('iso-8859-15') ? 'iso-8859-15' : 'windows-1252').decode(data)
  return lf(text.replace(INPUTENC, (_all, a, opts, b, c, _o, d) => a !== undefined
    ? a + opts.split(',').map((o: string) => (o.trim().toLowerCase() in LEGACY_ENCODINGS ? 'utf8' : o)).join(',') + b
    : c + 'utf8' + d))
}


/** The document to compile when none is chosen: main.tex, else a file with \documentclass,
 *  top-level folders first. Same rule as main_file() in texloom/paths.py. */
export function detectMain(paths: Iterable<string>, textOf: (p: string) => string): string | null {
  const depth = (p: string) => p.split('/').length
  const tex = [...paths].filter((p) => p.endsWith('.tex') && cleanPath(p) === p)
    .sort((a, b) => Number(a !== 'main.tex') - Number(b !== 'main.tex') || depth(a) - depth(b) || (a < b ? -1 : a > b ? 1 : 0))
  return tex.find((p) => textOf(p).includes('\\documentclass')) ?? null
}

/** Whether a file can be compiled by itself. An \input chapter has no \documentclass of its own. */
export const isDocument = (r: Replica, path: string | null | undefined): path is string =>
  isTexFile(path) && r.files.has(path!) && /^[^%\n]*\\documentclass/m.test(r.files.get(path!)!.toString())

/** The document a chapter names as its root, `% !TeX root = ../thesis.tex` (as TeXstudio, TeXShop and LaTeX Workshop
 *  read it, relative to the chapter's folder): what is compiled while the chapter is open, even when its examples show
 *  a \documentclass (tcolorbox's manual). null without one, or when it names no document in the project. */
export function rootOf(r: Replica, path: string | null | undefined): string | null {
  if (!isTexFile(path) || !r.files.has(path!)) return null
  const m = /^[ \t]*%[ \t]*![ \t]*tex[ \t]+root[ \t]*=[ \t]*(\S(?:.*\S)?)[ \t]*$/im.exec(r.files.get(path!)!.toString().slice(0, 4000))
  if (!m) return null
  const parts = path!.split('/').slice(0, -1)
  for (const seg of m[1].replace(/\\/g, '/').split('/')) {
    if (seg === '..') { if (!parts.length) return null; parts.pop() } else if (seg && seg !== '.') parts.push(seg)
  }
  const root = parts.join('/')
  return root !== path && isDocument(r, root) ? root : null
}

/** The file compiled as the document: the chosen one, else detectMain(). */
export function mainFile(r: Replica): string | null {
  const m = r.meta.get('main')
  if (typeof m === 'string' && r.files.has(m) && cleanPath(m) === m) return m
  return detectMain(r.files.keys(), (p) => r.files.get(p)?.toString() ?? '')
}

/** Put text at `path` (replacing a binary file there). Existing text changes by a minimal diff,
 *  so collaborators' concurrent edits and cursors survive. Batch calls inside r.doc.transact. */
export function putText(r: Replica, path: string, text: string) {
  r.bin.delete(path)
  const yt = r.files.get(path)
  if (!yt) r.files.set(path, new Y.Text(text))
  else if (yt.toString() !== text) setText(yt, text)
}

/** Point `path` at stored file content (replacing text there). */
export function putBinary(r: Replica, path: string, id: string, size: number) {
  r.files.delete(path)
  r.bin.set(path, { h: id, size })
}

/** Add or replace a file from its bytes: text if it decodes as such, else stored as a binary file. */
export async function putFile(r: Replica, path: string, data: Uint8Array) {
  const text = isText(path, data)
  if (text !== null) { r.doc.transact(() => putText(r, path, text)); return }
  const id = await r.putBlob(data)
  r.doc.transact(() => putBinary(r, path, id, data.length))
}

export const isTexFile = (path: string | null | undefined) => !!path && /\.(?:tex|ltx)$/i.test(path)
export const allFiles = (r: Replica) => [...new Set([...r.files.keys(), ...r.bin.keys()])].sort()

/** Every folder: explicit ones plus the parents of every file. */
export function allFolders(r: Replica): string[] {
  const out = new Set<string>(r.dirs.keys())
  for (const f of allFiles(r)) {
    const parts = f.split('/')
    for (let i = 1; i < parts.length; i++) out.add(parts.slice(0, i).join('/'))
  }
  return [...out].sort()
}

export const exists = (r: Replica, p: string) => r.files.has(p) || r.bin.has(p) || allFolders(r).includes(p)
const under = (p: string, folder: string) => p.startsWith(folder + '/')

export function newFolder(r: Replica, path: string) {
  r.dirs.set(path, true)
}

const LARGE_BYTES = 50 * 1024 * 1024, LARGE_FILES = 300

/** Before adding files: ask if some would be replaced, or if there is a very large amount. False if not to go ahead. */
export function confirmAdding(r: Replica, paths: string[], bytes: number, replacing = true): boolean {
  const lines: string[] = []
  const taken = replacing ? paths.filter((p) => r.files.has(p) || r.bin.has(p)) : []
  if (taken.length) {
    const files = taken.slice(0, 5).join(', ') + (taken.length > 5 ? ', …' : '')
    lines.push(tn(taken.length, '{{n}} file already exists and will be replaced: {{files}}. The old version stays in History.', '{{n}} files already exist and will be replaced: {{files}}. The old versions stay in History.', { files }))
  }
  if (bytes >= LARGE_BYTES || paths.length >= LARGE_FILES) {
    lines.push(tn(paths.length, 'This adds {{mb}} MB in {{n}} file. It counts towards your storage, and collaborators will have to download it.', 'This adds {{mb}} MB in {{n}} files. It counts towards your storage, and collaborators will have to download it.', { mb: Math.ceil(bytes / 1048576) }))
  }
  return !lines.length || confirm(`${lines.join('\n\n')}\n\n${t('Continue?')}`)
}

/** Move/rename a file or a folder (with everything in it). */
export function movePath(r: Replica, from: string, to: string) {
  flushSuggestions() // what's being typed in suggest mode is saved against the file as it is
  r.doc.transact(() => {
    const moveFile = (a: string, b: string) => {
      const t = r.files.get(a)
      if (t) {
        const moved = new Y.Text(t.toString())
        r.files.set(b, moved)
        moveReview(r, a, t, b, moved) // before the old text goes, while its positions still resolve
        r.files.delete(a)
      }
      const blob = r.bin.get(a)
      if (blob) { r.bin.set(b, blob); r.bin.delete(a) }
      if (r.meta.get('main') === a) r.meta.set('main', b)
    }
    if (r.files.has(from) || r.bin.has(from)) { moveFile(from, to); return }
    for (const f of allFiles(r)) if (under(f, from)) moveFile(f, to + f.slice(from.length))
    for (const d of [...r.dirs.keys()]) {
      if (d === from || under(d, from)) { r.dirs.delete(d); r.dirs.set(to + d.slice(from.length), true) }
    }
    r.dirs.set(to, true)
  })
}

/** A moved file's text is a new copy, so comments and suggestions on it would lose their place:
 *  anchor each at the same spot in the copy, which holds the same text, and give it the new path.
 *  Ones whose text was already gone just get the new path. */
function moveReview(r: Replica, from: string, old: Y.Text, to: string, moved: Y.Text) {
  for (const m of r.review.values()) {
    if (!(m instanceof Y.Map) || m.get('file') !== from) continue
    for (const key of ['start', 'end']) {
      try {
        const rel = Y.decodeRelativePosition(m.get(key))
        const at = Y.createAbsolutePositionFromRelativePosition(rel, r.doc)
        if (at && at.type === old) m.set(key, Y.encodeRelativePosition(Y.createRelativePositionFromTypeIndex(moved, at.index, rel.assoc)))
      } catch { /* an anchor that can't be read stays as it was */ }
    }
    m.set('file', to)
  }
}

/** Delete a file, or a folder and everything in it. Returns how many files were removed. */
export function deletePath(r: Replica, path: string): number {
  let n = 0
  r.doc.transact(() => {
    for (const f of allFiles(r)) {
      if (f === path || under(f, path)) { r.files.delete(f); r.bin.delete(f); n++ }
    }
    for (const d of [...r.dirs.keys()]) if (d === path || under(d, path)) r.dirs.delete(d)
  })
  return n
}

/** How a file goes into a .zip: stored as it is if it's compressed already. */
export const zipOpts = (path: string) => ({ level: /\.(png|jpe?g|gif|pdf|zip|gz)$/i.test(path) ? 0 as const : 6 as const })

/** A project's files as they are in a past version (history.ts): texts, and files by their content's hash. */
export type FilesAt = { files: Map<string, string>; bin: Map<string, { h: string }> }

/** Zip of the whole project, or of a past version's files. Files whose content isn't available
 *  (offline, no peer) are listed in `missing`. */
export async function projectZip(r: Replica, at?: FilesAt): Promise<{ zip: Uint8Array; missing: string[] }> {
  const enc = new TextEncoder()
  const tree: Zippable = {}
  const missing: string[] = []
  const put = (path: string, data: Uint8Array) => {
    const p = cleanPath(path) // never "../x" or "/abs" entries, whatever a collaborator named it
    if (p) tree[p] = [data, zipOpts(p)]
    else missing.push(path)
  }
  if (at) at.files.forEach((text, p) => put(p, enc.encode(text)))
  else r.files.forEach((t, p) => put(p, enc.encode(t.toString())))
  for (const [p, b] of at ? at.bin : r.bin.entries()) {
    try { put(p, await r.getBlob(b.h)) } catch { missing.push(p) }
  }
  // empty folders: a version keeps only files
  if (!at) for (const d of r.dirs.keys()) {
    const p = cleanPath(d)
    if (p && !Object.keys(tree).some((k) => k.startsWith(p + '/'))) tree[p + '/'] = new Uint8Array()
  }
  return { zip: zipSync(tree), missing }
}

/** A filesystem-friendly version of the project name. */
export const fileBase = (r: Replica) => safeName(String(r.meta.get('name') || ''), 'project')

/** Letters, digits, - and _ only, spaces as -, at most 60 characters. */
export const safeName = (s: string, otherwise: string) =>
  (s.normalize('NFKD').replace(/[^\w\- ]+/g, '').trim().replace(/\s+/g, '-') || otherwise).slice(0, 60)
