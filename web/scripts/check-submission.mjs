// Checks web/src/submission.ts, the arXiv / journal .zip: which files go in, comment stripping,
// merging into one .tex, and the main file's folder becoming the top level. And the engine a document compiles with
// when none is chosen (src/compile.ts defaultEngine), from the files it uses. And which documents load biblatex
// (src/texscan.ts usesBiblatex: compiling runs biber for them). And the title the project list shows (latexTitle).
import { load, report } from './lib.mjs'

const [{ submission, needsBbl, stripTexComments }, { defaultEngine }, { usesBiblatex, latexTitle, bibCopies }] = await load('src/submission.ts', 'src/compile.ts', 'src/texscan.ts')

const bad = []
const eq = (what, got, want) => { if (JSON.stringify(got) !== JSON.stringify(want)) bad.push(`${what}:\n  got  ${JSON.stringify(got)}\n  want ${JSON.stringify(want)}`) }
const bin = new Uint8Array([1])
const keep = { stripComments: false, oneFile: false }
const zipped = (files, main, bbl = null, opts = keep) => submission(new Map(Object.entries(files)), main, bbl, opts)

// ---- which documents load biblatex ----
{
  const cases = [
    ['\\usepackage{biblatex}', true],
    ['\\usepackage[style=authoryear]{biblatex}', true],
    ['\\RequirePackage[\n  datamodel=acmdatamodel,\n  style=acmauthoryear,\n  backend=biber\n  ]{biblatex}', true], // a JAIR / ACM preamble
    ['\\usepackage [backend=biber] {biblatex}', true],
    ['\\usepackage{csquotes,biblatex}', true],
    ['\\usepackage{biblatex-chicago}', true],
    ['% \\usepackage{biblatex}\n\\usepackage{natbib}', false],
    ['\\usepackage{natbib}\n\\bibliography{refs}', false],
    ['\\usepackage{biblatexx}', false],
  ]
  for (const [text, want] of cases) eq(`biblatex in ${JSON.stringify(text)}`, usesBiblatex(text), want)
}

// ---- \bibliography{refs.bib}: bibtex8 looks for refs.bib.bib, so it's given a copy there ----
{
  const copies = (text, paths) => Object.fromEntries(bibCopies(text, paths))
  eq('refs.bib', copies('\\bibliography{refs.bib}', ['main.tex', 'refs.bib']), { 'refs.bib.bib': 'refs.bib' })
  eq('several, one with .bib, in a folder', copies('\\bibliography{ more , ./bib/own.BIB}', ['paper/main.tex', 'paper/bib/own.BIB', 'more.bib']), { 'paper/bib/own.BIB.bib': 'paper/bib/own.BIB' })
  eq('without .bib: none', copies('\\bibliography{refs}', ['refs.bib']), {})
  eq('in a comment: none', copies('% \\bibliography{refs.bib}', ['refs.bib']), {})
  eq('not over a file of that name', copies('\\bibliography{refs.bib}', ['refs.bib', 'refs.bib.bib']), {})
  eq('no such file: none', copies('\\bibliography{refs.bib}', ['main.tex']), {})
  eq('only whole names', copies('\\bibliography{refs.bib}', ['myrefs.bib']), {})
}

// ---- the title the project list shows ----
{
  const macros = '\\newcommand{\\benchmark}{RelBench\\xspace}\n\\newcommand{\\relationmining}{Relation Mining}\n\\newcommand{\\taskname}{Incremental \\relationmining}\n'
  const title = (src, more = []) => latexTitle(src, () => more)
  eq('title: the document’s macros, in another file, one inside another',
    title('\\input{macros}\n\\title{\\benchmark{}: A benchmark for \\taskname{}}', [macros]), 'RelBench: A benchmark for Incremental Relation Mining')
  eq('title: macros in the main file', title(macros + '\\title{\\benchmark: A benchmark}'), 'RelBench: A benchmark')
  eq('title: \\def and \\NewDocumentCommand', title('\\def\\tool{TeXLoom}\\NewDocumentCommand{\\web}{}{in the browser}\n\\title{\\tool{} \\web}'), 'TeXLoom in the browser')
  eq('title: [0] is no arguments', title('\\newcommand\\x[0]{Ex}\\title{\\x}'), 'Ex')
  eq('title: a macro with arguments isn’t written out', title('\\newcommand{\\f}[1]{F#1}\\title{\\f{x} Study}'), 'x Study')
  eq('title: \\providecommand doesn’t replace', title('\\newcommand{\\n}{One}\\providecommand{\\n}{Two}\\title{\\n}'), 'One')
  eq('title: one that names itself stops', typeof title('\\newcommand{\\loop}{a \\loop}\\title{\\loop}'), 'string')
  eq('title: a note on it left out', title('\\title{A Study\\thanks{Funded by {X}.}}'), 'A Study')
  eq('title: a commented-out one skipped', title('% \\title{Old}\n\\title{New}'), 'New')
  eq('title: braces inside braces', title('\\title{\\textbf{\\emph{Deep}} title}'), 'Deep title')
  eq('title: escaped characters', title('\\title{Cats \\& Dogs: 50\\% of \\LaTeX{} users}'), 'Cats & Dogs: 50% of LaTeX users')
  eq('title: a short title in brackets', title('\\title[Short]{The Long One}'), 'The Long One')
  eq('title: none', title('\\begin{document}'), undefined)
}

// ---- which files go in ----
{
  const files = {
    'main.tex': '\\documentclass{article}\n\\usepackage{mystyle}\n\\graphicspath{{figs/}}\n\\begin{document}\n\\input{intro}\n\\include{chapters/two}\n\\includegraphics[width=1cm]{plot}\n% \\input{old}\n\\bibliographystyle{plain}\n\\bibliography{refs}\n\\end{document}\n',
    'mystyle.sty': '\\RequirePackage{helper}\n',
    'helper.sty': '',
    'intro.tex': 'Intro \\includegraphics{figs/photo.jpg}\n',
    'chapters/two.tex': 'Two\n',
    'figs/plot.pdf': bin, 'figs/photo.jpg': bin, 'figs/unused.png': bin,
    'old.tex': 'old\n', 'refs.bib': '@book{a,}', 'notes.txt': 'x',
    'main.aux': 'x', 'main.log': 'x', 'main.pdf': bin, 'main.synctex.gz': bin, 'main.bbl': 'old bbl',
    '00README.json': '{}',
  }
  const s = zipped(files, 'main.tex', 'BBL')
  eq('files in, with a .bbl', [...s.files.keys()].sort(), ['00README.json', 'chapters/two.tex', 'figs/photo.jpg', 'figs/plot.pdf', 'helper.sty', 'intro.tex', 'main.bbl', 'main.tex', 'mystyle.sty'])
  eq('the compiled .bbl, not the project’s', s.files.get('main.bbl'), 'BBL')
  eq('left out', s.leftOut, ['figs/unused.png', 'main.aux', 'main.log', 'main.pdf', 'main.synctex.gz', 'notes.txt', 'old.tex', 'refs.bib'])
  eq('without a .bbl, the .bib goes in', zipped(files, 'main.tex', null).files.has('refs.bib'), true)
  eq('needs a .bbl with \\bibliography', needsBbl(new Map(Object.entries(files)), 'main.tex'), true)
  eq('no .bbl needed with thebibliography', needsBbl(new Map([['m.tex', '\\begin{thebibliography}{1}\\end{thebibliography}\n% \\bibliography{x}']]), 'm.tex'), false)
  eq('biblatex needs one', needsBbl(new Map([['m.tex', '\\usepackage{biblatex}\n\\addbibresource{r.bib}']]), 'm.tex'), true)
  // \graphicspath for the whole document: a class's logo is found in the folder the main file names, and so is one named
  // in a file read before the folder is set (arXiv 2612.11492)
  const g = zipped({ 'p.tex': '\\documentclass{USG}\n\\input{pre}\n\\graphicspath{{./images/}}\n', 'USG.cls': '\\includegraphics{Wiley_logo.eps}',
    'pre.tex': '\\includegraphics{early}', 'images/Wiley_logo.eps': bin, 'images/early.pdf': bin, 'images/unused.png': bin }, 'p.tex')
  eq('a \\graphicspath set in the main file holds in a class, and for names read before it', [...g.files.keys()].sort(), ['USG.cls', 'images/Wiley_logo.eps', 'images/early.pdf', 'p.tex', 'pre.tex'])
  eq('a cycle of \\input ends', [...zipped({ 'a.tex': '\\input{b}', 'b.tex': '\\input{a}' }, 'a.tex').files.keys()].sort(), ['a.tex', 'b.tex'])
}

// ---- a main file in a folder ----
{
  const s = zipped({ 'paper/main.tex': '\\input{sec}\\includegraphics{img/a}', 'paper/sec.tex': 's', 'paper/img/a.png': bin, 'other/x.tex': '' }, 'paper/main.tex', 'B')
  eq('rebased to the main file’s folder', [s.main, [...s.files.keys()].sort()], ['main.tex', ['img/a.png', 'main.bbl', 'main.tex', 'sec.tex']])
  const t = zipped({ 'paper/main.tex': '\\includegraphics{../shared/a}', 'shared/a.pdf': bin }, 'paper/main.tex')
  eq('kept as it is when a file is outside', [t.main, [...t.files.keys()].sort()], ['paper/main.tex', ['paper/main.tex', 'shared/a.pdf']])
  // named from the project's top, as Overleaf compiles (TeX looks there after the main file's folder): they join it
  const top = { 'arXiv/main.tex': '\\usepackage{arxiv}\\input{abstract}\\input{related work}\\include{sections/intro}\\bibliography{biblio}',
    'arXiv/arxiv.sty': '', 'abstract.tex': 'A', 'related work.tex': 'R', 'sections/intro.tex': '\\includegraphics{figs/x}', 'figs/x.png': bin,
    'biblio.bib': '', 'KR/main.tex': '', 'contribution.tex': 'unused' }
  const u = zipped(top, 'arXiv/main.tex', 'B')
  eq('files from the top join the main file’s folder', [u.main, [...u.files.keys()].sort()],
    ['main.tex', ['abstract.tex', 'arxiv.sty', 'figs/x.png', 'main.bbl', 'main.tex', 'related work.tex', 'sections/intro.tex']])
  eq('  the .bib is left out (there’s a .bbl), and unused files', u.leftOut, ['KR/main.tex', 'biblio.bib', 'contribution.tex'])
  const one = zipped(top, 'arXiv/main.tex', 'B', { stripComments: false, oneFile: true })
  eq('  one file: what the top gives is merged in', [one.files.get('main.tex').includes('A') && one.files.get('main.tex').includes('R'), one.merged], [true, ['abstract.tex', 'related work.tex', 'sections/intro.tex']])
  const both = zipped({ 'p/main.tex': '\\input{a}\\input{b}', 'p/a.tex': 'beside', 'a.tex': 'top', 'b.tex': 'top' }, 'p/main.tex')
  eq('  kept as it is when a file from the top has the name of one beside it', [both.main, [...both.files.keys()].sort()], ['p/main.tex', ['a.tex', 'b.tex', 'p/a.tex', 'p/main.tex']])
}

// ---- comments ----
const strip = (s) => stripTexComments(s)
eq('a comment-only line goes', strip('a\n% gone\n  % gone too\nb'), 'a\nb')
eq('a trailing comment leaves %', strip('text % note\nx'), 'text %\nx')
eq('\\% is a percent sign', strip('50\\% off % note'), '50\\% off %')
eq('\\\\% is a line break then a comment', strip('a\\\\% note'), 'a\\\\%')
eq('\\verb keeps its %', strip('\\verb|50%| and % note'), '\\verb|50%| and %')
eq('\\url keeps its %', strip('\\url{a%20b} % note'), '\\url{a%20b} %')
eq('\\href keeps its %', strip('\\href{http://x/%41}{y} % note'), '\\href{http://x/%41}{y} %')
eq('verbatim is left alone', strip('\\begin{verbatim}\n% kept\n\\end{verbatim}\n% gone'), '\\begin{verbatim}\n% kept\n\\end{verbatim}')
eq('lstlisting is left alone', strip('\\begin{lstlisting}\nx = 1 % kept\n\\end{lstlisting}'), '\\begin{lstlisting}\nx = 1 % kept\n\\end{lstlisting}')
eq('a comment environment goes', strip('a\n\\begin{comment}\nsecret\n\\end{comment}\nb'), 'a\nb')
eq('blank lines stay (paragraphs)', strip('a\n\n% c\n\nb'), 'a\n\n\nb')
{
  const s = zipped({ 'm.tex': '\\usepackage{p}\nx % c\n', 'p.sty': '% kept in packages\n' }, 'm.tex', null, { stripComments: true, oneFile: false })
  eq('only .tex files are stripped', [s.files.get('m.tex'), s.files.get('p.sty')], ['\\usepackage{p}\nx %\n', '% kept in packages\n'])
}

// ---- one file ----
{
  const files = {
    'main.tex': '\\documentclass{article}\n\\begin{document}\n\\input{a}\n% \\input{a}\n\\include{b}\n\\bibliography{refs}\n\\end{document}\n',
    'a.tex': 'A text', 'b.tex': 'B text\n', 'refs.bib': '',
  }
  const s = zipped(files, 'main.tex', '\\begin{thebibliography}{1}\\end{thebibliography}\n', { stripComments: false, oneFile: true })
  eq('merged, with the BibTeX .bbl inlined', [...s.files.keys()], ['main.tex'])
  eq('merged text', s.files.get('main.tex'), '\\documentclass{article}\n\\begin{document}\nA text\n\n% \\input{a}\n\\clearpage\nB text\n\\clearpage\n\n\\begin{thebibliography}{1}\\end{thebibliography}\n\n\\end{document}\n')
  eq('merged files listed', s.merged, ['a.tex', 'b.tex'])
  const bl = zipped({ 'main.tex': '\\usepackage{biblatex}\n\\addbibresource{refs.bib}\n\\input{a}\n\\printbibliography', 'a.tex': 'A', 'refs.bib': '' }, 'main.tex', 'BBL', { stripComments: false, oneFile: true })
  eq('biblatex keeps its .bbl', [...bl.files.keys()].sort(), ['main.bbl', 'main.tex'])
  const sub = zipped({ 'main.tex': '\\subfile{s}', 's.tex': '\\documentclass[main]{subfiles}\n\\begin{document}\nS\n\\end{document}\n' }, 'main.tex', null, { stripComments: false, oneFile: true })
  eq('a subfile’s body is merged', sub.files.get('main.tex'), '\nS\n')
}

{
  const doc = (body) => `\\documentclass{article}\n${body}\n\\begin{document}\nx\n\\end{document}\n`
  const files = new Map(Object.entries({ 'paper.tex': doc('\\usepackage{mystyle}'), 'mystyle.sty': '\\RequirePackage{markdown}',
    'slides.tex': doc('\\usepackage{fontspec}'), 'cjk/main.tex': doc('\\usepackage{xeCJK}'), 'plain.tex': doc('') }))
  eq('engine: a package the document loads through its own .sty', defaultEngine(files, 'paper.tex'), 'lualatex')
  eq('engine: fontspec', defaultEngine(files, 'slides.tex'), 'xelatex')
  eq('engine: not from another document in the project', defaultEngine(files, 'plain.tex'), 'pdflatex')
  const one = (pre) => defaultEngine(new Map([['m.tex', doc(pre)]]), 'm.tex')
  eq('engine: polyglossia', one('\\usepackage{polyglossia}'), 'xelatex')
  eq('engine: unicode-math', one('\\usepackage{amsmath,unicode-math}'), 'xelatex')
  eq('engine: luatexja', one('\\usepackage{luatexja-fontspec}'), 'lualatex')
  eq('engine: babel alone stays pdfLaTeX', one('\\usepackage[english]{babel}'), 'pdflatex')
  const acm = new Map([['m.tex', '\\documentclass{acmart}\n\\begin{document}\nx\n\\end{document}\n'],
    ['acmart.cls', '\\ifxetex\n  \\RequirePackage{unicode-math}\n\\else\n  \\RequirePackage{libertine}\n\\fi\n']])
  eq('engine: a class that loads unicode-math only on XeTeX (acmart) stays pdfLaTeX', defaultEngine(acm, 'm.tex'), 'pdflatex')
  eq('engine: a .sty that tests for LuaTeX doesn’t choose it', defaultEngine(new Map([['m.tex', doc('\\usepackage{mine}')],
    ['mine.sty', '\\RequirePackage{iftex}\\ifluatex\\RequirePackage{luacode}\\fi']]), 'm.tex'), 'pdflatex')
  // `% !TeX program = …`: an engine by name, nothing more; the project's own choice (r.meta) is checked before this.
  const named = (first, body = '') => defaultEngine(new Map([['m.tex', first + '\n' + doc(body)]]), 'm.tex')
  eq('engine: named in a magic comment', named('% !TeX program = xelatex'), 'xelatex')
  eq('engine: named in any case, TeXShop’s TS-program, with spaces', named('  %  !TEX  TS-program=LuaLaTeX  '), 'lualatex')
  eq('engine: a named engine wins over packages', named('% !TeX program = pdflatex', '\\usepackage{fontspec}'), 'pdflatex')
  eq('engine: plain TeX names map to the LaTeX engine', named('% !TeX program = xetex'), 'xelatex')
  for (const hostile of ['% !TeX program = pdflatex --shell-escape', '% !TeX program = xelatex; rm -rf ~', '% !TeX program = bash',
    '% !TeX program = /usr/bin/lualatex', '% !TeX program = latexmk', '% !TeX program = constructor', '% !TeX program = toString',
    '\\def\\x{1} % !TeX program = xelatex', '%% !TeX program = xelatex extra']) {
    eq(`engine: not named by ${JSON.stringify(hostile)}`, named(hostile, '\\usepackage{fontspec}'), 'xelatex')
    eq(`engine: not named by ${JSON.stringify(hostile)} (plain)`, named(hostile), 'pdflatex')
  }
  eq('engine: only near the file’s start', named('%\n'.repeat(3000) + '% !TeX program = xelatex'), 'pdflatex')
}

report('submission', bad, 'submission: all cases agree')
