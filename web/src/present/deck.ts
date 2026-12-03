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

/** A \note: its text as plain text, and whether it was a \note[item] (a point in a list). */
export interface Note { text: string; item: boolean }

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
    let i = m.index + m[0].length, item = false
    const skip = () => { while (/\s/.test(s[i] ?? '')) i++ }
    skip()
    for (let k = 0; k < 2; k++) { // an overlay spec and options, in either order
      const close = s[i] === '<' ? '>' : s[i] === '[' ? ']' : ''
      if (!close) break
      const e = s.indexOf(close, i)
      if (e < 0) break
      if (close === ']') item = /\bitem\b/.test(s.slice(i, e))
      i = e + 1
      skip()
    }
    if (s[i] !== '{') continue
    const end = groupEnd(s, i)
    if (end < 0) continue
    const text = noteText(s.slice(i + 1, end))
    if (text) out.push({ text, item })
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
 *  with "• ", and line and paragraph breaks are kept. Maths stays as written. */
export function noteText(latex: string): string {
  const BREAK = '\u0001'
  return latex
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
}
