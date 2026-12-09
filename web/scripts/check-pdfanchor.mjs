// Checks src/pdfanchor.ts: text selected in a PDF must be found in its LaTeX source, near the
// lines SyncTeX names, despite commands, accents, comments, hyphenation and ligatures; text that
// isn't in the source must fall back to those lines; a bibliography entry must be found in the .bib.
// A click in a Beamer frame (SyncTeX names its \end{frame} for all of it) must find the word clicked.
import { load, report } from './lib.mjs'

const [{ anchorInSource, findAnywhere, anchorInPdf, wordsAt, environmentEnding, clickInSource, placesInSource, overlap, macrosIn, sourceWords }] = await load('src/pdfanchor.ts')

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
// A word that is in the PDF more than once: SyncTeX's box is the whole paragraph, and a copy above it
// (in the abstract) nearer its top than the one commented on, at the paragraph's end. The words
// around it in the source say which (a comment on the intro's "completion" was shaded on the abstract's).
const paper = 'We look at matrix completion with side information.\n\\end{abstract}\n\\section{Introduction}\n' +
  'Many problems can be framed as recovering a matrix, and we take a fresh look at it, which motivates a new algorithm for completion.\n' +
  '\\paragraph{Contributions.} We make three contributions: completion of a matrix with side information, and more.\n'
const paperPage = [{ page: 1, runs: [
  run('We look at matrix completion with side information.', 72, 100, true),
  run('1 Introduction', 72, 130, true),
  run('Many problems can be framed as recovering a matrix, and we take a', 72, 150, true),
  run('fresh look at it, which motivates a new algorithm for completion.', 72, 162, true),
  run('Contributions. We make three contributions: completion of a matrix', 72, 180, true),
  run('with side information, and more.', 72, 192, true),
] }]
const para = { page: 1, x: 72, y: 145, w: 330, h: 30 }
const aroundOf = (k, len) => [paper.slice(paper.lastIndexOf('\n', k - 300) + 1, k), paper.slice(k + len, k + len + 300)]
for (const [what, k, want] of [
  ['the intro\'s "completion", its paragraph\'s last word', paper.indexOf('completion.'), '1:162:342-392'],
  ['"completion" in the abstract', paper.indexOf('completion'), '1:100:162-212'],
  ['"completion" after the paragraph', paper.lastIndexOf('completion'), '1:180:292-342'],
]) {
  const got = covered(anchorInPdf('completion', paperPage, para, aroundOf(k, 'completion'.length)))
  check(`a word twice: ${what}`, got === want, `got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`)
}
// A sentence written twice, the same for more than eight words either side of the word commented on:
// more of the source around it is matched until only one copy fits, whichever SyncTeX's box is nearer.
const S = 'We found that the results hold in general and that the bound is tight for every input we tried in the experiments described above.'
const twice = `Alpha begins here. ${S}\n\nBeta begins here. ${S}\n`
const twicePage = [{ page: 1, runs: [
  run('Alpha begins here. We found that the results hold in general and that the bound is', 72, 100, true),
  run('tight for every input we tried in the experiments described above.', 72, 112, true),
  run('Beta begins here. We found that the results hold in general and that the bound is', 72, 124, true),
  run('tight for every input we tried in the experiments described above.', 72, 136, true),
] }]
const twiceAround = (k) => [twice.slice(0, k), twice.slice(k + 'tight'.length)]
for (const [what, k, near, want] of [
  ['the second copy, SyncTeX\'s box at the first', twice.lastIndexOf('tight'), { page: 1, x: 72, y: 95, w: 330, h: 24 }, '1:136:72-97'],
  ['the first copy, SyncTeX\'s box at the second', twice.indexOf('tight'), { page: 1, x: 72, y: 119, w: 330, h: 24 }, '1:112:72-97'],
]) {
  const got = covered(anchorInPdf('tight', twicePage, near, twiceAround(k)))
  check(`a sentence twice: ${what}`, got === want, `got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`)
}
const t = S.indexOf('tight'), only = [S.slice(0, t), S.slice(t + 5)] // all the source there is around it: the sentence
for (const [y, want] of [[95, '1:112:72-97'], [119, '1:136:72-97']]) {
  const got = covered(anchorInPdf('tight', twicePage, { page: 1, x: 72, y, w: 330, h: 24 }, only))
  check(`nothing more around it to tell them apart: the copy nearest SyncTeX's box (${y})`, got === want, `got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`)
}
// A comment on no words, a symbol (\\triangle): between the words either side of it in the source, next to
// each other in the PDF (or with a word the symbol made between them: α), not the whole line SyncTeX names;
// where the PDF's text has nothing there, a mark at that place.
const sym = 'looks for $R\'\\subseteq A\\times A$ minimising $|R\\,\\triangle\\,R\'|$ such that $T\\in\\sigma(\\langle A,R\'\\rangle)$ and $\\alpha$ holds.\n'
const symPage = (s) => [{ page: 1, runs: [run(s, 72, 100, true)] }]
const symLine = 'looks for R′ ⊆ A × A minimising |R △ R′| such that T ∈ σ(⟨A, R′⟩) and α holds.'
const on = (what) => { const k = sym.indexOf(what); return [sym.slice(k, k + what.length), [sym.slice(0, k), sym.slice(k + what.length)]] }
const lineBox = { page: 1, x: 72, y: 95, w: 400, h: 12 }
for (const [what, page, want] of [
  ['\\triangle', symPage(symLine), '1:100:247-252'],
  ['\\alpha', symPage(symLine), '1:100:422-427'],
  ['\\triangle', symPage(symLine.replace('△ ', '')), '1:100:247-249'], // not in the PDF's text: a mark
]) {
  const [source, around] = on(what)
  const got = covered(anchorInPdf(source, page, lineBox, around))
  check(`a symbol: ${what}${page[0].runs[0].str.includes('△') ? '' : ', not in the PDF’s text'}`, got === want, `got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`)
}
check('a symbol without the source around it: not placed (its line instead)', anchorInPdf('\\triangle', symPage(symLine), lineBox) === null, 'placed')
check('a comment on words not in the PDF still falls back', anchorInPdf('\\label{sec:x}', paperPage, para, aroundOf(paper.indexOf('Many'), 0)) === null, 'found')

// A paragraph that runs over a page, a figure at the top of the next: only the paragraph's own words are
// shaded, not the page's number, the figure or its caption between its two parts (they were); a citation's
// number between two of its words still is.
const across = [
  { page: 1, runs: [run('Before it. The long paragraph starts here and', 72, 600, true), run('runs to the foot of the page', 72, 612, true), run('1', 300, 700, true)] },
  { page: 2, runs: [run('Figure body alpha beta', 100, 100, true), run('Figure 2: A caption of other words.', 72, 130, true),
    run('and goes on [12] down this page.', 72, 160, true), run('After it.', 72, 172, true)] },
]
{
  const source = 'The long paragraph starts here and\nruns to the foot of the page\nand goes on~\\cite{k} down this page.'
  const got = covered(anchorInPdf(source, across, { page: 1, x: 72, y: 595, w: 300, h: 12 }, ['Before it.\n\n', '\n\nAfter it.']))
  check('a paragraph over two pages, a figure between', got === '1:600:127-297 1:612:72-212 2:160:72-227', `got ${JSON.stringify(got)}`)
}
// A word of the title, commented on in the preamble or selected in the PDF. It's in the abstract too, and
// SyncTeX puts the title on \maketitle's line, below the abstract (acmart, IEEEtran, llncs, elsarticle).
// In the preamble, a word alone is placed only with some of its surroundings beside it, and a selection's
// other copies are found, for output.ts to take the one shown where it was selected.
const front = '\\documentclass{acmart}\n\\usepackage{url}\n\\title{Knowledge Discovery in Large Graphs}\n\\begin{document}\n' +
  '\\begin{abstract}\nWe study knowledge discovery in graphs, and url shortening.\n\\end{abstract}\n\\maketitle\n'
const frontPage = [{ page: 1, runs: [run('Knowledge Discovery in Large Graphs', 100, 80, true),
  run('We study knowledge discovery in graphs, and url shortening.', 72, 140, true)] }]
const TOP = { page: 1, x: 0, y: 0, w: 0, h: 0 }
const inFront = (what, n = 0) => { let k = -1; for (let i = 0; i <= n; i++) k = front.indexOf(what, k + 1); return [front.slice(k, k + what.length), [front.slice(0, k), front.slice(k + what.length)]] }
{
  const [src, around] = inFront('Discovery')
  const got = covered(anchorInPdf(src, frontPage, TOP, around, false))
  check('a word of the preamble\'s \\title: on the title', got === '1:80:150-195', `got ${JSON.stringify(got)}`)
  const [usrc, uaround] = inFront('url')
  check('a word of \\usepackage that the text has too: not placed', anchorInPdf(usrc, frontPage, TOP, uaround, false) === null, 'placed')
  const m = anchorInSource(front, 8, 8, 'Discovery') // the abstract's, the nearest to SyncTeX's line
  const others = placesInSource(front, 'Discovery', m.from)
  const title = front.indexOf('Discovery')
  check('a title word selected in the PDF: its copies in the source', front.slice(m.from, m.to) === 'discovery' && others.some((a) => a.from === title && a.to === title + 9), JSON.stringify(others))
  check('boxes overlap', overlap([{ page: 1, x: 0, y: 0, w: 10, h: 10 }], [{ page: 1, x: 9, y: 9, w: 5, h: 5 }]) && !overlap([{ page: 1, x: 0, y: 0, w: 10, h: 10 }], [{ page: 2, x: 0, y: 0, w: 5, h: 5 }]), 'wrong')
}

// A double-click in a Beamer frame: SyncTeX gives the \end{frame} line for everything in it (what
// pdfLaTeX writes: see output.ts), so the clicked word is looked for in the frame's body.
const slides = `\\documentclass{beamer}
\\begin{document}
\\begin{frame}{A first frame}
  Some opening words here, the point.
  \\begin{itemize}
    \\item The first point
    \\item<2-> The \\alert{second} point
  \\end{itemize}
  Closing words: the point.
\\end{frame}
\\begin{frame}[fragile]{Verbatim}
  Plain text here.
\\begin{verbatim}
code
\\end{verbatim}
\\end{frame}
\\end{document}
`
const sLine = (s) => slides.split('\n').findIndex((l) => l.includes(s)) + 1
const slide = [
  run('A first frame', 20, 10, true),
  run('Some opening words here, the point.', 20, 40, true),
  run('▶', 25, 55), run('The first point', 35, 55, true),
  run('▶', 25, 70), run('The second point', 35, 70, true),
  run('Closing words: the point.', 20, 90, true),
]
const clickCases = [
  // [where (x, y), the line SyncTeX gives, the source line expected and the text there]
  ['"second"', 35 + 5 * 6, 75, '\\end{frame}', 'The \\alert{second}', 'second'],
  ['"point" of the first item', 35 + 5 * 12, 60, '\\end{frame}', '\\item The first', 'point'],
  ['"point" in the closing words', 20 + 5 * 21, 95, '\\end{frame}', 'Closing', 'point'],
  ['the title', 30, 15, '\\end{frame}', 'A first frame', 'first'],
  ['beside the text, on its line', 400, 45, '\\end{frame}', 'Some opening', 'point'],
  ['the bullet', 26, 75, '\\end{frame}', 'The \\alert{second}', 'The'],
]
for (const [what, x, y, said, line, text] of clickCases) {
  const body = environmentEnding(slides, sLine(said))
  const w = wordsAt(slide, x, y)
  const at = body && w ? clickInSource(slides, body, w.words, w.at) : null
  const l = at == null ? 0 : slides.slice(0, at).split('\n').length
  check(`a click on ${what}`, at != null && l === sLine(line) && slides.startsWith(text, at), `got line ${l}: ${JSON.stringify(at == null ? null : slides.slice(at, at + 12))}`)
}
// the second frame's text is in its body (in the PDF it comes from a .vrb file SyncTeX names instead)
const frag = environmentEnding(slides, sLine('\\end{frame}') + 6)
check('a [fragile] frame', frag && clickInSource(slides, frag, ['plain', 'text', 'here'], 1) === slides.indexOf('text here'), JSON.stringify(frag))
check('a line that ends no environment', environmentEnding(slides, sLine('Closing')) === null, 'found one')
const nested = 'a\n\\begin{x}\nouter\n\\begin{x}\ninner\n\\end{x}\nafter\n\\end{x}\n'
const nb = environmentEnding(nested, 8)
check('a nested environment of the same name', nb && nested.slice(nb.from, nb.to).includes('outer') && nested.slice(nb.from, nb.to).includes('after'), JSON.stringify(nb))
check('words not in the frame', clickInSource(slides, environmentEnding(slides, 10), ['nothing', 'like', 'this'], 1) === null, 'found')
check('a click far from any text', wordsAt(slide, 20, 300) === null, 'found words')

// A comment on a subscript: $\mathrm{arg}_a$ is "arg" then a smaller, lowered "a", straight after it
// in the PDF's text ("arga"); the comment went to the next "a" that fitted its surroundings. And of
// "a" and "A" ($a \in A$, where the source has only \Aq), the "a".
const mathSrc = 'We restrict constraints to atoms of uncertain elements ($\\arga{a}$ for $a\\in\\Aq$, $\\atta{a,b}$ for $(a,b)\\in\\Rq$). This is no loss.'
const at = (size, base) => ({ y: base - size * 0.8, h: size * 1.05 })
const piece = (str, x, size, base, eol = false) => ({ str, x, ...at(size, base), w: str.length * size * 0.5, eol })
const mathPage = [{ page: 1, runs: [
  piece('We restrict constraints to atoms of uncertain', 72, 10, 100, true),
  piece('elements (arg', 72, 10, 112), piece('a', 131, 7, 114), piece(' ', 134, 10, 112), piece('for', 139, 10, 112), piece(' ', 154, 10, 112),
  piece('a', 159, 10, 112), piece(' ', 164, 10, 112), piece('∈', 169, 10, 112), piece(' ', 174, 10, 112), piece('A', 179, 10, 112), piece('?', 184, 7, 114),
  piece(', att', 188, 10, 112), piece('a,b', 213, 7, 114), piece(' for (a, b) ∈ R', 224, 10, 112), piece('?', 299, 7, 114), piece('). This is no loss.', 303, 10, 112, true),
] }]
const mathNear = { page: 1, x: 72, y: 90, w: 400, h: 30 }
const mathAround = (s) => { const k = mathSrc.indexOf(s); return [mathSrc.slice(0, k), mathSrc.slice(k + s.length)] }
const xOf = (bs) => bs?.length === 1 ? bs[0].x : bs
check('a comment on a subscript is on it', xOf(anchorInPdf('$\\arga{a}$', mathPage, mathNear, mathAround('$\\arga{a}$'))) === 131,
  JSON.stringify(anchorInPdf('$\\arga{a}$', mathPage, mathNear, mathAround('$\\arga{a}$'))))
check('a comment on $a\\in\\Aq$ is on its "a", not the "A"', xOf(anchorInPdf('$a\\in\\Aq$', mathPage, mathNear, mathAround('$a\\in\\Aq$'))) === 159,
  JSON.stringify(anchorInPdf('$a\\in\\Aq$', mathPage, mathNear, mathAround('$a\\in\\Aq$'))))
check('a subscript of two letters is a word of its own', JSON.stringify(anchorInPdf('$\\atta{a,b}$', mathPage, mathNear, mathAround('$\\atta{a,b}$'))?.map((b) => b.x)) === '[213]',
  JSON.stringify(anchorInPdf('$\\atta{a,b}$', mathPage, mathNear, mathAround('$\\atta{a,b}$'))))

// The project's simple macros, read as they print: \Aq is the "A" it makes, \arga{a} is "arg a".
// Ones that compute what they print, define things or use internals are left as they were.
const defs = `\\newcommand{\\arga}[1]{\\mathrm{arg}_{#1}}\\newcommand{\\atta}[1]{\\mathrm{att}_{#1}}
\\newcommand{\\Aq}{A^?}\\newcommand{\\Rq}{R^?}\\newcommand\\sys{TeXLoom\\xspace}\\DeclareMathOperator{\\dom}{dom}
\\newcommand{\\pair}[2]{(#1, #2)}\\newcommand{\\twice}{\\sys\\sys}\\newcommand{\\loop}{\\loop x}
\\newcommand{\\maybe}[1]{\\ifx#1\\empty none\\else #1\\fi}\\makeatletter\\newcommand{\\inner}{\\@title}\\makeatother
\\newcommand{\\opt}[2][x]{#1#2}\\def\\counted{\\the\\value{page}}`
const ms = macrosIn([defs])
check('simple macros are read; ones that compute, use internals or take an optional argument are not',
  JSON.stringify([...ms.keys()].sort()) === JSON.stringify(['\\Aq', '\\Rq', '\\arga', '\\atta', '\\dom', '\\loop', '\\pair', '\\sys', '\\twice']), JSON.stringify([...ms.keys()]))
const read = (t) => sourceWords(t, 0, t.length, ms).map((w) => `${w.w}@${w.from}-${w.to}`).join(' ')
check('a macro reads as it prints, its words on its call', read('x \\arga{a} y') === 'x@0-1 arg@2-10 a@2-10 y@11-12', read('x \\arga{a} y'))
check('arguments in braces or not, macros in macros, and one that calls itself stops',
  read('\\pair{u}v \\twice \\loop') === 'u@0-9 v@0-9 texloom@10-16 texloom@10-16 x@17-22 x@17-22 x@17-22 x@17-22', read('\\pair{u}v \\twice \\loop'))
check('without the macros, as before', sourceWords('x \\arga{a} y').map((w) => w.w).join(' ') === 'x a y', 'changed')
check('a macro missing its argument is left as it is', read('\\pair{u}') === 'u@6-7', read('\\pair{u}'))
const withMacros = (s) => xOf(anchorInPdf(s, mathPage, mathNear, mathAround(s), true, ms))
check('with the macros: a comment on \\Aq is on its "A"', withMacros('\\Aq') === 179, JSON.stringify(anchorInPdf('\\Aq', mathPage, mathNear, mathAround('\\Aq'), true, ms)))
check('with the macros: on \\arga{a}, "arg" and its subscript', JSON.stringify(anchorInPdf('\\arga{a}', mathPage, mathNear, mathAround('\\arga{a}'), true, ms)?.map((b) => b.x)) === '[122,131]',
  JSON.stringify(anchorInPdf('\\arga{a}', mathPage, mathNear, mathAround('\\arga{a}'), true, ms)))
const sysSrc = 'Intro.\n\\sys is fast, and \\sys is small.\n'
const sys = anchorInSource(sysSrc, 2, 2, 'TeXLoom is small', ms)
check('a selection of what a macro printed is found in the source', sys.exact && sysSrc.slice(sys.from, sys.to) === '\\sys is small', JSON.stringify(sysSrc.slice(sys.from, sys.to)))

report('pdfanchor', bad, `pdfanchor: all ${cases.length + 2 + pdfCases.length + 12 + 5 + clickCases.length + 17} cases found where they should be`)
