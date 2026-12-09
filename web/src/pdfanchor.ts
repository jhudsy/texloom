// Where text selected in the PDF is in the LaTeX source, as best we can: SyncTeX says which lines
// it came from; the selected words are then looked for around those lines. Both sides are reduced
// to plain words first: the source loses its commands, braces, comments and accent macros, the PDF
// text its ligatures, hyphenation and typographic quotes. Words that only one side has (citation
// numbers in the PDF, label names in the source) are allowed for. If too few words match, the
// whole of the lines SyncTeX named is used instead. The project's own simple macros read as they
// print (\Aq as the "A?" it makes), when the caller passes them (macrosIn).
import { projectMacros } from './texscan'

export interface Anchor { from: number; to: number; exact: boolean }

interface Word { w: string; from: number; to: number; up?: boolean } // up: it starts with a capital

const ACCENTS: Record<string, string> = { "'": '́', '`': '̀', '^': '̂', '"': '̈', '~': '̃', '=': '̄', '.': '̇',
  u: '̆', v: '̌', H: '̋', c: '̧', k: '̨', r: '̊', d: '̣', b: '̱' }
const LETTERS: Record<string, string> = { ss: 'ß', o: 'ø', O: 'Ø', ae: 'æ', AE: 'Æ', oe: 'œ', OE: 'Œ', aa: 'å', AA: 'Å', l: 'ł', L: 'Ł', i: 'ı', j: 'ȷ' }

/** A word as both sides compare it: composed, without ligatures, lower case. */
const fold = (s: string) => s.normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase()
// a hyphenated word is one word, without its hyphens: TeX breaks "continuous" as "contin-" and
// "uous", and "over-crediting" can break at its own hyphen; both sides read them the same way
const WORD = /[\p{L}\p{N}]+(?:-[\p{L}\p{N}]+)*/gu
const word = (s: string) => fold(s.replace(/-/g, ''))

/** The words of the PDF's text. */
export function pdfWords(text: string): string[] {
  const plain = text.normalize('NFKC')
    .replace(/­/g, '') // soft hyphens
    .replace(/(\p{L})-\s*\n\s*(\p{L})/gu, '$1$2') // a word hyphenated across lines
  return [...plain.matchAll(WORD)].map((m) => word(m[0]))
}

/** The project's own macros that read as text when expanded (simpleMacros): name (with its
 *  backslash) -> body, with #1… for its arguments, and how many it takes. */
export type Macros = Map<string, { body: string; n: number }>

// A body that computes or decides what it prints, defines things, or uses LaTeX's internals: left
// as it is (a command that separates words), since what it prints can't be read off it.
const NOT_SIMPLE = /@|\\(?:if[a-zA-Z]*|else|fi|or|csname|endcsname|expandafter|noexpand|the|number|romannumeral|value|arabic|roman|alph|Alph|fnsymbol|def|edef|gdef|xdef|let|futurelet|newcommand|renewcommand|providecommand|newenvironment|renewenvironment|DeclareRobustCommand|NewDocumentCommand|RenewDocumentCommand|DeclareDocumentCommand|setcounter|addtocounter|stepcounter|refstepcounter|setlength|addtolength|ifthenelse|input|include|makeatletter|makeatother)(?![a-zA-Z])/

/** The simple macros (simpleMacros) defined in `texts`, the project's .tex, .sty and .cls files. */
export const macrosIn = (texts: Iterable<string>): Macros => simpleMacros(projectMacros(texts))

/** Of the project's macros (projectMacros, texscan.ts: name -> body), those that are plain text,
 *  maths and formatting with arguments #1…: \Aq -> A^?, \arga{a} -> \mathrm{arg}_{a}, \sys ->
 *  TeXLoom. Matching reads them as they print. Optional arguments were left out already. */
export function simpleMacros(defs: Record<string, string>): Macros {
  const out: Macros = new Map()
  for (const [name, body] of Object.entries(defs)) {
    if (!/^\\[A-Za-z]+$/.test(name) || body.length > 300 || NOT_SIMPLE.test(body)) continue
    out.set(name, { body, n: Math.max(0, ...[...body.matchAll(/#([1-9])/g)].map((m) => +m[1])) })
  }
  return out
}

/** The argument of a macro at `i` (after spaces): a {group}'s inside, a command, or a character; and
 *  where it ends. Null if there is none before `end`. */
function argument(src: string, i: number, end: number): [string, number] | null {
  while (i < end && /\s/.test(src[i])) i++
  if (i >= end) return null
  if (src[i] === '\\') { const m = /^\\(?:[A-Za-z]+|.)/.exec(src.slice(i, Math.min(end, i + 40))); return m ? [m[0], i + m[0].length] : null }
  if (src[i] !== '{') return [src[i], i + 1]
  let depth = 0
  for (let j = i; j < end && j < i + 2000; j++) {
    if (src[j] === '\\') { j++; continue }
    if (src[j] === '{') depth++
    else if (src[j] === '}' && --depth === 0) return [src.slice(i + 1, j), j + 1]
  }
  return null
}

/** The words of LaTeX source between `start` and `end`, each with where it is in the source. With
 *  `macros`, the project's simple macros read as they print, their words placed on the macro's call. */
export function sourceWords(src: string, start = 0, end = src.length, macros?: Macros): Word[] {
  // first the text as it would read, keeping each character's place in the source
  const chars: string[] = [], at: number[] = [], until: number[] = []
  const read = (src: string, start: number, end: number, on: [number, number] | null, depth: number) => {
    const put = (c: string, from: number, to: number) => { chars.push(c); at.push(on ? on[0] : from); until.push(on ? on[1] : to) }
    let i = start
    while (i < end) {
      const c = src[i]
      if (c === '%') { while (i < end && src[i] !== '\n') i++; continue } // a comment
      if (c === '\\') {
        const name = /^\\([a-zA-Z]+|.)/.exec(src.slice(i, i + 40))
        if (!name) { i++; continue }
        const n = name[1]
        let j = i + name[0].length
        const macro = macros?.get(name[0])
        if (macro && depth < 4) { // one of the project's: as it prints, if its arguments are there
          const args: string[] = []
          let k = j
          for (let a = 0; a < macro.n; a++) { const g = argument(src, k, end); if (!g) break; args.push(g[0]); k = g[1] }
          if (args.length === macro.n) {
            const body = macro.body.replace(/#([1-9])/g, (_, d) => args[+d - 1])
            put(' ', i, i)
            read(body, 0, body.length, on ?? [i, k], depth + 1)
            put(' ', k, k)
            i = k
            continue
          }
        }
        if (n in ACCENTS && (n.length === 1 && !/[a-zA-Z]/.test(n) || /^[\s{]/.test(src[j] ?? ''))) {
          // an accent on the next letter: \'e, \'{e}, \c c, \c{c}
          while (j < end && /[\s{]/.test(src[j])) j++
          const base = src[j] === '\\' && /^\\[ij]\b/.test(src.slice(j, j + 3)) ? src[j + 1] : src[j]
          if (base && /\p{L}/u.test(base)) {
            j += src[j] === '\\' ? 2 : 1
            if (src[j] === '}') j++
            put((base + ACCENTS[n]).normalize('NFC'), i, j)
            i = j
            continue
          }
        }
        if (n in LETTERS) { // TeX swallows the spaces after \ss, so Stra\ss e reads Straße
          let k = j
          while (k < end && (src[k] === ' ' || src[k] === '\t')) k++
          put(LETTERS[n], i, j); i = k; continue
        }
        if (/^[%&$#_{}]$/.test(n)) { put(n, i, j); i = j; continue } // \% and friends are themselves
        put(' ', i, j) // any other command separates words; its arguments still count
        i = j
        continue
      }
      if (c === '{' || c === '}' || c === '$') { i++; continue } // \textbf{a}b reads "ab"
      if (c === '~') { put(' ', i, i + 1); i++; continue }
      put(c, i, i + 1)
      i++
    }
  }
  read(src, start, end, null, 0)
  const text = chars.join('')
  const words: Word[] = []
  // chars can hold more than one code unit (an accented letter): map positions through them
  const offsets: number[] = []
  let o = 0
  for (let k = 0; k < chars.length; k++) { offsets.push(o); o += chars[k].length }
  const back = (pos: number) => { // index in text -> index in chars
    let lo = 0, hi = offsets.length - 1
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (offsets[mid] <= pos) lo = mid; else hi = mid - 1 }
    return lo
  }
  for (const m of text.matchAll(WORD)) {
    const a = back(m.index), b = back(m.index + m[0].length - 1)
    words.push({ w: word(m[0]), from: at[a], to: until[b], up: /^\p{Lu}/u.test(m[0]) }) // (to: past a macro such as \'e or \ss)
  }
  return words
}

/** Start of a line (1-based) in src, and the end of another. */
function lineSpan(src: string, first: number, last: number): [number, number] {
  let a = 0
  for (let n = 1; n < first && a >= 0; n++) a = src.indexOf('\n', a) + 1 || -1
  if (a < 0) a = src.length
  let b = a
  for (let n = first; n <= last; n++) { const e = src.indexOf('\n', b); b = e < 0 ? src.length : e + (n < last ? 1 : 0) }
  return [a, Math.max(a, b)]
}

/** Fit the PDF's words `want` into the source's words `have`: all of want, any stretch of have.
 *  Matching words score; a word only one side has costs a little. The first and last selected
 *  words may be cut short (a selection can start or end inside a word). `near` breaks ties: the
 *  source offset to stay closest to. Null when too few words match. `ties`: how many places score
 *  as well as the one taken (1: it is the only one). `up`: which of want start with a capital; a
 *  match in another case counts a little less, which settles a tie ("a" in $a \in A$ is the "a"). */
function fit(want: string[], have: Word[], near: number, loose = true, up?: boolean[]): { lo: number; hi: number; matched: number; pairs: number[]; ties: number } | null {
  const n = want.length, m = have.length
  if (!n || !m) return null
  const MATCH = 2, SKIP_PDF = -1, SKIP_SRC = -0.5
  const same = (i: number, j: number) => {
    const p = want[i], s = have[j].w
    return p === s || (i === 0 && n > 1 && p.length >= 2 && s.endsWith(p)) || (i === n - 1 && n > 1 && p.length >= 2 && s.startsWith(p))
      || (loose && n === 1 && p.length >= 2 && s.includes(p))
  }
  const W = m + 1
  const score = new Float64Array((n + 1) * W), how = new Uint8Array((n + 1) * W) // 1 match, 2 skip pdf, 3 skip src
  for (let i = 1; i <= n; i++) { score[i * W] = score[(i - 1) * W] + SKIP_PDF; how[i * W] = 2 }
  for (let i = 1; i <= n; i++) {
    for (let j = 1; j <= m; j++) {
      let best = score[(i - 1) * W + j] + SKIP_PDF, h = 2
      const skip = score[i * W + j - 1] + SKIP_SRC
      if (skip > best) { best = skip; h = 3 }
      if (same(i - 1, j - 1)) {
        const d = score[(i - 1) * W + j - 1] + MATCH - (up && have[j - 1].up !== undefined && up[i - 1] !== have[j - 1].up ? 0.1 : 0)
        if (d >= best) { best = d; h = 1 }
      }
      score[i * W + j] = best; how[i * W + j] = h
    }
  }
  let endJ = 0, top = -Infinity, ties = 0
  // how far a match ending at j starts from `near` (about n words back), where the text begins: a match before it is further off
  const dist = (j: number) => { const d = have[Math.max(0, j - n)].from - near; return d >= 0 ? d : -3 * d }
  for (let j = 1; j <= m; j++) {
    const s = score[n * W + j]
    if (s > top) ties = 1; else if (s === top) ties++
    if (s > top || (s === top && dist(j) < dist(endJ))) { top = s; endJ = j }
  }
  let i = n, j = endJ, matched = 0, lo = -1, hi = -1
  const pairs = new Array<number>(n).fill(-1) // which source word each PDF word matched
  while (i > 0 && j > 0) {
    const h = how[i * W + j]
    if (h === 1) { matched++; pairs[i - 1] = j - 1; if (hi < 0) hi = j - 1; lo = j - 1; i--; j-- }
    else if (h === 2) i--
    else j--
  }
  // enough of the selection found, in about as many source words as it has
  if (lo < 0 || matched < Math.max(1, Math.ceil(n * 0.6)) || hi - lo + 1 > n * 3 + 10) return null
  return { lo, hi, matched, pairs, ties }
}

/** Where `selected` (text from the PDF) is in `src`, near lines `first` to `last` (from SyncTeX). */
export function anchorInSource(src: string, first: number, last: number, selected: string, macros?: Macros): Anchor {
  if (last < first) [first, last] = [last, first]
  const fallback = (): Anchor => {
    const [a, b] = lineSpan(src, first, last)
    const line = src.slice(a, b)
    const lead = line.length - line.trimStart().length, trail = line.length - line.trimEnd().length
    return { from: a + lead, to: Math.max(a + lead, b - trail), exact: false }
  }
  const want = pdfWords(selected).slice(0, 400)
  const near = lineSpan(src, first, first)[0]
  // the lines around SyncTeX's, more for a longer selection (a paragraph can be many source lines);
  // then far above them too: text in a table or box is put on the line where the box ends
  const slack = 3 + Math.ceil(want.length / 8)
  for (const [above, below] of [[slack, slack], [200, 20]]) {
    const [a] = lineSpan(src, Math.max(1, first - above), Math.max(1, first - above))
    const [, b] = lineSpan(src, last + below, last + below)
    const have = sourceWords(src, a, b, macros).slice(0, 6000)
    const f = fit(want, have, near)
    if (f) return { from: have[f.lo].from, to: have[f.hi].to, exact: true }
  }
  return fallback()
}

/** Every place in `src` the words of `selected` (text from the PDF) are, nearest the source offset
 *  `near` first, at most `limit`: for a selection whose nearest copy in the source isn't the one
 *  selected (the title's words, which SyncTeX puts on \maketitle's line, are in the abstract too).
 *  output.ts tries each until one would be shown where the selection is. */
export function placesInSource(src: string, selected: string, near: number, macros?: Macros, limit = 20): Anchor[] {
  const want = pdfWords(selected).slice(0, 400), n = want.length
  if (!n) return []
  const have = sourceWords(src, 0, src.length, macros)
  // found by its longest word (not the first or last, which can be cut short, if it has others)
  const p = n > 2 ? 1 + want.slice(1, -1).reduce((best, w, i, ws) => (w.length > ws[best].length ? i : best), 0) : want[1]?.length > want[0].length ? 1 : 0
  const key = want[p], out: Anchor[] = []
  for (let j = 0; j < have.length; j++) {
    if (n > 2 ? have[j].w !== key : !have[j].w.includes(key)) continue
    const lo = Math.max(0, j - p - 5), part = have.slice(lo, Math.min(have.length, j + n - p + 10))
    const f = fit(want, part, have[j].from)
    if (f && !out.some((a) => a.from === part[f.lo].from)) out.push({ from: part[f.lo].from, to: part[f.hi].to, exact: true })
  }
  return out.sort((a, b) => Math.abs(a.from - near) - Math.abs(b.from - near)).slice(0, limit)
}

/** Whether two sets of boxes (one PDF's) overlap anywhere. */
export const overlap = (a: PdfBox[], b: PdfBox[]) => a.some((x) => b.some((y) => x.page === y.page
  && x.x < y.x + y.w && y.x < x.x + x.w && x.y < y.y + y.h && y.y < x.y + x.h))

// ---- a click: the word clicked, in an environment SyncTeX names only the end of ----------------

/** The line of text through (x, y) on a page (from `runs`, as pdfnotes.ts reads them), as words,
 *  and which of them is at x (else the nearest). */
export function wordsAt(runs: TextRun[], x: number, y: number): { words: string[]; at: number } | null {
  const vdist = (r: TextRun) => (y < r.y ? r.y - y : y > r.y + r.h ? y - r.y - r.h : 0)
  const near = runs.filter((r) => r.str.trim())
  if (!near.length) return null
  const min = Math.min(...near.map(vdist))
  if (min > 12) return null // nowhere near text
  const line = near.filter((r) => vdist(r) <= min + 0.5).sort((a, b) => a.x - b.x)
  // the line's text, each character knowing where it is across the page
  let text = ''
  const xs: number[] = []
  for (const r of line) {
    for (let i = 0; i < r.str.length; i++) xs.push(r.x + (r.w * (i + 0.5)) / r.str.length)
    text += r.str + ' '; xs.push(r.x + r.w)
  }
  const found = [...text.matchAll(WORD)]
  if (!found.length) return null
  const gap = (m: RegExpMatchArray) => { const a = xs[m.index!], b = xs[m.index! + m[0].length - 1]; return x < a ? a - x : x > b ? x - b : 0 }
  let at = 0
  found.forEach((m, k) => { if (gap(m) < gap(found[at])) at = k })
  return { words: found.map((m) => word(m[0])), at }
}

/** The body of the environment whose \end is on `line` (1-based), if one is: TeX sets the body of an
 *  environment that reads it whole first (a Beamer frame, amsmath's align, tabularx) once it reaches
 *  the \end, so SyncTeX gives that line for all of it. Null if `line` ends no environment. */
export function environmentEnding(src: string, line: number): { from: number; to: number } | null {
  const [a, b] = lineSpan(src, line, line)
  const end = /\\end\s*\{([^}]+)\}/.exec(src.slice(a, b))
  if (!end) return null
  const to = a + end.index, name = end[1].replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  // its \begin: the nearest before it that no \end of the same name closes (a nested one)
  const marks = [...src.slice(0, to).matchAll(new RegExp(`\\\\(begin|end)\\s*\\{${name}\\}`, 'g'))]
  let depth = 0
  for (let k = marks.length - 1; k >= 0; k--) {
    if (marks[k][1] === 'end') depth++
    else if (depth) depth--
    else return { from: marks[k].index! + marks[k][0].length, to }
  }
  return null
}

/** Where the clicked word (`at` in `words`, the line clicked: wordsAt) is in `body` of src: the
 *  source offset of that word, or of the nearest word of the line found. Null if the line isn't there. */
export function clickInSource(src: string, body: { from: number; to: number }, words: string[], at: number, macros?: Macros): number | null {
  const have = sourceWords(src, body.from, body.to, macros)
  const f = fit(words.slice(0, 200), have, body.from)
  if (!f) return null
  for (let d = 0; d < words.length; d++) {
    for (const k of [at - d, at + d]) if (k >= 0 && k < f.pairs.length && f.pairs[k] >= 0) return have[f.pairs[k]].from
  }
  return have[f.lo].from
}

/** Text SyncTeX can't place (a bibliography made from a .bib file, say): the file that has it, if
 *  any does. Only a close match counts, since there is no line to fall back on. */
export function findAnywhere(files: { name: string; text: string }[], selected: string, macros?: Macros): { file: string; from: number; to: number } | null {
  const want = pdfWords(selected).slice(0, 200)
  if (want.length < 3) return null // a word or two could be anywhere
  let best: { file: string; from: number; to: number; matched: number } | null = null
  for (const { name, text } of files) {
    // a cheap look first: does the file have most of the words at all?
    const folded = fold(text.replace(/-/g, ''))
    if (want.filter((w) => folded.includes(w)).length < want.length * 0.6) continue
    const have = sourceWords(text, 0, text.length, macros).slice(0, 40000)
    const f = fit(want, have, 0)
    if (f && (!best || f.matched > best.matched)) best = { file: name, from: have[f.lo].from, to: have[f.hi].to, matched: f.matched }
  }
  return best && { file: best.file, from: best.from, to: best.to }
}

// ---- the other way: where source text (a comment's) is in the PDF -------------------------------

/** A run of a page's text as PDF.js reads it, with its box in PDF points from the page's top-left. */
export interface TextRun { str: string; x: number; y: number; w: number; h: number; eol: boolean }
/** A box on a page, in PDF points from its top-left. */
export interface PdfBox { page: number; x: number; y: number; w: number; h: number }

const CONTEXT = 8, MAX_CONTEXT = 256 // words either side: at first, and at most

/** `want` (a comment's words) found with the source's words either side of it: the words of `have`
 *  that the comment's own words matched (`mine`), and whether any of its surroundings matched beside
 *  them (`beside`); null if too few of its own were found. CONTEXT words either side at first, twice
 *  as many while that fits more than one place equally well (a sentence written twice), until it fits
 *  one or there are no more; then the copy nearest `near`. */
function inContext(want: Word[], [before, after]: [string, string], have: Word[], near: number, macros?: Macros): { mine: number[]; beside: boolean } | null {
  const bw = sourceWords(before, 0, before.length, macros), aw = sourceWords(after, 0, after.length, macros)
  let found: { mine: number[]; beside: boolean } | null = null
  for (let k = CONTEXT; k <= MAX_CONTEXT; k *= 2) {
    const b = bw.slice(-k), a = aw.slice(0, k)
    if (!b.length && !a.length) break
    const all = [...b, ...want, ...a]
    const f = fit(all.map((w) => w.w), have, near, false, all.map((w) => !!w.up))
    const mine = f?.pairs.slice(b.length, b.length + want.length).filter((j) => j >= 0) ?? []
    if (!f || mine.length < Math.ceil(want.length * 0.6)) break // more of it isn't in the PDF (a figure, a footnote): the last fit stands
    const lo = Math.min(...mine), hi = Math.max(...mine)
    const beside = f.pairs.some((j, i) => j >= 0 && (i < b.length || i >= b.length + want.length) && j >= lo - 2 && j <= hi + 2)
    found = { mine, beside }
    if (f.ties <= 1 || (b.length < k && a.length < k)) break
  }
  return found
}

/** A comment on no words (a symbol, \\triangle say): where it is in the PDF's text, from the words
 *  either side of it in the source, found next to each other (or with a word or two between, which
 *  the symbol may have made: α) and in one place only, as inContext finds them. The characters
 *  between those words, or null. */
function between([before, after]: [string, string], have: Word[], near: number, macros?: Macros): { from: number; to: number } | null {
  const bw = sourceWords(before, 0, before.length, macros), aw = sourceWords(after, 0, after.length, macros)
  let found: { from: number; to: number } | null = null
  for (let k = CONTEXT; k <= MAX_CONTEXT; k *= 2) {
    const b = bw.slice(-k), a = aw.slice(0, k)
    if (!b.length || !a.length) break
    const f = fit([...b, ...a].map((w) => w.w), have, near, false, [...b, ...a].map((w) => !!w.up))
    const x = f?.pairs[b.length - 1] ?? -1, y = f?.pairs[b.length] ?? -1
    if (!f || x < 0 || y <= x || y - x > 3) break // the words either side not found, or not next to each other
    found = { from: have[x].to, to: have[y].from }
    if (f.ties <= 1 || (b.length < k && a.length < k)) break
  }
  return found
}

const NONE: TextRun = { str: '', x: 0, y: 0, w: 0, h: 0, eol: false } // (between pages)

/** Whether `b`, straight after `a` on a line, starts or ends a subscript or superscript: smaller or
 *  larger type, and raised or lowered. Its letters are a word of their own, as in the source:
 *  $\mathrm{arg}_a$ reads "arga" in the PDF's text, and a comment on its "a" went to another "a". */
function script(a: TextRun, b: TextRun): boolean {
  const big = Math.max(a.h, b.h)
  return Math.abs(a.h - b.h) > big * 0.1 && Math.abs((a.y + a.h * 0.76) - (b.y + b.h * 0.76)) > big * 0.1
}
const GAP = 3 // PDF words between two of a comment's that are shaded with them (a citation's numbers); more is something else

/** Where the words of `source` (LaTeX: a comment's text) are on `pages`: a box over each line of
 *  them, or null if too few are found. `near`: SyncTeX's box for its line, preferred when the words
 *  are there more than once. The same matching as a selection's, the other way round: words only
 *  the source has (a label's name, a citation key) and only the PDF has (a citation number) are
 *  allowed for. A word alone must be a whole word in the PDF (a comment on \usepackage{url} isn't on
 *  "curly"), and without SyncTeX's box to look near, a word or two isn't looked for at all.
 *  `around`: the source just before and after it. Its words are matched too, when they can be, so that
 *  of two copies of a word the one in the same surroundings is taken (SyncTeX's box can be a whole
 *  paragraph, and a copy above it, in the abstract say, nearer its top): as many of them as it takes
 *  to tell the copies apart (see inContext). `alone` false: its words count only with some of their
 *  surroundings beside them (a word of the preamble's \title is in the title, not wherever else it is).
 *  Only its own words are shaded, with what is between them when that's a word or two on the same page
 *  (a citation number), not a figure or a page's foot and head between two parts of a paragraph.
 *  `macros`: the project's simple ones, read as they print (\\Aq is the "A?" it makes). */
export function anchorInPdf(source: string, pages: { page: number; runs: TextRun[] }[], near: PdfBox | null, around?: [string, string], alone = true, macros?: Macros): PdfBox[] | null {
  const own = sourceWords(source, 0, source.length, macros).slice(0, 300), want = own.map((w) => w.w)
  if (want.length ? !near && want.length < 3 : !around) return null
  // the pages' text as one string, each character knowing its run
  let text = ''
  const owner: { page: number; run: TextRun; i: number }[] = []
  for (const { page, runs } of pages) {
    let prev: TextRun | null = null
    for (const run of runs) {
      if (prev && !prev.eol && script(prev, run)) { text += ' '; owner.push({ page, run: NONE, i: 0 }) }
      prev = run
      for (let i = 0; i < run.str.length; i++) owner.push({ page, run, i })
      text += run.str
      if (run.eol) { text += '\n'; owner.push({ page, run, i: run.str.length }) }
    }
    text += '\n'; owner.push({ page, run: NONE, i: 0 })
  }
  // words as pdfWords reads them, hyphenated across a line break included, each with its place
  const have: Word[] = [...text.matchAll(/[\p{L}\p{N}]+(?:[-­]\n?[\p{L}\p{N}]+)*/gu)]
    .map((m) => ({ w: word(m[0].replace(/[­\n]/g, '')), from: m.index, to: m.index + m[0].length, up: /^\p{Lu}/u.test(m[0]) }))
  let at = 0
  if (near) { // the first word at or below the top of SyncTeX's line
    const k = have.findIndex((w) => { const o = owner[w.from]; return o.page > near.page || (o.page === near.page && o.run.y + o.run.h >= near.y) })
    if (k >= 0) at = have[k].from
  }
  const spans: [number, number][] = [] // the characters to shade
  if (!want.length) { // no words (\triangle, $\le$): what is between the words either side of it
    const g = around && between(around, have, at, macros)
    if (!g) return null
    let { from, to } = g
    while (from < to && /\s/.test(text[from])) from++
    while (to > from && /\s/.test(text[to - 1])) to--
    if (from === to) { // nothing there in the PDF's text: a mark where it would be
      const { page, run, i } = owner[Math.max(0, from - 1)]
      return run.str.length ? [{ page, x: run.x + (run.w * Math.min(i + 1, run.str.length)) / run.str.length, y: run.y, w: 2, h: run.h }] : null
    }
    spans.push([from, to])
  } else {
    const c = around && inContext(own, around, have, at, macros)
    if (!alone && !c?.beside) return null
    const f = c?.mine ?? fit(want, have, at, false, own.map((w) => !!w.up))?.pairs.filter((j) => j >= 0)
    if (!f?.length) return null
    const js = [...new Set(f)].sort((x, y) => x - y)
    js.forEach((j, k) => {
      const next = js[k + 1]
      const close = next !== undefined && next - j <= GAP + 1 && owner[have[j].from].page === owner[have[next].from].page
      spans.push([have[j].from, close ? have[next].from : have[j].to])
    })
  }
  // a box per line: the characters' share of their run's width
  const boxes: PdfBox[] = []
  for (const [from, to] of spans) {
    for (let c = from; c < to; c++) {
      const { page, run, i } = owner[c]
      if (i >= run.str.length || !run.str.length || /\s/.test(text[c])) continue
      const x = run.x + (run.w * i) / run.str.length, w = run.w / run.str.length
      const last = boxes[boxes.length - 1]
      if (last && last.page === page && Math.abs(last.y - run.y) < run.h / 2 && x <= last.x + last.w + run.h) {
        const right = Math.max(last.x + last.w, x + w)
        last.x = Math.min(last.x, x); last.w = right - last.x
        last.y = Math.min(last.y, run.y); last.h = Math.max(last.h, run.h)
      } else boxes.push({ page, x, y: run.y, w, h: run.h })
    }
  }
  return boxes.length ? boxes : null
}
