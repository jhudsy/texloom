// What a presentation is made of, worked out from the PDF and the LaTeX source: which pages are the
// steps (overlays) of one Beamer frame, whether each page carries its notes beside the slide, and
// each frame's \note text. No DOM here: web/scripts/check-present.mjs checks it on its own.
import { environmentEnding } from '../pdfanchor'

/** Where the notes are on each page of a PDF made with Beamer's `show notes on second screen`. */
export type Side = 'right' | 'left' | 'top' | 'bottom'

/** The notes' side if the PDF has them beside each slide: Beamer's option (in any of `sources`; right
 *  if it names none), confirmed by the page's shape (twice as wide, or as tall, as a slide). Without the
 *  option in the source (it may be set somewhere else), a page over twice as wide as tall is taken for
 *  slide and notes side by side, as Beamer makes them by default. */
export function notesSide(sources: string[], w: number, h: number): Side | null {
  let side: Side | null = null
  for (const s of sources) {
    const m = /^[^%\n]*\\setbeameroption\s*\{\s*show notes on second screen\s*(?:=\s*(right|left|top|bottom)\s*)?\}/m.exec(s)
    if (m) { side = (m[1] as Side | undefined) ?? 'right'; break }
  }
  if (side === 'top' || side === 'bottom') return h / w > 1.2 ? side : null
  return w / h > 2.1 ? side ?? 'right' : null
}

/** Where a page is in the talk: its frame, and which of the frame's steps it is. */
export interface Step { frame: number; frames: number; step: number; steps: number }

/** Each page's frame and step. Beamer gives every page of a frame (its overlays) the frame's number
 *  as the page label; without labels, every page is a frame of its own. */
export function steps(labels: string[] | null, pages: number): Step[] {
  const frameOf: number[] = []
  let frame = 0
  for (let i = 0; i < pages; i++) {
    if (!labels || i === 0 || labels[i] !== labels[i - 1]) frame++
    frameOf.push(frame)
  }
  return frameOf.map((f, i) => {
    const first = frameOf.indexOf(f)
    return { frame: f, frames: frame, step: i - first + 1, steps: frameOf.lastIndexOf(f) - first + 1 }
  })
}

/** A \note: its text as plain text (maths kept as written), whether it was a \note[item] (a point in a
 *  list), and its overlay specification (\note<2>{…}: shown on step 2 only), if it has one. */
export interface Note { text: string; item: boolean; spec?: string }

/** Whether an overlay specification (Beamer's: "2", "2-", "-3", "1,3-4", "2-| handout:0") includes `step`.
 *  One it doesn't understand (with + or .) includes every step. */
export function onStep(spec: string | undefined, step: number): boolean {
  if (!spec) return true
  const parts = spec.split('|')[0].split(',').map((p) => p.trim()).filter(Boolean)
  if (!parts.length || parts.some((p) => !/^\d*-?\d*$/.test(p))) return true
  return parts.some((p) => {
    const [a, b] = p.includes('-') ? p.split('-') : [p, p]
    return step >= (a ? +a : 1) && step <= (b ? +b : Infinity)
  })
}

/** The notes of a page, from the source lines SyncTeX says are on it (`lines`): those of the frame
 *  whose \end{frame} is among them (SyncTeX gives that line for everything in a frame). Null if no
 *  frame is (the page isn't a Beamer frame, or SyncTeX had nothing for it). */
export function pageNotes(lines: { file: string; line: number }[], text: (file: string) => string | null): Note[] | null {
  for (const { file, line } of lines) {
    const src = text(file)
    const notes = src == null ? null : frameNotes(src, line)
    if (notes) return notes
  }
  return null
}

/** A frame by its place in a file, which edits to its notes don't change (its line can): the file, and
 *  which \end{frame} of the file's it is (0 for the first). */
export interface FrameRef { file: string; n: number }

/** The frame of a page, from the source lines SyncTeX says are on it: the frame whose \end{frame} is
 *  among them. Null if none is. */
export function pageFrame(lines: { file: string; line: number }[], text: (file: string) => string | null): FrameRef | null {
  for (const { file, line } of lines) {
    const src = text(file)
    if (src == null || !frameNotes(src, line)) continue
    const [, end] = lineBounds(src, line)
    return { file, n: frameEnds(src).filter((at) => at < end).length - 1 }
  }
  return null
}

/** The notes of a frame, from its file's text as it is now. Null if the file has no such frame (any more). */
export function notesOfFrame(ref: FrameRef, text: (file: string) => string | null): Note[] | null {
  const src = text(ref.file)
  const at = src == null ? undefined : frameEnds(src)[ref.n]
  return at === undefined ? null : frameNotes(src!, src!.slice(0, at).split('\n').length)
}

/** Where each \end{frame} of src is (outside comments). */
const frameEnds = (src: string) => [...noComments(src).matchAll(/\\end\s*\{frame\}/g)].map((m) => m.index)

/** A line's (1-based) start and end in src. */
function lineBounds(src: string, line: number): [number, number] {
  let a = 0
  for (let n = 1; n < line; n++) { const e = src.indexOf('\n', a); if (e < 0) return [src.length, src.length]; a = e + 1 }
  const e = src.indexOf('\n', a)
  return [a, e < 0 ? src.length : e]
}

/** Which pages of a PDF made with Beamer's `show notes` are notes pages (each after the slide it is for,
 *  for the frames that have notes). A notes page is in its slide's frame (as SyncTeX says) but has its
 *  own page number as its label, where the frame's slides all have the frame's number. */
export function notesPages(labels: string[] | null, frames: (FrameRef | null)[]): boolean[] {
  const out = frames.map(() => false)
  if (!labels) return out
  let slide = 0 // the last slide page (0-based)
  for (let p = 1; p < frames.length; p++) {
    const f = frames[p], g = frames[slide]
    if (f && g && f.file === g.file && f.n === g.n && labels[p] !== labels[slide] && labels[p] === String(p + 1)) out[p] = true
    else slide = p
  }
  return out
}

/** Whether the source turns on Beamer's notes pages (`show notes`, not on a second screen). */
export const showsNotesPages = (sources: string[]) => sources.some((s) => /^[^%\n]*\\setbeameroption\s*\{\s*show notes\s*\}/m.test(s))

/** The \note commands of the frame whose \end{frame} is on `line` (1-based) of `src`: those in its body,
 *  then those after it until the next frame (Beamer gives those to the frame before). Null if that line
 *  ends no frame. */
export function frameNotes(src: string, line: number): Note[] | null {
  const body = environmentEnding(src, line)
  const end = body && /^\\end\s*\{frame\}/.exec(src.slice(body.to))
  if (!body || !end) return null
  const rest = src.slice(body.to + end[0].length)
  const next = noComments(rest).search(/\\begin\s*\{frame\}|\\frame(?![a-zA-Z])|\\againframe(?![a-zA-Z])|\\end\s*\{document\}/)
  return [...notesIn(noComments(src.slice(body.from, body.to))), ...notesIn(noComments(next < 0 ? rest : rest.slice(0, next)))]
}

/** LaTeX with its comments blanked out (same length, so positions keep). */
const noComments = (s: string) => s.replace(/(^|[^\\])(%.*)$/gm, (_, a: string, c: string) => a + ' '.repeat(c.length))

/** The \note[...]<...>{...} commands in s. */
function notesIn(s: string): Note[] {
  const out: Note[] = []
  const re = /\\note(?![a-zA-Z])/g
  for (let m = re.exec(s); m; m = re.exec(s)) {
    let i = m.index + m[0].length, item = false, spec: string | undefined
    const skip = () => { while (/\s/.test(s[i] ?? '')) i++ }
    skip()
    for (let k = 0; k < 2; k++) { // an overlay spec and options, in either order
      const close = s[i] === '<' ? '>' : s[i] === '[' ? ']' : ''
      if (!close) break
      const e = s.indexOf(close, i)
      if (e < 0) break
      if (close === ']') item = /\bitem\b/.test(s.slice(i, e))
      else spec = s.slice(i + 1, e).trim()
      i = e + 1
      skip()
    }
    if (s[i] !== '{') continue
    const end = groupEnd(s, i)
    if (end < 0) continue
    const text = noteText(s.slice(i + 1, end))
    if (text) out.push(spec ? { text, item, spec } : { text, item })
    re.lastIndex = end + 1
  }
  return out
}

/** Where the brace group that opens at `i` closes, or -1. */
function groupEnd(s: string, i: number): number {
  let depth = 0
  for (; i < s.length; i++) {
    if (s[i] === '\\') { i++; continue }
    if (s[i] === '{') depth++
    else if (s[i] === '}' && --depth === 0) return i
  }
  return -1
}

const WORDS: Record<string, string> = { ldots: '…', dots: '…', LaTeX: 'LaTeX', TeX: 'TeX', textendash: '–', textemdash: '—', S: '§' }

/** A note's LaTeX as plain text: commands go (their arguments stay), lists become lines starting
 *  with "• ", and line and paragraph breaks are kept. Maths stays as written (the view renders it). */
export function noteText(latex: string): string {
  const BREAK = '\u0001'
  const maths: string[] = [] // kept aside as written, and put back at the end
  return latex
    .replace(/(?<!\\)(?:\$\$[\s\S]*?\$\$|\$(?:\\.|[^$\\])+\$)|\\\([\s\S]*?\\\)|\\\[[\s\S]*?\\\]/g, (m) => `\u0002${maths.push(m.replace(/\s+/g, ' ')) - 1}\u0003`)
    .replace(/\n[ \t]*\n/g, BREAK)
    .replace(/\\(?:begin|end)\s*\{(?:itemize|enumerate|description)\}/g, BREAK)
    .replace(/\\item(?![a-zA-Z])\s*(?:\[[^\]]*\])?/g, `${BREAK}• `)
    .replace(/\\\\(?:\s*\[[^\]]*\])?|\\(?:par|newline)(?![a-zA-Z])/g, BREAK)
    .replace(/(^|[^\\])~/g, '$1 ')
    .replace(/\\([a-zA-Z]+)\*?/g, (_, name: string) => WORDS[name] ?? '')
    .replace(/(^|[^\\])[{}]+/g, '$1').replace(/(^|[^\\])[{}]+/g, '$1') // (twice: "}}" next to each other)
    .replace(/\\([%&$#_{}])/g, '$1')
    .replace(/\s+/g, ' ')
    .split(BREAK).map((l) => l.trim()).filter((l) => l && l !== '•').join('\n')
    .replace(/\u0002(\d+)\u0003/g, (_, i: string) => maths[+i])
}
