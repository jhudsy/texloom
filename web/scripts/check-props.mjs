// Property checks (fast-check): random texts and edits, including Windows line endings, lone "\r",
// accents and emoji, against what must always hold. A failure prints the smallest case found and the
// seed to replay it (CHECK_SEED=<seed> npm run check-props).
//
// 1. The editor and the shared text stay identical under any edits, typed or arriving: the editor's
//    text settings (src/editortext.ts) with y-codemirror's own copying both ways mirrored step for
//    step (node_modules/y-codemirror.next/src/y-sync.js). Without lineSeparator this fails at once
//    on "\r\n": the bug behind scrambled text before 0.4.21.
// 2. Edits through the editor never leave half a character (src/wholechars.ts); plus cases by hand,
//    for it and for setText (src/diff.ts) changing one emoji for another. Half a character becomes
//    "�" in Yjs and can't exist in the desktop app's copy at all.
// 3. applyText and setText turn a shared text into exactly the target, as another copy sees it too.
// 4. merge3's laws: nothing changed on one side gives the other; both the same gives that; when
//    merge3Strict finds no clash it agrees with merge3.
// 5. Line endings (src/lineends.ts): lf leaves no "\r" and is idempotent; keepLF strips every "\r"
//    from a shared text and nothing else.
// 6. Maths (src/mathpreview.ts): a lone $ typed anywhere never changes what counts as maths in the
//    other paragraphs, and its own paragraph has none until the closing $ is there (it used to pair
//    with the next formula's opening $ and turn the rest of the file inside out); plus examples.
//
// With --same <cases.json> <answers.json>, writes the web app's results for cases scripts/check_props.py made, to
// check the two implementations of the "same rules" agree.
import { readFileSync, writeFileSync } from 'node:fs'
import * as Y from 'yjs'
import fc from 'fast-check'
import { EditorState } from '@codemirror/state'
import { browser, load, report } from './lib.mjs'

browser({ location: { origin: 'https://app.texloom.org', protocol: 'https:' } })
const [{ editorText }, { applyText, setText, merge3, merge3Strict }, { lf, keepLF }, { mathSpans }, { normalServer, fragmentOfLink, fragmentFor, awayServer }, { moreOf }, { Keys }] = await load('src/editortext.ts', 'src/diff.ts', 'src/lineends.ts', 'src/mathpreview.ts', 'src/servers.ts', 'src/projects.ts', 'src/crypto.ts')

if (process.argv[2] === '--same') { // cases from scripts/check_props.py: the web app's answers
  const cases = JSON.parse(readFileSync(process.argv[3], 'utf8'))
  const fns = { merge3: (b, t, o) => merge3(b, t, o), merge3Strict: (b, t, o) => merge3Strict(b, t, o), lf: (s) => lf(s) }
  writeFileSync(process.argv[4], JSON.stringify(cases.map(([fn, args]) => fns[fn](...args)))) // (piped output can be cut off at exit)
  process.exit(0)
}

const seed = Number(process.env.CHECK_SEED) || Date.now() % 2 ** 31
fc.configureGlobal({ seed, numRuns: Number(process.env.CHECK_RUNS) || 300 })
const LONE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/
const pieces = ['a', 'b', 'xyz', ' ', '\n', '\n', '\r\n', '\r\n', '\r', 'é', 'naïve', '😀', '𝒜', '\\bottomrule', '{l|rr|}', '%', '&']
const text = fc.array(fc.constantFrom(...pieces), { maxLength: 30 }).map((a) => a.join(''))
const edit = fc.record({ local: fc.boolean(), at: fc.nat(), len: fc.nat({ max: 6 }), ins: text })
const whole = (s, i) => (i > 0 && i < s.length && /[\udc00-\udfff]/.test(s[i]) && /[\ud800-\udbff]/.test(s[i - 1]) ? i - 1 : i)

/** One editor bound to a shared text, copying changes both ways exactly as y-codemirror does. */
function bound(initial) {
  const doc = new Y.Doc(), yt = doc.getText('t')
  yt.insert(0, initial)
  let state = EditorState.create({ doc: yt.toString(), extensions: editorText })
  const fromYjs = Symbol('y')
  yt.observe((event, tr) => { // y-sync.js: the observer turns a Yjs delta into editor changes
    if (tr.origin === fromYjs) return
    const changes = []
    let pos = 0
    for (const d of event.delta) {
      if (d.insert != null) changes.push({ from: pos, to: pos, insert: d.insert })
      else if (d.delete != null) { changes.push({ from: pos, to: pos + d.delete, insert: '' }); pos += d.delete } else pos += d.retain
    }
    state = state.update({ changes }).state
  })
  return {
    yt, state: () => state,
    type(from, to, ins) { // y-sync.js: update() copies the editor's changes into the Y.Text
      const tr = state.update({ changes: { from, to, insert: ins } })
      state = tr.state
      doc.transact(() => {
        let adj = 0
        tr.changes.iterChanges((fromA, toA, _fb, _tb, insert) => {
          const s = insert.sliceString(0, insert.length, '\n')
          if (fromA !== toA) yt.delete(fromA + adj, toA - fromA)
          if (s.length > 0) yt.insert(fromA + adj, s)
          adj += s.length - (toA - fromA)
        })
      }, fromYjs)
    },
    arrive(from, to, ins) { doc.transact(() => { if (to > from) yt.delete(from, to - from); if (ins) yt.insert(from, ins) }) }, // from a collaborator
  }
}

const checks = [
  ['the editor and the shared text stay identical, whatever is typed or arrives', fc.property(text, fc.array(edit, { maxLength: 25 }), (s, edits) => {
    const b = bound(s)
    if (b.state().doc.toString() !== b.yt.toString()) return false
    for (const e of edits) {
      const cur = b.yt.toString(), from = whole(cur, e.at % (cur.length + 1)), to = whole(cur, Math.min(cur.length, from + e.len))
      if (e.local) b.type(from, Math.max(from, to), e.ins); else b.arrive(from, Math.max(from, to), e.ins)
      if (b.state().doc.toString() !== b.yt.toString()) return false
    }
    return true
  })],
  ['edits through the editor never leave half a character', fc.property(text, fc.array(fc.record({ at: fc.nat(), len: fc.nat({ max: 4 }), ins: fc.constantFrom('', 'x', '😁', '\ude00', '\ud83d') }), { maxLength: 20 }), (s, edits) => {
    let st = EditorState.create({ doc: s, extensions: editorText })
    for (const e of edits) {
      const n = st.doc.length, from = e.at % (n + 1)
      st = st.update({ changes: { from, to: Math.min(n, from + e.len), insert: e.ins } }).state
      if (LONE.test(st.doc.toString()) && !LONE.test(s)) return false
    }
    return true
  })],
  ['applyText and setText give exactly the target, here and on another copy', fc.property(text, text, fc.boolean(), (a, b, useSet) => {
    const d1 = new Y.Doc(), d2 = new Y.Doc(), t1 = d1.getText('t')
    t1.insert(0, a); Y.applyUpdate(d2, Y.encodeStateAsUpdate(d1))
    const sv = Y.encodeStateVector(d2)
    if (useSet) setText(t1, b); else applyText(t1, a, b)
    Y.applyUpdate(d2, Y.encodeStateAsUpdate(d1, sv))
    return t1.toString() === b && d2.getText('t').toString() === b
  })],
  ['merge3: one side unchanged gives the other; both alike gives that', fc.property(text, text, (base, x) =>
    merge3(base, base, x) === x && merge3(base, x, base) === x && merge3(base, x, x) === x)],
  ['merge3Strict agrees with merge3 when it finds no clash', fc.property(text, text, text, (b, t, o) => {
    const strict = merge3Strict(b, t, o)
    return strict === null || strict === merge3(b, t, o)
  })],
  ['lf leaves no \\r and is idempotent', fc.property(text, (s) => !lf(s).includes('\r') && lf(lf(s)) === lf(s) && (s.includes('\r') || lf(s) === s))],
  ['keepLF takes every \\r out of the shared texts, and nothing else', fc.property(fc.array(text, { minLength: 1, maxLength: 3 }), (texts) => {
    const doc = new Y.Doc(), files = doc.getMap('files')
    texts.forEach((s, i) => files.set(`f${i}.tex`, new Y.Text(s)))
    keepLF({ keys: { writable: true }, deletedAt: null, files, doc, isRemote: () => false, isLocal: () => true })
    return texts.every((s, i) => files.get(`f${i}.tex`).toString() === s.replace(/\r/g, ''))
  })],
  ['a lone $ changes no other paragraph\'s maths, and its own has none', fc.property(
    fc.array(fc.array(fc.constantFrom('text ', '$x$ ', '$a+b$ ', '\\$5 ', '$$y$$ ', '\\(z\\) ', 'word\n'), { maxLength: 8 }).map((a) => a.join('')), { minLength: 1, maxLength: 5 }),
    fc.nat(), fc.nat(), (paras, which, at) => {
      const k = which % paras.length, p = paras[k], i = at % (p.length + 1)
      if (i > 0 && p[i - 1] === '\\') return true // that would be \$, not a lone $
      if (p[i - 1] === '$' || p[i] === '$') return true // that would make $$
      const before = paras.join('\n\n')
      const offK = paras.slice(0, k).reduce((n, x) => n + x.length + 2, 0)
      if (mathSpans(before).some((m) => m.from < offK + i && offK + i < m.to)) return true // inside a formula: part of it, not a lone $
      const after = paras.map((x, j) => (j === k ? x.slice(0, i) + '$' + x.slice(i) : x)).join('\n\n')
      const off = paras.slice(0, k).reduce((n, x) => n + x.length + 2, 0)
      const inOthers = (text, shift) => mathSpans(text).filter((m) => m.to <= off || m.from >= off + p.length + shift).map((m) => text.slice(m.from, m.to) + '@' + (m.from >= off ? m.from - shift : m.from))
      const own = mathSpans(after).filter((m) => m.from >= off && m.to <= off + p.length + 1 && !m.tex.startsWith('$') && after[m.from] === '$' && after[m.from + 1] !== '$')
      return JSON.stringify(inOthers(before, 0)) === JSON.stringify(inOthers(after, 1)) && own.length === 0
    })],
]
const examples = [
  ['Text $a$ more $b$.', ['$a$', '$b$']],
  ['Text $ stray, then $a$ and $b$ here.', []],
  ['Para one with a stray $ dollar.\n\nPara two: $x$ and $y$.', ['$x$', '$y$']],
  ['\\$5 and $x$', ['$x$']],
  ['$$x$$ and a stray $ then \\(y\\)', ['$$x$$', '\\(y\\)']],
  ['$a\nb$ across a line', ['$a\nb$']],
  ['$a\n\nb$', []],
]
const serverCases = [ // [what, got, want]: projects on other servers (src/servers.ts)
  ['https origin kept', normalServer('https://other.org/some/path?x#y'), 'https://other.org'],
  ['port kept', normalServer('https://other.org:8443'), 'https://other.org:8443'],
  ['plain http refused', normalServer('http://other.org'), null],
  ['http on this computer allowed', normalServer('http://127.0.0.1:8793'), 'http://127.0.0.1:8793'],
  ['other schemes refused', normalServer('javascript:alert(1)'), null],
  ['credentials refused', normalServer('https://me:pw@other.org'), null],
  ['home is no away server', awayServer('https://app.texloom.org/'), undefined],
  ['a link here opens as it is', fragmentOfLink('https://app.texloom.org/#p=A&k=B'), 'p=A&k=B'],
  ['a link elsewhere names its server', fragmentOfLink('https://other.org/#p=A&k=B&w=C'), 's=https%3A%2F%2Fother.org&p=A&k=B&w=C'],
  ['an in-app link to elsewhere keeps its server', fragmentOfLink('https://app.texloom.org/#s=https%3A%2F%2Fother.org&p=A&k=B'), 's=https%3A%2F%2Fother.org&p=A&k=B'],
  ['not a project link', fragmentOfLink('https://other.org/#sync=XYZ'), null],
  ['keys and server round-trip', new URLSearchParams(fragmentFor('p=A&k=B', 'https://other.org')).get('s'), 'https://other.org'],
]
for (const [what, got, want] of serverCases) if (got !== want) { console.error(`props: servers, ${what}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`); process.exit(1) }
// which keys open a project in your list (src/projects.ts moreOf, used by addressbar.ts): never fewer than the list's
const own = Keys.generate(), other = Keys.generate()
const ownerF = own.fragment(), readF = own.fragment(false), personalF = own.personal('Ann').keys.fragment()
const keyCases = [ // [what, got, want]
  ['a read-only link to your own project opens it with your owner keys', moreOf(readF, ownerF), ownerF],
  ['a tab that opened a read-only link doesn\'t hide your owner keys', moreOf(readF, ownerF), ownerF],
  ['a personal edit link to your own project: your owner keys', moreOf(personalF, ownerF), ownerF],
  ['a read-only list entry, an edit link opened: the edit link', moreOf(ownerF, readF), ownerF],
  ['a read-only list entry, a personal edit link opened: that link', moreOf(personalF, readF), personalF],
  ['the same access: the link as it is', moreOf(readF, own.fragment(false)), readF],
  ['another project\'s keys: left as they are', moreOf(other.fragment(false), ownerF), other.fragment(false)],
  ['nothing listed: the link', moreOf(readF, null), readF],
  ['no link or tab keys: the list\'s', moreOf(null, ownerF), ownerF],
  ['unusable keys in the tab: the list\'s', moreOf('p=x', ownerF), ownerF],
]
for (const [what, got, want] of keyCases) if (got !== want) { console.error(`props: keys, ${what}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`); process.exit(1) }
// whole characters, by hand: the editor's filter on half of 😀, and setText changing one emoji for another
const emoji = EditorState.create({ doc: 'a😀b', extensions: editorText })
const typed = (spec) => emoji.update(spec).state.doc.toString()
const charCases = [ // [what, got, want]
  ['deleting the second half of 😀 deletes it', typed({ changes: { from: 2, to: 3 } }), 'ab'],
  ['deleting the first half of 😀 deletes it', typed({ changes: { from: 1, to: 2 } }), 'ab'],
  ['changing only the second half gives 😁', typed({ changes: { from: 2, to: 3, insert: '\ude01' } }), 'a😁b'],
  ['typing between the halves keeps 😀 whole', LONE.test(typed({ changes: { from: 2, insert: 'X' } })), false],
  ['other edits untouched', typed({ changes: { from: 0, to: 1, insert: 'Z' } }), 'Z😀b'],
]
for (const [a, b] of [['face 😀 here', 'face 😁 here'], ['😀', '😁'], ['x😀😀y', 'x😀😁y'], ['ab', 'a😀b'], ['😀b', 'b']]) {
  const d1 = new Y.Doc(), d2 = new Y.Doc(), t1 = d1.getText('t')
  t1.insert(0, a); Y.applyUpdate(d2, Y.encodeStateAsUpdate(d1))
  const sv = Y.encodeStateVector(d2)
  setText(t1, b); Y.applyUpdate(d2, Y.encodeStateAsUpdate(d1, sv))
  charCases.push([`setText ${a} → ${b}, here`, t1.toString(), b], [`setText ${a} → ${b}, on another copy`, d2.getText('t').toString(), b])
}
for (const [what, got, want] of charCases) if (got !== want) { console.error(`props: whole characters, ${what}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`); process.exit(1) }
for (const [text, want] of examples) {
  const got = mathSpans(text).map((m) => text.slice(m.from, m.to))
  if (JSON.stringify(got) !== JSON.stringify(want)) { console.error(`props: maths in ${JSON.stringify(text)}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`); process.exit(1) }
}

const bad = []
for (const [name, prop] of checks) {
  try { fc.assert(prop) } catch (e) { bad.push(`${name}\n    ${String(e.message).split('\n').slice(0, 6).join('\n    ')}`) }
}
report(`props (seed ${seed})`, bad, `props: all ${checks.length} properties hold (${fc.readConfigureGlobal().numRuns} cases each, seed ${seed})`)
