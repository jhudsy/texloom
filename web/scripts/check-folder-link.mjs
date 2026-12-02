// Checks the browser's folder sync (src/foldersync.ts) against a folder that is deleted, replaced or
// emptied: a link record tells the linked folder from one made in its place, and every synced file
// gone at once is asked about before anything is deleted from the project. The folder (File System
// Access handles), browser storage, timers and clock are in-memory fakes, as in check-folder-model.mjs.
// Run: node scripts/check-folder-link.mjs
import { createHash } from 'node:crypto'
import * as Y from 'yjs'
import { browser, load } from './lib.mjs'

browser()
const [{ startFolderSync, rememberFolder, LINK_DIR }] = await load('src/foldersync.ts')

// ---- the fake world: clock and timers, browser storage, folders --------------------------------
const clock = { now: 1_700_000_000_000, timers: new Map(), next: 1 }
Date.now = () => clock.now
globalThis.setTimeout = (fn, ms = 0) => { const id = clock.next++; clock.timers.set(id, { at: clock.now + Math.max(0, ms), fn }); return id }
globalThis.clearTimeout = (id) => { clock.timers.delete(id) }
globalThis.setInterval = (fn, ms) => { const id = clock.next++; const tick = () => { clock.timers.set(id, { at: clock.now + ms, fn: tick }); fn() }; clock.timers.set(id, { at: clock.now + ms, fn: tick }); return id }
globalThis.clearInterval = globalThis.clearTimeout
globalThis.document = { visibilityState: 'visible' }
Object.defineProperty(globalThis.crypto.subtle, 'digest', { value: async (_alg, data) => { const b = createHash('sha256').update(new Uint8Array(data.buffer ?? data, data.byteOffset ?? 0, data.byteLength)).digest(); return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) } })

const flush = async () => { for (let i = 0; i < 40; i++) await new Promise((r) => setImmediate(r)) }
async function pass(ms) {
  const end = clock.now + ms
  for (;;) {
    let first = null
    for (const [id, t] of clock.timers) if (t.at <= end && (!first || t.at < first[1].at)) first = [id, t]
    if (!first) break
    clock.now = Math.max(clock.now, first[1].at)
    clock.timers.delete(first[0])
    first[1].fn()
    await flush()
  }
  clock.now = end
  await flush()
}

const stores = new Map()
const request = (fn) => { const q = {}; queueMicrotask(() => { try { q.result = fn(); q.onsuccess?.() } catch (e) { q.error = e; q.onerror?.() } }); return q }
globalThis.indexedDB = { open: () => request(() => ({
  transaction: () => ({ objectStore: () => ({
    get: (k) => request(() => stores.get(k)), put: (v, k) => request(() => { stores.set(k, v instanceof FakeFolder ? v : structuredClone(v)) }), delete: (k) => request(() => { stores.delete(k) }),
  }) }),
})) }

const notFound = () => Object.assign(new Error('not found'), { name: 'NotFoundError' })
class FakeFile {
  constructor(name, data, m) { this.name = name; this.data = data; this.size = data.length; this.lastModified = m }
  async arrayBuffer() { return this.data.slice().buffer }
  async text() { return new TextDecoder().decode(this.data) }
}
/** A FileSystemDirectoryHandle over a Map. As Chrome's, it stands for a place on disk: `gone` (the
 *  folder deleted) makes every use fail, and a folder made there again is the same handle. */
class FakeFolder {
  constructor(name) { this.kind = 'directory'; this.name = name; this.items = new Map(); this.gone = false }
  check() { if (this.gone) throw notFound() }
  async *entries() { this.check(); for (const [n, v] of this.items) yield [n, v instanceof FakeFolder ? v : this.fileHandle(n)] }
  async *keys() { this.check(); for (const n of this.items.keys()) yield n }
  async getDirectoryHandle(n, o = {}) { this.check(); const v = this.items.get(n); if (v instanceof FakeFolder) return v; if (v || !o.create) throw notFound(); const d = new FakeFolder(n); this.items.set(n, d); return d }
  async getFileHandle(n, o = {}) { this.check(); const v = this.items.get(n); if (v instanceof FakeFolder) throw notFound(); if (!v) { if (!o.create) throw notFound(); this.items.set(n, { data: new Uint8Array(), m: clock.now }) } return this.fileHandle(n) }
  async removeEntry(n) { this.check(); if (!this.items.delete(n)) throw notFound() }
  async isSameEntry(o) { return o === this }
  fileHandle(n) {
    const folder = this
    return {
      kind: 'file', name: n,
      async getFile() { folder.check(); const v = folder.items.get(n); if (!v) throw notFound(); return new FakeFile(n, v.data, v.m) },
      async createWritable() {
        folder.check()
        let buf = new Uint8Array()
        return { async write(d) { buf = typeof d === 'string' ? new TextEncoder().encode(d) : new Uint8Array(d.buffer ? d.buffer.slice(d.byteOffset, d.byteOffset + d.byteLength) : d) }, async close() { folder.items.set(n, { data: buf, m: clock.now }) } }
      },
    }
  }
  read(n) { const v = this.items.get(n); return v && !(v instanceof FakeFolder) ? new TextDecoder().decode(v.data) : null }
  write(n, text) { clock.now += 1000; this.items.set(n, { data: new TextEncoder().encode(text), m: clock.now }) }
  /** What's in it, hidden folders left out. */
  names() { return [...this.items.keys()].filter((n) => !n.startsWith('.')).sort() }
}

function replica(doc) {
  const blobs = new Map()
  return {
    isRemote: (o) => o === 'remote', isLocal: (o) => o !== 'remote', deletedAt: null,
    doc, files: doc.getMap('files'), bin: doc.getMap('bin'), dirs: doc.getMap('dirs'), meta: doc.getMap('meta'),
    keys: { project: 'p1', writable: true, blobId: async (d) => createHash('sha256').update(d).digest('hex').slice(0, 32) },
    putBlob: async (d) => { const id = createHash('sha256').update(d).digest('hex').slice(0, 32); blobs.set(id, d); return id },
    getBlob: async (id) => blobs.get(id),
  }
}

// ---- the cases ------------------------------------------------------------------------------------
let failed = 0
const check = (what, ok, detail = '') => { console.log(`${ok ? 'PASS' : 'FAIL'} ${what}${ok ? '' : `\n     ${detail}`}`); if (!ok) failed++ }

/** A project synced with a folder holding main.tex and intro.tex; `answer` answers the sync's questions. */
async function linked(answer = () => false) {
  stores.clear(); clock.timers.clear()
  const folder = new FakeFolder('paper')
  folder.write('main.tex', '\\documentclass{article}\\begin{document}\\input{intro}\\end{document}\n')
  folder.write('intro.tex', 'Hello.\n')
  const doc = new Y.Doc(), r = replica(doc)
  const asked = []
  const ask = async (q) => { asked.push(q); return answer(q) }
  const start = async () => { const s = await startFolderSync(r, folder, ask); await rememberFolder('p1', folder); await pass(3000); return s }
  const sync = await start()
  const files = () => [...r.files.keys()].sort()
  return { folder, r, sync, asked, files, start }
}

{
  const { folder, files, asked } = await linked()
  check('linking writes a link record in a hidden folder', folder.items.get(LINK_DIR)?.items?.size === 1, [...folder.items.keys()].join(', '))
  check('  and takes the folder\'s files in, asking nothing', files().join() === 'intro.tex,main.tex' && !asked.length, files().join() + ' ' + JSON.stringify(asked))
}
{
  const { folder, files, asked, sync } = await linked()
  folder.items.delete('intro.tex'); await pass(5000)
  check('one file deleted in the folder: deleted from the project, nothing asked', files().join() === 'main.tex' && !asked.length && /↑/.test(sync.status()), files().join() + ' ' + JSON.stringify(asked))
}
{
  const { folder, files, asked } = await linked()
  const sub = await folder.getDirectoryHandle('paper', { create: true })
  for (const n of ['main.tex', 'intro.tex']) { sub.items.set(n, folder.items.get(n)); folder.items.delete(n) }
  await pass(5000)
  check('every file moved into a folder: taken as moved, nothing asked', files().join() === 'paper/intro.tex,paper/main.tex' && !asked.length, files().join() + ' ' + JSON.stringify(asked))
}
for (const yes of [false, true]) {
  const { folder, files, asked, sync } = await linked(() => yes)
  folder.items.delete('main.tex'); folder.items.delete('intro.tex') // emptied; its hidden folder stays
  await pass(1000)
  check(`emptied (answer ${yes ? 'yes' : 'no'}): nothing asked or deleted while it might be a save in progress`, !asked.length && files().length === 2, JSON.stringify(asked))
  await pass(5000)
  check('  then asked once, with how many files', asked.length === 1 && asked[0].kind === 'emptied' && asked[0].n === 2 && asked[0].name === 'paper', JSON.stringify(asked))
  if (yes) check('  yes: they are deleted from the project', files().length === 0, files().join())
  else check('  no: the project keeps them, the sync stops, the folder stays empty', files().length === 2 && /stopped/.test(sync.status()) && folder.names().length === 0, files().join() + ' ' + sync.status())
}
for (const yes of [false, true]) {
  const { folder, files, asked, sync, r } = await linked(() => yes)
  r.doc.transact(() => r.files.get('intro.tex').insert(0, 'Edited. '))
  await pass(3000)
  // deleted, and a folder made in its place by something else (a clone, a restore, by hand)
  folder.items = new Map(); folder.write('notes.txt', 'other things\n')
  await pass(5000)
  check(`replaced (answer ${yes ? 'yes' : 'no'}): asked once, nothing deleted from the project`, asked.length === 1 && asked[0].kind === 'replaced' && files().includes('main.tex') && files().includes('intro.tex'), JSON.stringify(asked) + ' ' + files().join())
  if (yes) {
    await pass(5000)
    check('  yes: synced as a new folder: the project written in, its own file added, a new record',
      folder.read('intro.tex') === 'Edited. Hello.\n' && folder.read('main.tex') != null && files().includes('notes.txt') && folder.items.get(LINK_DIR)?.items?.size === 1,
      folder.names().join() + ' / ' + files().join())
    folder.items.delete('notes.txt'); await pass(5000)
    check('  and then syncs as usual (a deletion there is a deletion), asking nothing more', !files().includes('notes.txt') && asked.length === 1, files().join())
  } else {
    check('  no: the sync stops and writes nothing into it', /stopped/.test(sync.status()) && folder.names().join() === 'notes.txt', sync.status() + ' ' + folder.names().join())
  }
}
{
  const { folder, files, asked, sync } = await linked(() => true)
  folder.gone = true
  await pass(5000)
  check('folder deleted (nothing in its place): stopped straight away, saying so, nothing asked or deleted',
    /gone/.test(sync.status()) && !asked.length && files().length === 2, sync.status() + ' ' + JSON.stringify(asked))
}
{
  // linked before link records: no record and no id kept
  const { folder, files, asked, sync, start } = await linked(() => false)
  sync.stop(); folder.items.delete(LINK_DIR); stores.delete('link.p1')
  const again = await start()
  check('linked before link records, files still there: a record written, nothing asked', folder.items.get(LINK_DIR)?.items?.size === 1 && !asked.length && files().length === 2, JSON.stringify(asked))
  again.stop(); folder.items = new Map(); folder.write('notes.txt', 'other\n'); stores.delete('link.p1')
  const third = await start()
  check('linked before link records, its files gone: asked as replaced, nothing deleted', asked.length === 1 && asked[0].kind === 'replaced' && files().length === 2 && /stopped/.test(third.status()), JSON.stringify(asked) + ' ' + files().join())
}
{
  // the page reopened: the record found again
  const { files, asked, sync, start } = await linked()
  sync.stop()
  const again = await start()
  check('reopened with the folder as it was: in sync, nothing asked', !asked.length && files().length === 2 && !/stopped/.test(again.status()), again.status())
}
{
  // a different folder linked: it's new, whatever the old one's record said
  const { r, asked } = await linked()
  const other = new FakeFolder('other'); other.write('main.tex', 'x\n')
  const s = await startFolderSync(r, other, async (q) => { asked.push(q); return false }); await pass(3000)
  check('another folder linked: no question, a record of its own', !asked.length && other.items.get(LINK_DIR)?.items?.size === 1 && !/stopped/.test(s.status()), JSON.stringify(asked) + ' ' + s.status())
}

console.log(failed ? `${failed} FAILED` : 'folder link: all cases agree')
process.exit(failed ? 1 : 0)
