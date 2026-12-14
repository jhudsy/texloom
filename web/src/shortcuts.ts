// The keyboard shortcuts, in one list: opened with ? (outside a text field) or from Settings.
// TeXLoom's own (whose keys can be changed here: keybindings.ts), and the editor's (CodeMirror's)
// that are worth knowing.
import { dialog, h } from './dom'
import { quiet } from './quiet'
import { t } from './i18n'
import { presentShortcuts } from './present' // present
import { keyMode, modeKeyList } from './keymodes'
import { clashesOf, COMMANDS, isChanged, keyOf, keys, MAC, pressed, resetKeys, setKey, watchKeys, type Clash, type EditorKeys } from './keybindings'
import { closeBracketsKeymap, completionKeymap } from '@codemirror/autocomplete'
import { defaultKeymap } from '@codemirror/commands'
import { foldKeymap } from '@codemirror/language'
import { lintKeymap } from '@codemirror/lint'
import { searchKeymap } from '@codemirror/search'
import { yUndoManagerKeymap } from 'y-codemirror.next'

export { keys }

/** The editor's own keys (basicSetup's, and the shared text's undo), which TeXLoom's commands take over. */
const EDITOR_KEYS: EditorKeys = [...closeBracketsKeymap, ...defaultKeymap, ...searchKeymap, ...foldKeymap, ...completionKeymap, ...lintKeymap, ...yUndoManagerKeymap]

/** A shortcut: one of TeXLoom's commands (whose keys can be changed, with keys that stay as well), its
 *  keys (one spec, or a Mac one and another), or words for a mouse action. */
type Row = [what: string, how: { command: string; also?: string } | string | { mac: string; other: string } | { mouse: string }]

const command = (id: string, also?: string): Row => [COMMANDS.find((c) => c.id === id)!.what(), { command: id, also }]

function groups(): [string, Row[]][] {
  return [
    [t('Anywhere'), [
      command('compile'),
      command('searchProject'),
      command('showInPdf'),
      command('showSource'),
      [t('This list'), '?'],
    ]],
    [t('In the editor'), [
      command('comment'),
      command('suggestMode'),
      command('symbols'),
      command('bold'),
      command('italic'),
      command('commentLines', 'Mod-/'),
      [t('Find and replace in this file'), 'Mod-f'],
      [t('Go to a line'), 'Mod-Alt-g'],
      [t('Undo, redo'), { mac: `${keys('Mod-z')}  ${keys('Mod-Shift-z')}`, other: `${keys('Mod-z')}  ${keys('Mod-y')}` }],
      [t('Select the next match of the selection'), 'Mod-d'],
      [t('Move the line up or down'), `${keys('Alt-ArrowUp')}  ${keys('Alt-ArrowDown')}`],
      [t('Copy the line up or down'), `${keys('Shift-Alt-ArrowUp')}  ${keys('Shift-Alt-ArrowDown')}`],
      [t('Delete the line'), 'Mod-Shift-k'],
      [t('Indent more, less'), `${keys('Tab')}  ${keys('Shift-Tab')}`],
      [t('Leave the editor (Esc, then Tab)'), `${keys('Escape')}  ${keys('Tab')}`],
      [t('Suggest completions'), { mac: keys('Alt-i'), other: keys('Ctrl-Space') }],
    ]],
    ...keyModeShortcuts(),
    [t('Writing a comment'), [
      [t('Save it'), 'Mod-Enter'],
      [t('Close it while it’s empty'), 'Escape'],
    ]],
    [t('In the PDF'), [
      [t('Previous, next page (once you’ve clicked the PDF)'), `${keys('ArrowLeft')}  ${keys('ArrowRight')}`],
      [t('First, last page'), 'Home  End'],
      [t('Fit the width or a whole page'), { mouse: t('Click the zoom percentage') }],
      [t('Go to the source of a spot'), { mouse: t('Double-click') }],
      [t('Zoom'), { mouse: t('{{key}} + scroll, or pinch', { key: keys('Mod') }) }],
      command('pdfComment', keyOf('comment') ?? undefined),
      [t('Copy selected text, open in a separate window, download'), { mouse: t('Right-click') }],
    ]],
    presentShortcuts(), // present
    [t('In the assistant'), [
      [t('Send'), 'Enter'],
      [t('New line'), 'Shift-Enter'],
    ]],
  ]
}

/** With Vim or Emacs keys chosen (Settings ▸ Editor), the ones that do TeXLoom's things. */
function keyModeShortcuts(): [string, Row[]][] {
  const mode = keyMode.mode()
  if (mode === 'vim') return [[t('With {{name}} keys', { name: 'Vim' }), [
    [t('Compile'), ':w'],
    [t('Undo, redo (only your own typing)'), `u  ${keys('Ctrl-r')}`],
    [t('Find in this file'), '/'],
  ]]]
  if (mode === 'emacs') return [[t('With {{name}} keys', { name: 'Emacs' }), [
    [t('Compile'), 'C-x C-s'],
    [t('Undo, redo (only your own typing)'), 'C-/  S-C-/'],
    [t('Find in this file'), 'C-s'],
    [t('Cut to the end of the line, paste what you cut'), 'C-k  C-y'],
  ]]]
  return []
}

function shown(how: Exclude<Row[1], { command: string }>): HTMLElement {
  if (typeof how === 'object' && 'mouse' in how) return h('span', { class: 'muted' }, how.mouse)
  const text = typeof how === 'string' ? (how.includes(' ') ? how : keys(how)) : MAC ? how.mac : how.other
  return h('span', {}, ...text.split('  ').map((k) => h('kbd', {}, k)))
}

let open: HTMLDialogElement | null = null

/** The list, where TeXLoom's own commands can be given other keys: Change, then the new keys. What
 *  else a command's key does (another command, the browser's copy or the editor's own, Vim's or
 *  Emacs's) is shown on its row; keys the browser keeps, and keys that would type, are refused. */
export function showShortcuts() {
  if (open) return
  const body = h('div', {})
  const dlg = dialog('shortcuts',
    h('h3', {}, t('Keyboard shortcuts')),
    h('p', { class: 'muted small' }, t('Change gives one of TeXLoom’s commands other keys, in this browser.')),
    body,
    h('div', { class: 'row end' },
      h('button', { class: 'reset-keys', onclick: () => resetKeys() }, t('Usual keys for all')),
      h('button', { class: 'primary', onclick: () => dlg.close() }, t('Done'))))
  open = dlg
  let mode: { name: string; keys: string[] } | null = null
  let recording: { id: string; refused: Clash[] } | null = null

  const clashes = (id: string, key: string) => clashesOf(id, key, { editor: EDITOR_KEYS, mode: mode ?? undefined })

  function render() {
    body.replaceChildren(...groups().flatMap(([title, rows]) => [
      h('h5', {}, title),
      h('table', { class: 'keys' }, ...rows.map(([what, how]) => typeof how === 'object' && 'command' in how ? commandRow(what, how.command, how.also) : h('tr', {}, h('td', {}, what), h('td', {}, shown(how))))),
    ]))
    ;(dlg.querySelector('.reset-keys') as HTMLButtonElement).hidden = !COMMANDS.some((c) => isChanged(c.id))
  }

  function commandRow(what: string, id: string, also?: string): HTMLElement {
    const key = keyOf(id)
    const rec = recording?.id === id
    const notes = rec ? recording!.refused : key ? clashes(id, key) : []
    const cell = rec
      ? h('td', {}, h('span', { class: 'recording', role: 'status' }, t('Press the new keys…')),
          h('button', { class: 'small', onclick: () => { setKey(id, null); stop() } }, t('No key')),
          h('button', { class: 'small', onclick: () => stop() }, t('Cancel')))
      : h('td', {},
          key ? h('kbd', {}, keys(key)) : h('span', { class: 'muted' }, t('No key')),
          also ? h('kbd', { class: 'also' }, keys(also)) : null,
          h('button', { class: 'small', 'aria-label': t('Change the keys for “{{what}}”', { what }), onclick: () => { recording = { id, refused: [] }; render() } }, t('Change')),
          isChanged(id) ? h('button', { class: 'small', title: t('Back to {{keys}}', { keys: defaultShown(id) }), onclick: () => setKey(id, undefined) }, t('Usual key')) : null)
    return h('tr', { class: notes.length ? (notes.some((n) => n.refused) ? 'clash refused' : 'clash') : '' },
      h('td', {}, what, ...notes.map((n) => h('div', { class: 'clash-note small' }, n.says))), cell)
  }

  function defaultShown(id: string): string {
    const k = COMMANDS.find((c) => c.id === id)?.key
    return k ? keys(k) : t('No key')
  }

  // the keys pressed while recording, before the dialog (Escape) or anything else sees them
  function onKey(e: KeyboardEvent) {
    if (!recording) return
    const plain = !e.metaKey && !e.ctrlKey && !e.altKey
    if (plain && e.key === 'Tab') return // to reach Cancel and No key
    e.preventDefault()
    e.stopPropagation()
    if (plain && !e.shiftKey && e.key === 'Escape') { stop(); return }
    const key = pressed(e)
    if (!key) return // a modifier, so far
    const refused = clashes(recording.id, key).filter((c) => c.refused)
    if (refused.length) { recording = { id: recording.id, refused }; render(); return }
    const id = recording.id
    recording = null
    setKey(id, key) // renders, through watchKeys
  }
  function stop() { recording = null; render() }

  addEventListener('keydown', onKey, true)
  const unwatch = watchKeys(render)
  dlg.addEventListener('close', () => { open = null; removeEventListener('keydown', onKey, true); unwatch() })
  render()
  modeKeyList().then((m) => { mode = m; if (open === dlg) render() }).catch((e) => quiet('Emacs’s keys not loaded: no clashes with them shown', e))
}

/** ? anywhere but in a text field opens the list. */
export function listenForShortcutsKey() {
  document.addEventListener('keydown', (e) => {
    if (e.key !== '?' || e.metaKey || e.ctrlKey || e.altKey || e.defaultPrevented) return
    const el = e.target as HTMLElement | null
    if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.closest?.('.cm-editor'))) return
    e.preventDefault()
    showShortcuts()
  })
}
