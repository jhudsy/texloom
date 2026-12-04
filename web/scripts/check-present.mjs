// Checks src/present/deck.ts (presenting): each frame's \note text found from the line SyncTeX names
// (its \end{frame}), with notes after the frame given to it; notes as plain text; overlays grouped
// into frames by Beamer's page labels; and slides with their notes beside them told by the option and
// the page's shape. And src/present/pdfobjects.ts: each page's transition, time on show, movies and links to them,
// read from a pdfLaTeX PDF (scripts/pdfview-fixture/media.pdf). And src/present/slideshow.ts: a number typed, then
// Enter, goes to that frame (and Beamer's “go to page” asks for one); links followed, and back and forward. The browser end is scripts/check_web_present.py.
import { readFileSync } from 'node:fs'
import { browser, load, report } from './lib.mjs'

browser() // (slideshow.ts's texts: i18n reads the language chosen)

const [{ frameNotes, pageFrame, notesOfFrame, notesPages, showsNotesPages, onStep, noteText, steps, notesSide }, { PdfObjects, entry, pdfString }, { SlideShow }] =
  await load('src/present/deck.ts', 'src/present/pdfobjects.ts', 'src/present/slideshow.ts')
const bad = []
const check = (name, ok, detail) => { if (!ok) bad.push(`${name}: ${detail}`) }
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b)

// the fixture the browser check presents (as pdfLaTeX compiled it: SyncTeX names lines 7, 16 and 19)
const talk = readFileSync(new URL('../../scripts/pdfview-fixture/talkbody.tex', import.meta.url), 'utf8')
const line = (s) => talk.split('\n').findIndex((l) => l.includes(s)) + 1
const ends = talk.split('\n').flatMap((l, i) => (l.trim() === '\\end{frame}' ? [i + 1] : []))
const cases = [
  ['the title frame', ends[0], [{ text: 'Welcome everyone, and say who you are.', item: false }]],
  ['\\note[item]s, \\emph and all, one for step 2', ends[1], [{ text: 'Pause after each point.', item: true }, { text: 'Ask about the second one.', item: true },
    { text: 'On step two only: $\\frac{1}{2}$ of them agree.', item: true, spec: '2' }]],
  ['a \\note after its frame', ends[2], [{ text: 'Stop the timer, then take questions.', item: false }]],
  ['a line that ends no frame', line('\\end{itemize}'), null],
  ['a line inside a frame', line('First point'), null],
]
for (const [what, l, want] of cases) {
  const got = frameNotes(talk, l)
  check(what, same(got, want), JSON.stringify(got))
}
// a page: SyncTeX's lines for it, in any order, with other files' too, give its frame (by which \end{frame} of its file it is)
const files = { 'talkbody.tex': talk, 'talk.tex': '\\documentclass{beamer}\n\\input{talkbody}\n' }
const text = (f) => files[f] ?? null
const ref = pageFrame([{ file: 'talk.tex', line: 2 }, { file: 'talkbody.tex', line: ends[1] }], text)
check('a page finds its frame among its lines', same(ref, { file: 'talkbody.tex', n: 1 }), JSON.stringify(ref))
check('a page with no frame has none', pageFrame([{ file: 'talk.tex', line: 1 }], text) === null, 'found one')
check('a frame\'s notes', notesOfFrame(ref, text)?.length === 3, JSON.stringify(notesOfFrame(ref, text)))
// notes edited (a line added above, a note changed): the same frame, its notes as they are now
files['talkbody.tex'] = '% a new first line\n' + talk.replace('Pause after each point.', 'Pause, then go on.')
const now = notesOfFrame(ref, text)
check('notes edited since compiling', now?.[0]?.text === 'Pause, then go on.', JSON.stringify(now))
files['talkbody.tex'] = '\\begin{frame}x\\end{frame}\n'
check('a frame no longer there', notesOfFrame(ref, text) === null, 'found one')
files['talkbody.tex'] = talk

// harder source: comments, overlay specs and options either way round, nested braces, a \note in a comment
const tricky = `\\begin{frame}{T}
  Text % \\note{not this one}
  \\note<2>[item]{Second step only}
  \\note[item]<3->{Third {\\bfseries step}}
\\end{frame}
\\section{Next part}
\\note{After a section, still this frame's}
\\begin{frame}{U}
\\end{frame}
\\note{The next frame's}
`
const got = frameNotes(tricky, 5)
check('overlay specs, options, comments, a \\section between', same(got, [
  { text: 'Second step only', item: true, spec: '2' }, { text: 'Third step', item: true, spec: '3-' }, { text: "After a section, still this frame's", item: false }]), JSON.stringify(got))

// overlay specifications on notes: which steps they show on
const specs = [[undefined, 4, true], ['2', 2, true], ['2', 3, false], ['2-', 5, true], ['-3', 4, false], ['1,3-4', 2, false], ['1,3-4', 4, true],
  ['2-| handout:0', 1, false], ['+-', 1, true], ['.', 9, true]]
for (const [spec, step, want] of specs) check(`<${spec}> on step ${step}`, onStep(spec, step) === want, String(!want))

const texts = [
  ['\\emph{a} \\textbf{b}~c', 'a b c'],
  ['one\\\\two\n\nthree', 'one\ntwo\nthree'],
  ['\\begin{itemize}\\item x \\item[--] y\\end{itemize}', '• x\n• y'],
  ['50\\% of \\$5 \\& more\\ldots', '50% of $5 & more…'],
  ['$x^{2}$ stays', '$x^{2}$ stays'],
  ['\\emph{so} \\(\\frac{a}{b}\n + 1\\) and $$\\sum_i x_i$$', 'so \\(\\frac{a}{b} + 1\\) and $$\\sum_i x_i$$'],
  ['costs \\$5, or $\\$5$', 'costs $5, or $\\$5$'],
]
for (const [latex, want] of texts) {
  const g = noteText(latex)
  check(`as text: ${JSON.stringify(latex)}`, g === want, JSON.stringify(g))
}

// overlays: pdfLaTeX's labels for the fixture, 1 2 2 2 3
const s = steps(['1', '2', '2', '2', '3'], 5)
check('frames and steps from the page labels', same(s.map((x) => `${x.frame}/${x.frames}:${x.step}/${x.steps}`), ['1/3:1/1', '2/3:1/3', '2/3:2/3', '2/3:3/3', '3/3:1/1']), JSON.stringify(s))
check('no labels: a page a frame', same(steps(null, 2).map((x) => x.frame), [1, 2]), 'wrong')

// Beamer's notes pages (show notes): pdfLaTeX's labels for a talk with notes on every frame (each notes page after its
// slide, labelled with its own page number), and for one with notes on two frames of four (the 2nd and 3rd)
const F = (n) => ({ file: 'talk.tex', n })
const every = notesPages(['1', '2', '2', '4', '2', '6', '2', '8', '3', '10'], [F(0), F(0), F(1), F(1), F(1), F(1), F(1), F(1), F(2), F(2)])
check('notes pages after every slide', same(every, [false, true, false, true, false, true, false, true, false, true]), JSON.stringify(every))
const some = notesPages(['1', '2', '3', '3', '4', '5', '5'], [F(0), F(1), F(1), F(2), F(2), F(3), F(3)])
check('notes pages for some frames', same(some, [false, false, true, false, false, false, false]), JSON.stringify(some))
check('without frames, no notes pages', same(notesPages(['1', '2', '2'], [null, null, null]), [false, false, false]), 'found some')
check('show notes', showsNotesPages(['\\setbeameroption{show notes}']) && !showsNotesPages(['\\setbeameroption{show notes on second screen}', '%\\setbeameroption{show notes}']), 'wrong')
check('comments: \\% is a percent sign, \\\\% a line break then a comment', showsNotesPages(['50\\% \\setbeameroption{show notes}']) && !showsNotesPages(['a\\\\% \\setbeameroption{show notes}']), 'wrong')

// notes beside the slides: Beamer's option and the page's shape (the fixture's pages are 363 × 272, and 726 × 272 with notes)
const opt = '\\usepackage{pgfpages}\n\\setbeameroption{show notes on second screen=left}\n'
const sides = [
  ['the option, the page twice as wide', [opt], 726, 272, 'left'],
  ['the option with no side: right', ['\\setbeameroption{show notes on second screen}'], 726, 272, 'right'],
  ['the option, but slides alone (an old PDF)', [opt], 363, 272, null],
  ['the option commented out', ['% \\setbeameroption{show notes on second screen}'], 363, 272, null],
  ['no option, a page twice as wide', ['\\documentclass{beamer}'], 726, 272, 'right'],
  ['no option, an A4 page', ['\\documentclass{article}'], 595, 842, null],
  ['the option at the bottom, twice as tall', ['\\setbeameroption{show notes on second screen=bottom}'], 363, 544, 'bottom'],
]
for (const [what, src, w, h, want] of sides) check(what, notesSide(src, w, h) === want, String(notesSide(src, w, h)))

// a PDF's transitions and movies, as pdfLaTeX writes Beamer's \trans… and multimedia's \movie (in object streams)
const pdfjs = await import('../node_modules/pdfjs-dist/legacy/build/pdf.mjs')
const media = new Uint8Array(readFileSync(new URL('../../scripts/pdfview-fixture/media.pdf', import.meta.url)))
const objs = await PdfObjects.read(media)
const doc = await pdfjs.getDocument({ data: media.slice(), verbosity: 0 }).promise
const got2 = []
for (let p = 1; p <= doc.numPages; p++) {
  const x = objs.page((await doc.getPage(p)).ref.num)
  got2.push([x.trans && `${x.trans.style} ${x.trans.duration} ${x.trans.dimension}${x.trans.motion} ${x.trans.direction}`, x.seconds,
    x.movies.map((m) => `${m.file} ${m.label}${m.autostart ? ' autostart' : ''}${m.loop ? ' loop' : ''} ${m.rect.map((v) => Math.round(v)).join(',')}`),
    x.links.map((l) => `${l.op} ${l.label}${l.start != null ? ` from ${l.start}` : ''}${l.duration != null ? ` for ${l.duration}` : ''}`)])
}
const want2 = [
  [null, null, [], []],
  ['Push 0.6 HI 0', null, [], []],
  ['Box 0.4 HO 0', null, ['clip.webm mmdefaultlabel1 autostart loop 28,96,142,187'], []],
  [null, null, ['clip.webm clip2 28,102,142,190'], ['Play clip2', 'Pause clip2', 'Stop clip2', 'Play clip2 from 1 for 1']],
  ['Dissolve 0.3 HI 0', 2, [], []],
  ['Blinds 1 HI 0', null, [], []],
  [null, null, [], []],
]
want2.forEach((w, k) => check(`media.pdf page ${k + 1}: transition, time, movies, links to them`, same(got2[k], w), JSON.stringify(got2[k])))
const pdfBits = [
  [entry('<< /Subtype /Movie /Movie << /F (a b.mp4) >> /T (x) >>', 'Movie'), '<< /F (a b.mp4) >>'],
  [entry('<</A<</Mode/Repeat>>/Rect[1 2 3 4]>>', 'Rect'), '[1 2 3 4]'],
  [entry('<< /Trans 12 0 R /Dur 3 >>', 'Trans'), '12 0 R'],
  [entry('<< /T (a\\)/Movie) /Movie 1 >>', 'Movie'), '1'],
  [pdfString('(dir/clip\(1\).mp4)'), 'dir/clip(1).mp4'],
  [pdfString('<636C6970>'), 'clip'],
]
pdfBits.forEach(([g, w], k) => check(`PDF syntax ${k + 1}`, g === w, JSON.stringify(g)))
check('a PDF it can\'t read: nothing, no error', same((await PdfObjects.read(new Uint8Array([1, 2, 3]))).page(1), { trans: null, seconds: null, movies: [], links: [] }), 'wrong')

// going through a talk: pages 1–7, page 3 a notes page (not shown); frames 1, 2 (two steps: pages 2 and 4), 3, 4 (two steps: 6, 7)
const seq = [1, 2, 4, 5, 6, 7]
const show = new SlideShow({ seq, framed: true, place: [1, 2, 2, 3, 4, 4].map((frame, k) => ({ frame, step: k === 2 || k === 5 ? 2 : 1 })) }, () => undefined)
const walk = [
  ['a number typed: shown, nothing moved', () => { show.press('3') }, 0, '3'],
  ['Backspace takes a digit off', () => { show.press('2'); show.press('Backspace') }, 0, '3'],
  ['then Enter: to that frame', () => show.press('Enter'), 3, null],
  ['a frame of two steps: its first', () => { show.press('4'); show.press('Enter') }, 4, null],
  ['a frame past the end: the last slide', () => { show.press('9'); show.press('Enter') }, 5, null],
  ['Esc forgets the number, and isn\'t stopping', () => { show.press('2'); return show.press('Escape') }, 5, null, null],
  ['another key forgets it, and does what it does', () => { show.press('2'); show.press('ArrowLeft') }, 4, null],
  ['the keys left for the view', () => show.press('l'), 4, null, 'pointer'],
  ['a link to a page: its slide', () => show.follow({ page: 2 }), 1, null],
  ['to a notes page: the slide before it', () => show.follow({ page: 3 }), 1, null],
  ['to page 7', () => show.follow({ page: 7 }), 5, null],
  ['back', () => show.follow({ named: 'GoBack' }), 1, null],
  ['back again (where the link to page 3 went from)', () => show.follow({ named: 'GoBack' }), 1, null],
  ['forward', () => show.follow({ named: 'GoForward' }), 1, null],
  ['forward again', () => show.follow({ named: 'GoForward' }), 5, null],
  ['nothing further forward', () => show.follow({ named: 'GoForward' }), 5, null],
  ['a named action: first page', () => show.follow({ named: 'FirstPage' }), 0, null],
  ['Beamer\'s “go to page”: a number asked for', () => show.follow({ named: 'GoToPage' }), 0, ''],
  ['  Enter with none: nothing', () => show.press('Enter'), 0, null],
  ['  a number then Enter: to it', () => { show.follow({ named: 'GoToPage' }); show.press('4'); show.press('Enter') }, 4, null],
]
for (const [what, act, i, typed, rest] of walk) {
  const got = act()
  check(`going through: ${what}`, show.i === i && show.typed === typed && (rest === undefined || got === rest), `at ${show.i}, typed ${show.typed}, ${got}`)
}
show.stop()

report('present', bad, `present: all ${cases.length + 6 + specs.length + texts.length + 2 + 5 + sides.length + want2.length + pdfBits.length + 1 + walk.length} checks passed`)
