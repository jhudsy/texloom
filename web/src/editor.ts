// The editor pane: a collaborative CodeMirror editor for text files (with LaTeX
// support), or a preview for images and PDFs.
import * as Y from 'yjs'
import { EditorView, basicSetup } from 'codemirror'
import { EditorState, Compartment, RangeSet, StateEffect, StateField, Text } from '@codemirror/state'
import { Decoration, gutter, GutterMarker, ViewPlugin, type DecorationSet, type ViewUpdate } from '@codemirror/view'
import { StreamLanguage, indentUnit } from '@codemirror/language'
import { indentLess, insertTab, redo as historyRedo, toggleComment, undo as historyUndo } from '@codemirror/commands'
import { stex } from '@codemirror/legacy-modes/mode/stex'
import { yCollab, yUndoManagerKeymap } from 'y-codemirror.next'
import { editorText } from './editortext'
import { oneDark } from '@codemirror/theme-one-dark'
import type { Replica } from './replica'
import { h, saveFile } from './dom'
import { locale, t, tn } from './i18n'
import { blankNonProse, countWords } from './navigate'
import { latexSupport, recheck, type AddReference, type ProjectIndex } from './latex'
import { imageDropExtension } from './pasteimage'
import { spellcheck } from './spell'
import { isTexFile } from './projectfiles'
import { editorMenu, type EditorMenuHost } from './editormenu'
import { mathPreview } from './mathpreview'
import { lineAuthors } from './history'
import type { Problem } from './latexlog'
import { keymap } from '@codemirror/view'
import { Prec, type Extension } from '@codemirror/state'
import { suggestMode, suggestSession, type SuggestSession } from './suggestmode'
import type { ReviewMap } from './review'
import { reanchor } from './suggestcore'
import { keyMode, keyModeExtension } from './keymodes'
import { broken, checking, firstDifference, wellFormed } from './invariants'
import { sharedPos, viewPos, type SharedPos, type ViewPos } from './positions'

export interface EditorPane {
  el: HTMLElement
  open(path: string | null): void
  showAuthors(on: boolean): void
  /** Move the cursor to a line; `flash` briefly highlights it (e.g. arriving from the PDF). */
  goto(line: number, col?: number, flash?: boolean): void
  view(): EditorView | null
  current(): string | null
  relint(): void
  /** Positions are in the shared file (as comments, search results and the assistant give them). */
  gotoOffset: (pos: SharedPos) => void
  /** What the user is looking at. Lines are the file's; while suggesting, `selection` is the text as
   *  shown (with the user's suggestions) and `fileSelection` what the file itself has there. */
  context(): { file: string; selection: string; fromLine: number; toLine: number; line: number; suggesting: boolean; fileSelection?: string } | null
  onContextChange(f: () => void): void
  selection(): { file: string; from: SharedPos; to: SharedPos; text: string } | null
  reveal: (from: SharedPos, to: SharedPos) => void
  refreshSpell(): void
  /** Suggest mode: typing makes suggestions instead of changing the file. */
}

/** People's colours: their cursor, and the "who wrote this" gutter. */
export const COLORS = ['#e6194b', '#3cb44b', '#4363d8', '#f58231', '#911eb4', '#42d4f4', '#f032e6', '#469990', '#9a6324']

// A line briefly highlighted after jumping to it (from the PDF, say).
const setFlash = StateEffect.define<number>()
const flashField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(deco, tr) {
    for (const e of tr.effects) if (e.is(setFlash)) deco = e.value < 0 ? Decoration.none : Decoration.set([Decoration.line({ class: 'cm-flash' }).range(e.value)])
    return deco.map(tr.changes)
  },
  provide: (f) => EditorView.decorations.from(f),
})

export interface EditorHooks {
  onCompile: () => void
  onSync: () => void // show the current line in the PDF
  problems: (file: string) => Problem[] // last compile's problems for a file
  review: (file: string, map?: ReviewMap) => Extension // comment/suggestion highlights
  userName: () => string
  menu: EditorMenuHost // right-click on selected text and LaTeX commands
  addReference: AddReference // from \cite{ completion
  spell: () => { on: boolean; lang: string }
  mathPreview: () => boolean
  checks: () => boolean
}

let checkTimer: ReturnType<typeof setTimeout> | undefined
function checkSoon(view: EditorView, yt: Y.Text, path: string) {
  clearTimeout(checkTimer)
  checkTimer = setTimeout(() => {
    if (view.composing || !view.dom.isConnected) return
    const shown = view.state.doc.toString(), shared = yt.toString()
    if (shown !== shared) broken(`the editor and the shared text of ${path} differ`, firstDifference(shown, shared))
    wellFormed(`the editor's ${path}`, shown)
  }, 50)
}

export function createEditorPane(r: Replica, writable: boolean, index: ProjectIndex, hooks: EditorHooks): EditorPane {
  const el = h('div', { class: 'editor' })
  let view: EditorView | null = null
  let current: string | null = null
  const dark = matchMedia('(prefers-color-scheme: dark)').matches
  const authorsSlot = new Compartment()
  const spellSlot = new Compartment()
  const mathSlot = new Compartment()
  const keySlot = new Compartment() // Vim or Emacs keys, if chosen (keymodes.ts)
  const mathExt = () => (hooks.mathPreview() && isTexFile(current) ? (mathExtension ??= mathPreview(r.files)) : [])
  let mathExtension: Extension | undefined
  const spellExt = () => { const sp = hooks.spell(); return spellcheck(sp.on, sp.lang, isTexFile(current)) }
  let authorsOn = false
  let suggesting = suggestMode.on() && writable // what the editor shows now
  let session: SuggestSession | null = null // while suggesting in a text file
  let undoer: Y.UndoManager | null = null // the shared text's undo, for this view

  // how many words are selected, in the corner of the editor while anything is
  const selectionCount = h('div', { class: 'selcount', role: 'status', hidden: true })
  let selectionTimer: ReturnType<typeof setTimeout> | undefined
  function showSelectionCount(v: EditorView) {
    clearTimeout(selectionTimer)
    selectionTimer = setTimeout(() => { // dragging over a long document shouldn't count on every step
      const text = v.state.selection.ranges.filter((x) => !x.empty).map((x) => v.state.sliceDoc(x.from, x.to)).join('\n')
      selectionCount.hidden = !text
      if (!text) return
      const n = countWords(blankNonProse(text))
      selectionCount.textContent = tn(n, '{{n}} word selected', '{{n}} words selected', { n: n.toLocaleString(locale) })
    }, 80)
  }

  // "Who wrote this": a gutter with the author of most of each line.
  class AuthorMarker extends GutterMarker {
    constructor(readonly name: string, readonly color: string) { super() }
    eq(o: AuthorMarker) { return o.name === this.name && o.color === this.color }
    toDOM() { return h('span', { class: 'author', title: this.name, style: `border-left-color:${this.color}` }, this.name.slice(0, 10)) }
  }
  const setAuthors = StateEffect.define<RangeSet<GutterMarker>>()
  const authorsField = StateField.define<RangeSet<GutterMarker>>({
    create: () => RangeSet.empty,
    update: (v, tr) => {
      for (const e of tr.effects) if (e.is(setAuthors)) return e.value
      return v.map(tr.changes)
    },
  })
  function authorsExtension(yt: Y.Text) {
    const compute = (view: EditorView) => {
      const owners = lineAuthors(yt)
      const doc = view.state.doc
      const ranges = owners.slice(0, doc.lines).flatMap((c, i) => {
        if (c < 0) return []
        const name = r.clients.get(String(c)) ?? `#${String(c).slice(-4)}`
        return [new AuthorMarker(String(name).slice(0, 64), COLORS[c % COLORS.length]).range(doc.line(i + 1).from)]
      })
      view.dispatch({ effects: setAuthors.of(RangeSet.of(ranges)) })
    }
    const plugin = ViewPlugin.define((view) => {
      let t: ReturnType<typeof setTimeout> | undefined = setTimeout(() => compute(view), 0)
      return {
        update(u: ViewUpdate) { if (u.docChanged) { clearTimeout(t); t = setTimeout(() => compute(u.view), 400) } },
        destroy() { clearTimeout(t) },
      }
    })
    return [authorsField, plugin, gutter({ class: 'cm-authors', markers: (v) => v.state.field(authorsField), initialSpacer: () => new AuthorMarker('Someone', '#888') })]
  }

  let bound: Y.Text | undefined // the text the open editor edits
  // The open path now holds a different text (a same-name file from someone else won,
  // clashes.ts): edits to the old one would be lost, so show the new one.
  r.files.observe((ev) => {
    if (current && ev.keysChanged.has(current) && r.files.has(current) && r.files.get(current) !== bound) {
      const p = current
      current = null
      open(p)
    }
  })

  const contextWatchers: (() => void)[] = []
  const contextChanged = () => contextWatchers.forEach((f) => f())
  function open(path: string | null) { show(path); contextChanged() }

  /** The shared text's undo for a view of `path`; text it puts back takes its comments with it. */
  function undoerFor(yt: Y.Text, path: string): Y.UndoManager {
    const u = new Y.UndoManager(yt, { trackedOrigins: new Set() }) // (yCollab adds the editor's own changes)
    u.on('stack-item-popped', () => reanchor(r.doc, r.review, yt, path))
    return u
  }

  function show(path: string | null) {
    if (path === current && (view || !path)) return
    current = path
    view?.destroy(); view = null
    session?.destroy(); session = null
    undoer?.destroy(); undoer = null
    el.replaceChildren(selectionCount)
    selectionCount.hidden = true
    bound = undefined
    if (!path) return
    const yt = bound = r.files.get(path)
    if (yt) {
      // Suggesting, the editor shows its own view of the file (suggestmode.ts) instead of
      // editing the shared text, so collaborators' cursors aren't shown meanwhile.
      const s = session = suggesting ? suggestSession(r, path, yt, hooks.userName, () => suggestMode.set(false)) : null
      view = new EditorView({
        parent: el,
        state: EditorState.create({
          doc: s ? s.initial : yt.toString(),
          extensions: [
            editorText, // line breaks as in the shared text; never half an emoji (editortext.ts)
            Prec.highest(keySlot.of([])), // before the rest: Vim's and Emacs's keys come first (loaded below)
            basicSetup,
            StreamLanguage.define(stex),
            EditorView.lineWrapping,
            dark ? oneDark : [],
            // ⌘Z is the shared text's undo (Yjs's), not CodeMirror's: only what was typed here is undone (not
            // collaborators' changes), and text put back is the text that was deleted, so the comments on it
            // come back with it (CodeMirror's typed it in again, as new text)
            s ? s.extension : [Prec.high(keymap.of(yUndoManagerKeymap)), yCollab(yt, r.awareness, { undoManager: undoer = undoerFor(yt, path) })],
            latexSupport(index, { onCompile: hooks.onCompile, onSync: hooks.onSync, problems: () => sharedToViewLines(current ? hooks.problems(current) : []), addReference: writable ? hooks.addReference : undefined, checks: () => hooks.checks() && isTexFile(current) }),
            imageDropExtension(r, writable),
            spellSlot.of(spellExt()),
            editorMenu(hooks.menu),
            mathSlot.of(mathExt()),
            authorsSlot.of(authorsOn && !s ? authorsExtension(yt) : []),
            hooks.review(path, s ? { toView: s.toView, skip: s.mine } : undefined),
            flashField,
            EditorView.updateListener.of((u) => { if (u.selectionSet || u.docChanged) { showSelectionCount(u.view); contextChanged() } }),
            // test builds: once things settle, the editor shows exactly the shared text (it didn't for
            // files saved on Windows before 0.4.21), and both are well formed (invariants.ts)
            checking() && !s ? EditorView.updateListener.of((u) => { if (u.docChanged) checkSoon(u.view, yt, path) }) : [],
            // ⌘⌥E / Ctrl+Alt+E: suggest mode on or off. By the physical key, since keyboards report
            // Alt with letters differently on each system (on a Mac, ⌥E is a dead key)
            Prec.highest(EditorView.domEventHandlers({
              keydown: (e) => {
                if (!(writable && e.code === 'KeyE' && e.altKey && (e.metaKey || e.ctrlKey))) return false
                if (e.getModifierState?.('AltGraph')) return false // AltGr+E types € on many keyboards
                e.preventDefault()
                suggestMode.set(!suggestMode.on())
                return true
              },
            })),
            // Tab types a tab (or indents the selected lines) and Shift+Tab takes one away, rather than
            // moving to the next thing on the page; Escape then Tab still leaves the editor (CodeMirror's
            // own way out for keyboard users). Tabs, as the \begin…\end the editor adds (latex.ts).
            indentUnit.of('\t'),
            keymap.of([{ key: 'Tab', run: (v) => writable && insertTab(v), shift: (v) => writable && indentLess(v) }]),
            Prec.high(keymap.of([
              { key: 'Mod-Alt-m', run: () => { hooks.menu.review('comment'); return true } },
              { key: 'Mod-Alt-s', run: () => { if (writable) hooks.menu.symbols(); return writable }, preventDefault: true },
              // ⌘⌥C / Ctrl+Alt+C comments lines out or back in, as ⌘/ (CodeMirror's) does, on every keyboard.
              // On a Mac whose / needs Shift (French: ⇧:, German: ⇧7) ⌘/ can't be typed: macOS gives ⌘⇧/ to
              // the Help menu, and CodeMirror reads ⌘⇧ keys by their place on a US keyboard. A letter is
              // found by its character, wherever it is; AltGr+C (ć, ©) still types on Windows
              { key: 'Mod-Alt-c', run: toggleComment, preventDefault: true },
            ])),
            EditorState.readOnly.of(!writable),
            EditorView.editable.of(writable),
          ],
        }),
      })
      applyKeyMode()
      return
    }
    const info = r.bin.get(path)
    if (!info) return
    const name = path.slice(path.lastIndexOf('/') + 1)
    const box = h('div', { class: 'binary' }, h('p', {}, t('{{path}} — {{size}} KB', { path, size: (info.size / 1024).toFixed(1) })))
    el.append(box)
    r.getBlob(info.h).then((data) => {
      if (current !== path) return
      box.append(h('p', {}, h('button', { onclick: () => saveFile(name, data) }, t('Download {{name}}', { name }))))
    }).catch((e) => box.append(h('p', { class: 'err' }, String(e))))
  }

  // While suggesting, the editor shows its own view of the file: everything outside the editor
  // (comments, search, the assistant, compile errors) uses the shared file's positions and lines.
  let sharedText: { of: string; text: Text } | null = null // the shared file as lines, kept while it's the same
  /** The shared file, and where its positions are in the editor (the same place when not suggesting). */
  /** The shared file's text, and how its positions map to the editor's (they're the same text
   *  unless suggesting: the invariant checked in test builds, which broke for "\r\n" before 0.4.21). */
  function fileMap(): { text: Text; toView: (x: SharedPos) => ViewPos; toShared: (v: ViewPos, bias?: -1 | 1) => SharedPos } | null {
    if (!view) return null
    if (!session) return { text: view.state.doc, toView: (x) => viewPos(x), toShared: (v) => sharedPos(v) }
    const shared = session.shared()
    if (sharedText?.of !== shared) sharedText = { of: shared, text: Text.of(shared.split('\n')) }
    return { text: sharedText.text, toView: session.toView, toShared: session.toShared }
  }
  const lineStart = (text: Text, line: number) => text.line(Math.max(1, Math.min(text.lines, line)))

  /** Compile problems are on the file's lines: while suggesting, find them in the view. */
  function sharedToViewLines(problems: Problem[]): Problem[] {
    const fm = session && fileMap()
    if (!fm || !view) return problems
    const doc = view.state.doc
    return problems.map((p) => p.line == null ? p : { ...p, line: doc.lineAt(Math.min(doc.length, fm.toView(sharedPos(lineStart(fm.text, p.line).from)))).number })
  }

  /** The selection in the shared file. */
  function sharedSelection(): { from: SharedPos; to: SharedPos; text: string } | null {
    const fm = fileMap()
    if (!fm || !view) return null
    const sel = view.state.selection.main
    const from = fm.toShared(viewPos(sel.from), -1), to = sel.empty ? from : sharedPos(Math.max(from, fm.toShared(viewPos(sel.to), 1)))
    return { from, to, text: fm.text.sliceString(from, to) }
  }

  function context() {
    if (!current) return null
    const fm = fileMap(), sel = sharedSelection()
    if (!fm || !sel) return { file: current, selection: '', fromLine: 0, toLine: 0, line: 0, suggesting: false }
    const main = view!.state.selection.main
    const shown = session ? view!.state.doc.sliceString(main.from, main.to) : sel.text // as the user sees it
    return { file: current, selection: shown, fromLine: fm.text.lineAt(sel.from).number, toLine: fm.text.lineAt(sel.to).number,
      line: fm.text.lineAt(fm.toShared(viewPos(main.head))).number, suggesting: !!session, ...(shown !== sel.text ? { fileSelection: sel.text } : {}) }
  }

  function showAuthors(on: boolean) {
    authorsOn = on
    const yt = current ? r.files.get(current) : null
    if (view && yt) view.dispatch({ effects: authorsSlot.reconfigure(on && !session ? authorsExtension(yt) : []) })
  }

  /** Go to a line (of the shared file). */
  function goto(line: number, col = 0, flash = false) {
    const fm = fileMap()
    if (!view || !fm) return
    const doc = view.state.doc, target = lineStart(fm.text, line)
    const pos = Math.min(doc.length, fm.toView(sharedPos(Math.min(target.to, target.from + col))))
    const l = doc.lineAt(pos)
    view.dispatch({ selection: { anchor: pos }, effects: [EditorView.scrollIntoView(pos, { y: 'center' }), ...(flash ? [setFlash.of(l.from)] : [])] })
    view.focus()
    if (flash) { const v = view; setTimeout(() => { if (view === v) v.dispatch({ effects: setFlash.of(-1) }) }, 1600) }
  }

  function gotoOffset(pos: SharedPos) {
    const fm = fileMap()
    if (!view || !fm) return
    const p = Math.max(0, Math.min(view.state.doc.length, fm.toView(pos)))
    view.dispatch({ selection: { anchor: p }, effects: EditorView.scrollIntoView(p, { y: 'center' }) })
    view.focus()
  }

  function selection() {
    const sel = current ? sharedSelection() : null
    return sel && current ? { file: current, ...sel } : null
  }

  function reveal(from: SharedPos, to: SharedPos) {
    const fm = fileMap()
    if (!view || !fm) return
    const vf = fm.toView(from), vt = fm.toView(to)
    const n = view.state.doc.length
    const a = Math.max(0, Math.min(vf, n)), b = Math.max(a, Math.min(vt, n))
    view.dispatch({ selection: { anchor: a, head: b }, effects: EditorView.scrollIntoView(a, { y: 'center' }) })
    view.focus()
  }

  // Vim or Emacs keys: undo as ⌘Z undoes here (the shared text's, or while suggesting, the view's own),
  // and compiling as ⌘S does
  const yUndo = yUndoManagerKeymap[0].run!, yRedo = yUndoManagerKeymap[2].run!
  const keyHooks = {
    undo: (v: EditorView) => (session ? historyUndo(v) : yUndo(v)),
    redo: (v: EditorView) => (session ? historyRedo(v) : yRedo(v)),
    compile: () => hooks.onCompile(),
  }
  function applyKeyMode() {
    const v = view
    if (!v) return
    keyModeExtension(keyMode.mode(), keyHooks).then((ext) => { if (view === v) v.dispatch({ effects: keySlot.reconfigure(ext) }) })
      .catch((e) => console.error('the editor’s key bindings didn’t load', e))
  }
  keyMode.watch(applyKeyMode)

  /** Suggest mode went on or off: show the file again, with or without its own view. */
  suggestMode.watch(() => {
    const on = suggestMode.on() && writable
    if (on === suggesting) return
    suggesting = on
    const path = current, sel = sharedSelection(), focused = view?.hasFocus
    current = null
    show(path) // with or without its own view of the file
    const fm = fileMap()
    if (view && fm && sel) { // keep the cursor where it was in the file
      const n = view.state.doc.length
      view.dispatch({ selection: { anchor: Math.min(fm.toView(sel.from), n), head: Math.min(fm.toView(sel.to), n) }, scrollIntoView: true })
      if (focused) view.focus()
    }
  })

  const refreshSpell = () => { if (view) view.dispatch({ effects: [spellSlot.reconfigure(spellExt()), mathSlot.reconfigure(mathExt())] }) }

  return { el, open, onContextChange: (f: () => void) => { contextWatchers.push(f) }, context, selection, reveal, refreshSpell, showAuthors, goto, gotoOffset, view: () => view, current: () => current, relint: () => { view?.dispatch({ effects: recheck.of(null) }) } }
}
