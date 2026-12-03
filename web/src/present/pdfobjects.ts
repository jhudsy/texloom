// What pdf.js doesn't say about a PDF's pages, read from the PDF itself: each page's transition (how it
// comes on, as Beamer's \transdissolve, \transwipe and the rest write it), how long it stays (Beamer's
// \transduration), its movies (the multimedia package's \movie: where, which file, and how it
// plays) and the links that play, pause, resume or stop them (\hyperlinkmovie). Only the objects' dictionaries are read: those written plainly and those packed into object
// streams. No DOM here: web/scripts/check-present.mjs checks it on its own.

/** How a page comes on (a PDF's /Trans): its style, in seconds, and which way. */
export interface Trans {
  style: 'Split' | 'Blinds' | 'Box' | 'Wipe' | 'Dissolve' | 'Glitter' | 'Fly' | 'Push' | 'Cover' | 'Uncover' | 'Fade'
  duration: number
  /** Split and Blinds: lines across (horizontal) or up and down (vertical). */
  dimension: 'H' | 'V'
  /** Split and Box: from the middle out, or from the edges in. */
  motion: 'I' | 'O'
  /** Wipe, Push, Cover, Uncover, Fly, Glitter: which way it moves, in degrees (0 left to right, 90 bottom to top). */
  direction: number
}

/** A movie on a page: its box (in the page's units, origin bottom left, as the PDF has it), its file
 *  (as the PDF names it, relative to the PDF), its label (for links to it), and how it plays: from
 *  `start` seconds in, for `duration` seconds (null: to its end). */
export interface Movie {
  rect: [number, number, number, number]
  file: string
  label: string
  loop: boolean
  palindrome: boolean
  controls: boolean
  autostart: boolean
  start: number
  duration: number | null
}

/** A link that does something to a movie (\hyperlinkmovie): its box, the movie's label, and what it does
 *  (Play from `start` seconds in, if given, for `duration` seconds, if given). */
export interface MovieLink {
  rect: [number, number, number, number]
  label: string
  op: 'Play' | 'Pause' | 'Resume' | 'Stop'
  start: number | null
  duration: number | null
}

export interface PageExtras { trans: Trans | null; seconds: number | null; movies: Movie[]; links: MovieLink[] }

const OPS = new Set(['Play', 'Pause', 'Resume', 'Stop'])

const STYLES = new Set(['Split', 'Blinds', 'Box', 'Wipe', 'Dissolve', 'Glitter', 'Fly', 'Push', 'Cover', 'Uncover', 'Fade'])

export class PdfObjects {
  private constructor(private objs: Map<number, string>) {}

  /** The objects of `data`. A PDF that can't be read this way (encrypted, damaged) has none: no transitions or movies. */
  static async read(data: Uint8Array): Promise<PdfObjects> {
    const objs = new Map<number, string>()
    const latin1 = new TextDecoder('latin1')
    const s = latin1.decode(data) // (a character a byte: positions in s are positions in data)
    const re = /(?<![\d])(\d+)\s+\d+\s+obj\b/g
    const packed: [number, number, number, string][] = [] // object streams: where their data starts and ends, and their dictionary
    for (let m = re.exec(s); m; m = re.exec(s)) {
      const start = m.index + m[0].length
      const end = s.indexOf('endobj', start)
      if (end < 0) break
      const body = s.slice(start, end)
      const st = /\bstream\r?\n/.exec(body)
      // (each dictionary decoded from its own bytes: a slice of s would keep all of s, the whole PDF, alive)
      const dict = latin1.decode(data.subarray(start, st ? start + st.index : end)).trim()
      objs.set(+m[1], dict)
      if (st && /\/Type\s*\/ObjStm\b/.test(dict) && /\/FlateDecode\b/.test(dict)) {
        const from = start + st.index + st[0].length
        const len = /\/Length\s+(\d+)(?!\s+\d+\s+R)/.exec(dict)
        const until = len ? from + +len[1] : start + body.lastIndexOf('endstream')
        packed.push([from, until, +m[1], dict])
      }
      re.lastIndex = end
    }
    const texts = await Promise.all(packed.map(([from, until]) =>
      inflate(data.subarray(from, until)).then((b) => latin1.decode(b), () => null))) // (one we can't read: its objects stay unknown)
    for (const [k, [, , , dict]] of packed.entries()) {
      const text = texts[k]
      if (text == null) continue
      const n = Number(/\/N\s+(\d+)/.exec(dict)?.[1] ?? 0), first = Number(/\/First\s+(\d+)/.exec(dict)?.[1] ?? 0)
      const head = text.slice(0, first).trim().split(/\s+/).map(Number)
      for (let k = 0; k < n && 2 * k + 1 < head.length; k++) {
        const at = first + head[2 * k + 1], next = k + 1 < n ? first + head[2 * k + 3] : text.length
        if (!objs.has(head[2 * k])) objs.set(head[2 * k], text.slice(at, next).trim()) // (one written plainly is a later update)
      }
    }
    return new PdfObjects(objs)
  }

  /** A page's transition, time on show and movies. `page`: its object number (pdf.js's page.ref.num). */
  page(num: number): PageExtras {
    const dict = this.objs.get(num) ?? ''
    const trans = this.dict(entry(dict, 'Trans'))
    const dur = Number(this.value(entry(dict, 'Dur')))
    const annots = this.value(entry(dict, 'Annots')) ?? ''
    const movies: Movie[] = [], links: MovieLink[] = []
    const all = [...annots.matchAll(/(\d+)\s+\d+\s+R/g)].map(([, ref]) => this.objs.get(+ref) ?? '')
    // the page's actions, and its annotations' (multimedia starts a movie by itself with a widget, too small to
    // see, whose action when the page opens is to play it)
    const actions = [dict, ...all].map((d) => this.dict(entry(d, 'AA')) ?? '')
      .map((aa) => aa.replace(/(\d+)\s+\d+\s+R\b/g, (ref, n: string) => this.objs.get(+n) ?? ref)).join(' ') // (each action, as it may be an object of its own)
    for (const a of all) {
      const subtype = name(entry(a, 'Subtype'))
      const rect = this.rect(a)
      if (subtype === 'Link' && rect) {
        const act = this.dict(entry(a, 'A')) ?? ''
        if (name(entry(act, 'S')) !== 'Movie') continue
        const op = name(entry(act, 'Operation')) ?? 'Play'
        if (OPS.has(op)) links.push({ rect, label: pdfString(this.value(entry(act, 'T')) ?? ''), op: op as MovieLink['op'], start: time(this.value(entry(act, 'Start'))), duration: time(this.value(entry(act, 'Duration'))) })
        continue
      }
      if (subtype !== 'Movie') continue
      const mv = this.dict(entry(a, 'Movie')) ?? ''
      let f = this.value(entry(mv, 'F')) ?? ''
      if (f.startsWith('<<')) f = this.value(entry(f, 'UF')) ?? this.value(entry(f, 'F')) ?? '' // (a file specification)
      const file = pdfString(f)
      if (!rect || !file) continue
      const act = this.dict(entry(a, 'A')) ?? ''
      const mode = name(this.value(entry(act, 'Mode')))
      const label = pdfString(this.value(entry(a, 'T')) ?? '')
      const plays = [...actions.matchAll(/<<[^<>]*>>/g)].some(([d]) => name(entry(d, 'S')) === 'Movie' && pdfString(entry(d, 'T') ?? '') === label
        && (name(entry(d, 'Operation')) ?? 'Play') === 'Play')
      movies.push({
        rect, file, label, loop: mode === 'Repeat', palindrome: mode === 'Palindrome', controls: this.value(entry(act, 'ShowControls')) === 'true', autostart: plays,
        start: time(this.value(entry(act, 'Start'))) ?? 0, duration: time(this.value(entry(act, 'Duration'))),
      })
    }
    return { trans: trans ? toTrans(trans) : null, seconds: dur > 0 ? dur : null, movies, links }
  }

  /** An annotation's box, corners in order (left, bottom, right, top). */
  private rect(a: string): [number, number, number, number] | null {
    const r = (this.value(entry(a, 'Rect')) ?? '').replace(/[[\]]/g, ' ').trim().split(/\s+/).map(Number)
    return r.length === 4 && !r.some(isNaN) ? [Math.min(r[0], r[2]), Math.min(r[1], r[3]), Math.max(r[0], r[2]), Math.max(r[1], r[3])] : null
  }

  /** A value, the object it refers to if it's a reference. */
  private value(v: string | null): string | null {
    const ref = v && /^(\d+)\s+\d+\s+R$/.exec(v)
    return ref ? this.objs.get(+ref[1]) ?? null : v
  }

  private dict(v: string | null): string | null {
    const d = this.value(v)
    return d?.startsWith('<<') ? d : null
  }
}

/** A movie's time, in seconds: as multimedia writes it, [ticks per-second], or a number (taken for seconds). */
function time(v: string | null): number | null {
  const m = v && /^\[\s*([\d.]+)\s+([\d.]+)\s*\]$|^([\d.]+)$/.exec(v.trim())
  if (!m) return null
  const t = m[3] !== undefined ? +m[3] : +m[1] / +m[2]
  return isFinite(t) && t >= 0 ? t : null
}

function toTrans(d: string): Trans | null {
  const style = name(entry(d, 'S')) ?? 'R'
  if (!STYLES.has(style)) return null // (R: no transition)
  const dur = Number(entry(d, 'D'))
  const di = entry(d, 'Di')
  return {
    style: style as Trans['style'], duration: dur > 0 ? Math.min(dur, 10) : 1,
    dimension: name(entry(d, 'Dm')) === 'V' ? 'V' : 'H', motion: name(entry(d, 'M')) === 'O' ? 'O' : 'I',
    direction: di && !isNaN(Number(di)) ? ((Number(di) % 360) + 360) % 360 : 0,
  }
}

/** A key's value in a dictionary (its outer level), as written: a name, number, string, array,
 *  dictionary, reference or keyword. */
export function entry(dict: string, key: string): string | null {
  if (!dict.startsWith('<<')) return null
  let i = 2
  const space = () => { while (/\s/.test(dict[i] ?? '')) i++ }
  for (;;) {
    space()
    const k = /^\/([^\s/<>[\]()]+)/.exec(dict.slice(i, i + 200))
    if (!k) return null // (the end, ">>")
    i += k[0].length
    space()
    const end = valueEnd(dict, i)
    if (k[1] === key) return dict.slice(i, end).trim()
    i = end
  }
}

/** Where the value that starts at `i` ends. */
function valueEnd(s: string, i: number): number {
  const c = s[i]
  if (c === '(') return stringEnd(s, i) + 1
  if (c === '<' || c === '[') {
    const open = c === '[' ? '[' : '<<', close = c === '[' ? ']' : '>>'
    if (c === '<' && s[i + 1] !== '<') return s.indexOf('>', i) + 1 // (a hex string)
    let depth = 0
    for (let j = i; j < s.length; j++) {
      if (s[j] === '(') { j = stringEnd(s, j); continue }
      if (s.startsWith(open, j)) { depth++; j += open.length - 1 } else if (s.startsWith(close, j)) { if (--depth === 0) return j + close.length; j += close.length - 1 }
    }
    return s.length
  }
  const ref = /^\d+\s+\d+\s+R\b/.exec(s.slice(i))
  if (ref) return i + ref[0].length
  const m = /^\/?[^\s/<>[\]()]*/.exec(s.slice(i))!
  return i + Math.max(1, m[0].length)
}

/** Where the string that opens at `i` (with "(") closes. */
function stringEnd(s: string, i: number): number {
  let depth = 0
  for (let j = i; j < s.length; j++) {
    if (s[j] === '\\') { j++; continue }
    if (s[j] === '(') depth++
    else if (s[j] === ')' && --depth === 0) return j
  }
  return s.length
}

const name = (v: string | null | undefined) => (v?.startsWith('/') ? v.slice(1) : null)

/** A PDF string's text: "(…)" with its escapes, or "<hex>". */
export function pdfString(v: string): string {
  if (v.startsWith('<') && !v.startsWith('<<')) {
    const hex = v.slice(1, -1).replace(/\s/g, '')
    return String.fromCharCode(...(hex.match(/../g) ?? []).map((x) => parseInt(x, 16)))
  }
  if (!v.startsWith('(')) return ''
  const ESC: Record<string, string> = { n: '\n', r: '\r', t: '\t', b: '\b', f: '\f' }
  return v.slice(1, -1).replace(/\\([0-7]{1,3}|[\s\S])/g, (_, e: string) => (/^[0-7]/.test(e) ? String.fromCharCode(parseInt(e, 8)) : ESC[e] ?? (e === '\n' ? '' : e)))
}

/** zlib data inflated (a FlateDecode stream; what follows its end, if anything, is left). */
async function inflate(data: Uint8Array): Promise<Uint8Array> {
  const out: Uint8Array[] = []
  const reader = new Blob([data as BlobPart]).stream().pipeThrough(new DecompressionStream('deflate')).getReader()
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      out.push(value)
    }
  } catch (e) { if (!out.length) throw e } // (bytes after the end: what came before them is whole)
  const all = new Uint8Array(out.reduce((n, b) => n + b.length, 0))
  let at = 0
  for (const b of out) { all.set(b, at); at += b.length }
  return all
}
