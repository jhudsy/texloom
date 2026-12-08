// Checks rootOf (src/projectfiles.ts): a chapter that names its document, `% !TeX root = …`, has that document compiled
// while it is open, even when its examples show a \documentclass (tcolorbox's manual).
import { load, report } from './lib.mjs'

const [{ rootOf }] = await load('src/projectfiles.ts')
const replica = (files) => ({ files: new Map(Object.entries(files).map(([k, v]) => [k, { toString: () => v }])) })
const doc = '\\documentclass{article}\n\\begin{document}\n\\input{ch/one}\n\\end{document}\n'
const r = replica({
  'main.tex': doc,
  'thesis/thesis.tex': doc,
  'ch/one.tex': '% !TeX root = ../main.tex\n\\section{One}\n',
  'ch/example.tex': '% !TEX root = ../main.tex\n\\begin{verbatim}\n\\documentclass{beamer}\n\\end{verbatim}\n',
  'ch/spaced.tex': '  %  !tex  root=../thesis/thesis.tex  \nText.\n',
  'thesis/ch.tex': '% !TeX root = thesis.tex\nText.\n',
  'ch/missing.tex': '% !TeX root = ../nowhere.tex\nText.\n',
  'ch/notdoc.tex': '% !TeX root = one.tex\nText.\n',
  'ch/outside.tex': '% !TeX root = ../../main.tex\nText.\n',
  'ch/none.tex': '\\section{None}\n',
  'self.tex': '% !TeX root = self.tex\n' + doc,
})
const cases = [
  ['ch/one.tex', 'main.tex', 'a chapter names its document, from its own folder'],
  ['ch/example.tex', 'main.tex', 'one whose examples show a \\documentclass still compiles its document'],
  ['ch/spaced.tex', 'thesis/thesis.tex', 'spelled in any case, with spaces'],
  ['thesis/ch.tex', 'thesis/thesis.tex', 'beside its document'],
  ['ch/missing.tex', null, 'a document not in the project: none'],
  ['ch/notdoc.tex', null, 'a file that is no document: none'],
  ['ch/outside.tex', null, 'above the project: none'],
  ['ch/none.tex', null, 'no comment: none'],
  ['self.tex', null, 'a document naming itself: none (it is compiled as itself)'],
  ['nope.tex', null, 'a file not in the project: none'],
]
const bad = cases.filter(([file, want]) => rootOf(r, file) !== want).map(([file, want, what]) => `${what}: ${file} → ${rootOf(r, file)}, want ${want}`)
report('texroot', bad, `texroot: all ${cases.length} cases agree`)
