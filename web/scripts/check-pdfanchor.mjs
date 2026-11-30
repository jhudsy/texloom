// Checks src/pdfanchor.ts: text selected in a PDF must be found in its LaTeX source, near the
// lines SyncTeX names, despite commands, accents, comments, hyphenation and ligatures; text that
// isn't in the source must fall back to those lines; a bibliography entry must be found in the .bib.
import { load, report } from './lib.mjs'

const [{ anchorInSource, findAnywhere, anchorInPdf }] = await load('src/pdfanchor.ts')

const src = `\\section{Intro}\\label{sec:intro}
% a comment that is not in the PDF: quick brown fox
The \\textbf{quick} brown fox, as Knuth~\\cite{knuth} said,
jumps over the \\emph{lazy} dog in Section~\\ref{sec:end}.
Caf\\'e na\\"{\\i}ve \\c{c}a and Stra\\ss e are spelt with macros.
A well-known over-crediting problem; continuous effort.
The equation $E = mc^2$ holds.
\\begin{tabular}{ll}
alpha & beta \\\\
gamma & delta \\\\
\\end{tabular}
`
const lineOf = (s) => src.split('\n').findIndex((l) => l.includes(s)) + 1
const bad = []
const check = (name, ok, detail) => { if (!ok) bad.push(`${name}: ${detail}`) }
const cases = [
  // [what the PDF selection says, the line SyncTeX gives (first, last), the source text expected, exact?]
  ['quick brown fox, as Knuth [1] said,', 'The \\textbf', 'The \\textbf', 'quick} brown fox, as Knuth~\\cite{knuth} said', true],
  ['uick brown fo', 'The \\textbf', 'The \\textbf', 'quick} brown fox', true], // starts and ends inside words
  ['jumps over the lazy dog in Section 2.', 'jumps', 'jumps', 'jumps over the \\emph{lazy} dog in Section', true],
  ['Café naïve ça and Straße', 'Caf', 'Caf', "Caf\\'e na\\\"{\\i}ve \\c{c}a and Stra\\ss e", true],
  ['well-known over-\ncrediting problem; contin-\nuous effort', 'over-crediting', 'over-crediting', 'well-known over-crediting problem; continuous effort', true],
  ['the ﬁrst ﬂow', 'over-crediting', 'over-crediting', null, false], // not in the source: the line
  ['alpha beta gamma', 'end{tabular}', 'end{tabular}', 'alpha & beta \\\\\ngamma', true], // SyncTeX names the end of the table
]
for (const [sel, a, b, want, exact] of cases) {
  const r = anchorInSource(src, lineOf(a), lineOf(b), sel)
  const got = src.slice(r.from, r.to)
  check(JSON.stringify(sel), r.exact === exact && (want == null || got === want), `got ${JSON.stringify(got)} (exact ${r.exact})`)
  if (!exact) check(`${JSON.stringify(sel)} falls back to its line`, got === src.split('\n')[lineOf(a) - 1].trim(), JSON.stringify(got))
}
const bib = `@article{knuth,\n  author = {Donald E. Knuth},\n  title = {The {\\TeX}book},\n  journal = {Computers and Typesetting},\n  year = 1984\n}\n`
const f = findAnywhere([{ name: 'main.tex', text: src }, { name: 'refs.bib', text: bib }], 'Donald E. Knuth. The TeXbook. Computers and Typesetting, 1984.')
check('bibliography entry in the .bib', f?.file === 'refs.bib' && bib.slice(f.from, f.to).includes('Computers and Typesetting'), JSON.stringify(f))
check('a word or two is not looked for everywhere', findAnywhere([{ name: 'main.tex', text: src }], 'brown fox') === null, 'found')

// The other way (a comment shaded in the PDF): the source text it's on, found among a page's runs of
// text as PDF.js gives them: across a line break with a hyphen, past a citation number the source
// hasn't and a label the PDF hasn't; the copy nearest SyncTeX's line when the words come twice.
const run = (str, x, y, eol = false) => ({ str, x, y, w: str.length * 5, h: 10, eol })
const page1 = [
  run('The quick brown fox, as Knuth [1] said, jumps over the', 72, 100, true),
  run('lazy dog. A well-known over-crediting problem; contin-', 72, 112, true),
  run('uous effort. The quick brown fox again.', 72, 124, true),
]
const page2 = [run('Nothing curly here but the quick brown fox, brave new world.', 72, 100, true)]
const pages = [{ page: 1, runs: page1 }, { page: 2, runs: page2 }]
const boxes = (source, near = null) => anchorInPdf(source, pages, near)
const covered = (bs) => (bs ?? []).map((b) => `${b.page}:${b.y}:${Math.round(b.x)}-${Math.round(b.x + b.w)}`).join(' ')
const pdfCases = [
  // [the source text, SyncTeX's box, the boxes expected]
  ['\\textbf{quick} brown fox, as Knuth~\\cite{knuth} said', null, '1:100:92-262'],
  ['jumps over the \\emph{lazy} dog\\label{dog}', null, '1:100:272-342 1:112:72-112'],
  ['continuous effort', { page: 1, x: 72, y: 107, w: 300, h: 12 }, '1:112:307-342 1:124:72-127'],
  ['quick brown fox', { page: 2, x: 72, y: 95, w: 300, h: 12 }, '2:100:207-282'],
  ['quick brown fox again', { page: 1, x: 72, y: 119, w: 300, h: 12 }, '1:124:157-262'],
  ['$E = mc^2$ holds', null, ''],
  ['\\usepackage{url}', { page: 1, x: 72, y: 95, w: 300, h: 12 }, ''], // a word alone is a whole word: not "curly"
  ['brave new', null, ''], // without SyncTeX's box, a word or two isn't looked for
]
for (const [source, near, want] of pdfCases) {
  const got = covered(boxes(source, near))
  check(`in the PDF: ${JSON.stringify(source)}`, got === want, `got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`)
}
report('pdfanchor', bad, `pdfanchor: all ${cases.length + 2 + pdfCases.length} cases found where they should be`)
