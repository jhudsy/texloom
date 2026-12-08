// Checks web/src/latexlog.ts, the Problems list: LaTeX's own error comes before what follows from it.
import { load, report } from './lib.mjs'

const [{ parseLog }] = await load('src/latexlog.ts')
const bad = []
const eq = (what, got, want) => { if (JSON.stringify(got) !== JSON.stringify(want)) bad.push(`${what}:\n  got  ${JSON.stringify(got)}\n  want ${JSON.stringify(want)}`) }

// LaTeX stopped in an \input file before \bibliography; BibTeX, run anyway, found nothing to do (the log lists it first)
const log = [
  'This is BibTeX, Version 0.99d',
  'The top-level auxiliary file: main.aux',
  'I found no \\bibdata command---while reading file main.aux',
  'I found no \\bibstyle command---while reading file main.aux',
  '(There were 2 error messages)',
  'This is pdfTeX',
  '(./main.tex (/home/web_user/project_dir/sections/proof.tex [8]',
  '! Missing $ inserted.',
  '<inserted text> ',
  '                $',
  'l.138 ',
].join('\n')
const errors = parseLog(log, ['paper/main.tex', 'sections/proof.tex']).filter((p) => p.severity === 'error')
eq('LaTeX’s error first, where it is', [errors[0].file, errors[0].line, errors[0].message], ['sections/proof.tex', 138, 'Missing $ inserted.'])
eq('then BibTeX’s, which follow from it', errors.slice(1).map((p) => p.message), ['BibTeX: I found no \\bibdata command', 'BibTeX: I found no \\bibstyle command'])
// the in-browser engine's log: TeX, BibTeX, TeX twice. Only the last TeX run's warnings (the first two saw no
// bibliography yet), with BibTeX's
const runs = [
  '$ luahblatex --interaction=nonstopmode paper.tex', '(./paper.tex', 'LaTeX Warning: Citation `a\' on page 1 undefined on input line 3.',
  'LaTeX Warning: There were undefined references.', '', ')',
  '$ bibtex8 --8bit paper.aux', 'Warning--empty journal in b', '(There was 1 warning)',
  '$ luahblatex --interaction=nonstopmode paper.tex', '(./paper.tex', 'LaTeX Warning: Citation `a\' on page 1 undefined on input line 3.', ')',
  '$ luahblatex --interaction=nonstopmode paper.tex', '(./paper.tex', 'LaTeX Warning: Reference `fig\' on page 2 undefined on input line 9.', '', ')',
].join('\n')
eq('a compile’s runs: the last TeX run’s warnings, and BibTeX’s', parseLog(runs, ['paper.tex']).map((p) => p.message),
  [...parseLog('Warning--empty journal in b', ['paper.tex']), ...parseLog('(./paper.tex\nLaTeX Warning: Reference `fig\' on page 2 undefined on input line 9.\n\n)', ['paper.tex'])].map((p) => p.message))
eq('a log of one run is read whole', parseLog('(./m.tex\nLaTeX Warning: Citation `a\' on page 1 undefined on input line 3.\n)', ['m.tex']).length, 1)
eq('a BibTeX error of its own stays first', parseLog("I couldn't open database file refs.bib\n! Undefined control sequence.\nl.3 x", ['m.tex'])[0].message, "BibTeX: I couldn't open database file refs.bib")
eq('the engine’s own fatal error (a font only Metafont makes)', parseLog('(./m.tex\n!pdfTeX error: /bin/busytex (file bbm10): Font bbm10 at 600 not found\n ==> Fatal error occurred, no output PDF file produced!', ['m.tex']).map((p) => [p.severity, p.message]),
  [['error', 'pdfTeX error: (file bbm10): Font bbm10 at 600 not found']])

report('latexlog', bad, 'latexlog: all cases agree')
